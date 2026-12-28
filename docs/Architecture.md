---
maintainer: AI
author: DawsonLin
workspace: .
ProjectFolder: .
ProjectRootFolder: .
ProjectCode: TOPSAILAI_WEIXIN
programming_language: python
---

# Architecture

How the pieces of this project relate to each other: what each component is,
which process runs it, and how one message travels in and out. The boundary
rules themselves live in `Contract.md`; this document is the map of the code.

## The picture

```text
  WeChat phone
      │  iLink HTTPS long poll
      ▼
┌─────────────────────────────────────────────────────────────────────┐
│ listener process  (systemd: topsailai-weixin.service)               │
│                                                                     │
│  WeixinAdapter ──poll──▶ _handle_inbound                            │
│                              │                                      │
│                              ▼                                      │
│                        ImBridge.dispatch                            │
│                          │           │                              │
│                          ▼           ▼                              │
│                  AgentEndpoint   UserWechatEndpoint                 │
│                          │           │                              │
│                          ▼           ▼                              │
│                  delivery queue   _send_text                        │
│                          │           │                              │
│                          ▼           ▼                              │
│                  TopsailAICliAgent  deliver_or_cache                │
│                          │           │                              │
│                          │           ▼                              │
│                          │      WeixinAdapter ──▶ WeChat            │
│                          │                                          │
│  BridgeServer (Unix socket) ◀── hooks, plugin tools, im_web,        │
│                          │       scheduler CLI                      │
│                          │                                          │
│  MessageStore (messages.db)   ListenerState (recent buffers)        │
└──────────────────────────┼──────────────────────────────────────────┘
                           │ topsailai CLI
                           ▼
              TopsailAI agent  (separate process)
                           │
                           └── hooks / plugin tools ──▶ BridgeServer

┌──────────────────────────┐        ┌──────────────────────────┐
│ im_web process           │        │ scheduler CLI            │
│ topsailai-weixin-im-web  │        │ endpoints/scheduler/     │
│ HTTP page + JSON API     │        │ weixin_inject.py         │
└────────────┬─────────────┘        └────────────┬─────────────┘
             │ bridge socket                     │ bridge socket
             └───────────────┬───────────────────┘
                             ▼
                     BridgeServer (in the listener)
```

## The components

### listener

`listener/weixin_listener.py` — the long-running process that owns the bot. It
is the single owner of the bot token and of the `getupdates` cursor, and it
owns the lifecycle of the agent it launched. `class Listener`
(`listener/weixin_listener.py:123`), entry point `main()`
(`listener/weixin_listener.py:1386`), lifecycle `run()`
(`listener/weixin_listener.py:441`).

It constructs and wires everything else in the process: the context-token store
(`listener/weixin_listener.py:147`), the shared state
(`listener/weixin_listener.py:153`), the WeChat adapter
(`listener/weixin_listener.py:166`), the bridge socket server
(`listener/weixin_listener.py:187`), the progress reporter
(`listener/weixin_listener.py:207`), the session history
(`listener/weixin_listener.py:216`), the CLI agent client
(`listener/weixin_listener.py:221`), the confirmation store
(`listener/weixin_listener.py:240`), the `/ac` terminal service
(`listener/weixin_listener.py:246`), the command dispatcher
(`listener/weixin_listener.py:257`), the state-hook runner
(`listener/weixin_listener.py:279`), the cluster state watcher
(`listener/weixin_listener.py:286`), the message store
(`listener/weixin_listener.py:307`), and the message bus with its two
registered endpoints (`listener/weixin_listener.py:317-319`).

Its three loops are the poll loop (`listener/weixin_listener.py:608`), the
single delivery worker (`listener/weixin_listener.py:543`), and the bridge
socket server started at `listener/weixin_listener.py:459`.

### bridge_server

`listener/bridge_server.py` — the Unix-socket server every other component
talks to. `class BridgeServer` (`listener/bridge_server.py:81`), bound at
`listener/bridge_server.py:147` with mode `0600` inside a `0700` directory
(`listener/bridge_server.py:154-161`). It is **not a separate process**: the
listener constructs it (`listener/weixin_listener.py:187`) and starts it in the
same event loop (`listener/weixin_listener.py:459`).

One request is one JSON line; one reply is one JSON line
(`listener/bridge_server.py:200-235`). The dispatch table has eleven actions
(`listener/bridge_server.py:258-279`):

| Action | Handler | What it does |
|---|---|---|
| `send` | `listener/bridge_server.py:282` | text to a named WeChat user |
| `send_media` | `listener/bridge_server.py:412` | media to a named WeChat user |
| `send_media_now` | `listener/bridge_server.py:444` | media to the waiting conversation |
| `reply_pending` | `listener/bridge_server.py:504` | text to the waiting conversation, consuming the marker |
| `reply_agent` | `listener/bridge_server.py:556` | one agent's final answer, marker kept |
| `notify_pending` | `listener/bridge_server.py:646` | notice to the waiting conversation, marker kept |
| `reply_now` | `listener/bridge_server.py:663` | mid-turn reply, marker kept |
| `recent` | `listener/bridge_server.py:921` | read the in-memory recent buffer |
| `inject_inbound` | `listener/bridge_server.py:772` | feed a synthetic inbound message |
| `inject_btw` | `listener/bridge_server.py:846` | queue into a running agent, never launching |
| `status` | `listener/bridge_server.py:963` | login state and cache counts |

The table is pinned at eleven by `tests/unit/test_skill_document.py:68`, so a
new capability reuses an existing action rather than adding a twelfth.

### im_bridge

`im_bridge/im_bridge.py` — the message bus: the source vocabulary, the endpoint
registry, the routing decision, and the persistence call. `class ImBridge`
(`im_bridge/im_bridge.py:162`), `register` (`im_bridge/im_bridge.py:179`),
`resolve` (`im_bridge/im_bridge.py:204`), `record`
(`im_bridge/im_bridge.py:233`), `mark_delivery` (`im_bridge/im_bridge.py:252`),
`dispatch` (`im_bridge/im_bridge.py:263`).

The source vocabulary is closed: `user_wechat`, `im_web`, `scheduler`, `hook`,
`agent`, `system`, `command` (`im_bridge/im_bridge.py:37-44`). A message is one `BridgeMessage`
(`im_bridge/im_bridge.py:99`) carrying `source`, `destination`, `user_id`,
`text`, `kind`, `timestamp_ms`, `direction`, `delivery`. An endpoint is any
object with a `name` and a `deliver` coroutine (`im_bridge/im_bridge.py:117`).

`dispatch` resolves the destination, persists the message as `pending`, calls
`deliver` on every resolved endpoint, and writes `sent` or `failed` on the same
row afterwards (`im_bridge/im_bridge.py:263-296`). A failure on one endpoint
never suppresses another.

### The endpoints

Only two endpoints are registered, both by the listener
(`listener/weixin_listener.py:318-319`):

- `AgentEndpoint` (`endpoints/agent/agent_endpoint.py:18`, `name = "agent"`
  at `endpoints/agent/agent_endpoint.py:21`) — hands the message to the
  listener's delivery queue (`endpoints/agent/agent_endpoint.py:32`).
- `UserWechatEndpoint` (`endpoints/weixin/user_wechat_endpoint.py:17`,
  `name = "user_wechat"`) — sends the message to the WeChat conversation
  (`endpoints/weixin/user_wechat_endpoint.py:27`).

`endpoints/scheduler/weixin_inject.py` is a message **source**, not a
registered endpoint: it is a command-line client that calls the bridge socket's
`inject_inbound` action (`endpoints/scheduler/weixin_inject.py:223`) with
source `scheduler` (`endpoints/scheduler/weixin_inject.py:61`).

`endpoints/im_web/` is also a message source, not a registered endpoint; see
the im_web section below.

### The agent

`endpoints/agent/topsailai_cli_agent.py` — the client that launches and feeds
the TopsailAI session. `class TopsailAICliAgent`
(`endpoints/agent/topsailai_cli_agent.py:137`), launch
(`endpoints/agent/topsailai_cli_agent.py:647`), delivery
(`endpoints/agent/topsailai_cli_agent.py:785`), non-launching injection
(`endpoints/agent/topsailai_cli_agent.py:818`).

The agent is a **separate process**, launched through the public `topsailai`
CLI (`workspace agent -b --json --non-interactive`,
`endpoints/agent/topsailai_cli_agent.py:647`). Delivery goes through the CLI
too: `runtime send` into the input pipe when the agent is waiting
(`endpoints/agent/topsailai_cli_agent.py:947`), or `runtime btw` into the
injection queue when it is busy (`endpoints/agent/topsailai_cli_agent.py:987`).

### The WeChat adapter

`endpoints/weixin/weixin_adapter.py` — the only code that speaks the iLink
protocol. `class WeixinAdapter` (`endpoints/weixin/weixin_adapter.py:817`),
long poll (`endpoints/weixin/weixin_adapter.py:1095`), text send
(`endpoints/weixin/weixin_adapter.py:1478`), image, video, file and voice sends
(`endpoints/weixin/weixin_adapter.py:1397`, `:1428`, `:1471`, `:1479`). Media
bytes are stored and encrypted by `endpoints/weixin/weixin_media.py`
(`class MediaStore` at `endpoints/weixin/weixin_media.py:279`).

### The message store

`im_bridge/message_store.py` — the ORM record of every message the bus carried.
`class BridgeMessageRow` (`im_bridge/message_store.py:55`, table
`bridge_messages` at `im_bridge/message_store.py:63`), `class MessageStore`
(`im_bridge/message_store.py:110`), write (`im_bridge/message_store.py:193`),
delivery update (`im_bridge/message_store.py:232`), retention prune
(`im_bridge/message_store.py:256`).

The default is SQLite at `<state>/messages.db`
(`im_bridge/message_store.py:46`, `im_bridge/message_store.py:79`); the URL is
configuration, so PostgreSQL works without a code change. Rows older than the
retention window (default 365 days, `im_bridge/message_store.py:42`) are
deleted on write. The store is an observation, never a delivery guarantee: a
store that cannot be opened is logged and treated as absent.

### The reply cache

`listener/reply_cache.py` — the duplicate-send claim and the dormant
failed-reply cache. `class ReplyCache` (`listener/reply_cache.py:61`),
`class ReplyCacheSet` (`listener/reply_cache.py:350`), the send entry point
`deliver_or_cache` (`listener/reply_cache.py:536`). A failed outbound send is
final: `deliver_or_cache` claims the text, sends once, releases the claim, and
re-raises the failure without caching or replaying it. The cache structures
remain for compatibility and `/clearcache`, but no live path flushes them.

It is **in memory only and never persisted**. Each delivery direction owns its
own queue (`wechat` and `web`, `listener/reply_cache.py:58-59`), with a bound of
100 entries (`listener/reply_cache.py:40`), a TTL of 86400 s
(`listener/reply_cache.py:45`), a dedupe window of 300 s
(`listener/reply_cache.py:48`), and a bounded record of flushed texts of 200
(`listener/reply_cache.py:51`). Hint and notification messages are never cached
(`listener/hint_messages.py:84`).

### The listener state

`listener/state.py` — the shared in-memory view the bridge server and the poll
loop both read. `class ListenerState` (`listener/state.py:93`). It holds the
two bounded recent-message buffers, 200 each (`listener/state.py:30`,
`listener/state.py:99-100`), the per-conversation context tokens, the
pending-reply marker, and the reply caches. Writes: `add_recent`
(`listener/state.py:309`), `add_outbound` (`listener/state.py:320`),
`mark_outbound_delivery` (`listener/state.py:341`). Reads: `recent`
(`listener/state.py:355`), `snapshot` (`listener/state.py:419`).

The context tokens are mirrored to disk by `listener/context_store.py`
(`class ContextStore` at `listener/context_store.py:62`) so a restart does not
kill the reply channel.

### The hooks

`hooks/` — scripts and Hook Point Modules TopsailAI runs inside the agent's
lifecycle. They are stdlib-only, never import the listener, and reach the
bridge only through the socket.

| Hook | Fires | Action | Evidence |
|---|---|---|---|
| `hooks/weixin_reply.py` | after every final answer | `reply_agent` | `hooks/weixin_reply.py:315` |
| `hooks/weixin_notice.py` | before an input prompt | `notify_pending` | `hooks/weixin_notice.py:322` |
| `hooks/weixin_tool_notify.py` | around a mutating tool call | `send` | `hooks/weixin_tool_notify.py:774` |
| `hooks/weixin_summary_notify.py` | around a context summary | `send` | `hooks/weixin_summary_notify.py:411` |

The first two are short-lived scripts; the last two are Hook Point Modules that
run inside the agent process. A member agent's answer is suppressed by
`TOPSAILAI_TASK_ID` (`hooks/weixin_reply.py:238`).

### The plugin tools

`plugin_weixin/` — the tools the agent calls. `plugin_weixin/weixin_bridge.py`
is the shared socket client (`class BridgeConfig` at
`plugin_weixin/weixin_bridge.py:33`, `load_config` at
`plugin_weixin/weixin_bridge.py:40`, `call_bridge` at
`plugin_weixin/weixin_bridge.py:67`); it exports no `TOOLS`, so it is never
registered as a tool itself.

| Module | Tool | Action | Evidence |
|---|---|---|---|
| `plugin_weixin/weixin_chat.py` | `weixin_chat-reply` | `reply_now` | `plugin_weixin/weixin_chat.py:72` |
| `plugin_weixin/weixin_media_tool.py` | `weixin_media_tool-send_media` | `send_media_now` | `plugin_weixin/weixin_media_tool.py:68` |
| `plugin_weixin/weixin_tool.py` | `weixin_tool-send`, `-recent`, `-status` | `send`, `recent`, `status` | `plugin_weixin/weixin_tool.py:62`, `:146`, `:172` |

`plugin_weixin/weixin_tool.py` is disabled by default
(`plugin_weixin/weixin_tool.py:312`), because enabling it would also expose the
tools that read and answer other people's conversations.

### The scheduler entry point

`endpoints/scheduler/weixin_inject.py` — a command-line client that feeds a
synthetic inbound message into the listener's own intake, so a scheduled task
reaches the agent the way the operator does. It speaks the same JSON-line
protocol and reuses the shared client.

### im_web

`endpoints/im_web/` — a local web page that mirrors the conversation. It is a
**bridge-socket client in its own process**, not a registered endpoint and not
a second listener. `class ImWebChannel`
(`endpoints/im_web/im_web_server.py:98`), HTTP handler
(`endpoints/im_web/im_web_server.py:256`), entry point
(`endpoints/im_web/im_web_server.py:479`).

It uses four existing bridge actions and adds none: `status`
(`endpoints/im_web/im_web_bridge.py:88`), `recent`
(`endpoints/im_web/im_web_bridge.py:103`), `inject_inbound`
(`endpoints/im_web/im_web_bridge.py:145`), and `send_media`
(`endpoints/im_web/im_web_bridge.py:173`).

The page polls `api/messages` every 2 s (`endpoints/im_web/im_web_page.py:601`,
`endpoints/im_web/im_web_page.py:512`), which reads the listener's in-memory
recent buffer through `recent` with `include_outbound` and `include_meta`. That
buffer is the listener's own bounded deque of 200 messages per direction
(`listener/state.py:30`), and the bridge caps one read at 50
(`listener/bridge_server.py:941`), which is also the channel's default
(`endpoints/im_web/im_web_config.py:33`). It has **no database and no cache of
its own**: it never imports the message store, never reads the listener's state
files, and never owns the bot token. Because it is a reader rather than a
delivery channel, a stopped web process means nothing "fails to send" — the
listener keeps working and the page simply shows nothing until it is started
again.

A message typed on the page goes through `POST /api/send`
(`endpoints/im_web/im_web_server.py:351`), which injects it into the listener's
intake as source `im_web` and sends nothing to WeChat
(`endpoints/im_web/im_web_server.py:122`). An upload goes through
`POST /api/media` (`endpoints/im_web/im_web_server.py:389`), is written into
the channel's upload directory (`endpoints/im_web/im_web_media.py:109`), is
sent by the bridge's `send_media`, and is deleted once the bridge answers.

### The cluster state watcher

`listener/cluster_state_watcher.py` — the resident watcher that polls the Agent
Cluster listing and reports session state transitions through the listener's
own delivery path. `class ClusterStateWatcher`
(`listener/cluster_state_watcher.py:265`). A transition also runs the reaction
scripts bound to it by directory name, through `listener/state_hooks.py`
(`class StateHookRunner` at `listener/state_hooks.py:261`).

### The remaining listener modules

These are helpers inside the listener process, not separate components:

| Module | Role | Evidence |
|---|---|---|
| `listener/command_dispatch.py` | decides whether a message is a slash command | `listener/command_dispatch.py:60` |
| `listener/slash_commands.py` | parses and runs cluster commands | `listener/slash_commands.py:603` |
| `listener/confirmations.py` | single-use codes for destructive commands | `listener/confirmations.py:94` |
| `listener/destructive_commands.py` | resolves a destructive target and reads its receipt | `listener/destructive_commands.py:51` |
| `listener/ac_command.py` | serves `/ac` through the persistent terminal | `listener/ac_command.py:34` |
| `listener/ac_terminal.py` | drives the tmux REPL | `listener/ac_terminal.py:209` |
| `listener/ac_pane.py` | reads a captured tmux pane | `listener/ac_pane.py:145` |
| `listener/inbound_validation.py` | refuses accidental short or blocked messages | `listener/inbound_validation.py:147`, `:247` |
| `listener/progress.py` | echoes delivery stages back to the conversation | `listener/progress.py:142` |
| `listener/agent_status.py` | classifies the agent's state for `/status` | `listener/agent_status.py:117` |
| `listener/agent_status_render.py` | renders that report as chat text | `listener/agent_status_render.py:223` |
| `listener/cluster_list.py` | renders the cluster inventory | `listener/cluster_list.py:232` |
| `listener/host_load.py` | answers `/load` from kernel counters | `listener/host_load.py:238` |
| `listener/host_identity.py` | answers `/who` | `listener/host_identity.py:93` |
| `listener/message_index.py` | resolves a quoted message by id | `listener/message_index.py:84` |
| `listener/session_history.py` | bounded history of launched sessions | `listener/session_history.py:99` |
| `listener/instance_lock.py` | guarantees one listener owns the token | `listener/instance_lock.py:22` |
| `listener/rotating_log.py` | size-bounded log file | `listener/rotating_log.py:21` |
| `listener/qr_render.py` | renders the login URL as a QR code | `listener/qr_render.py:53` |
| `listener/chat_format.py` | one formatting vocabulary for replies | `listener/chat_format.py:5` |
| `listener/config.py` | the listener's configuration boundary | `listener/config.py:146` |

`listener/pipe_writer.py` (`listener/pipe_writer.py:168`) is imported only by
tests today; delivery to the agent goes through the CLI, not through this
module.

## The inbound path

Every inbound message ends in the same place: `_handle_inbound`
(`listener/weixin_listener.py:825`). There are four entry points.

1. **WeChat poll.** `_poll_forever` (`listener/weixin_listener.py:608`) calls
   `WeixinAdapter.poll` and hands each accepted message to `_handle_inbound`
   (`listener/weixin_listener.py:635`).
2. **Bridge socket `inject_inbound`.** `_action_inject_inbound`
   (`listener/bridge_server.py:772`) calls the listener's `_inject_inbound`
   (`listener/weixin_listener.py:668`), which builds the same `InboundMessage`
   and calls `_handle_inbound` (`listener/weixin_listener.py:701`). The
   scheduler CLI and the im_web page both arrive this way.
3. **Scheduler.** `endpoints/scheduler/weixin_inject.py` sends
   `inject_inbound` with source `scheduler`.
4. **im_web page.** `POST /api/send` calls `inject_inbound` with source
   `im_web` (`endpoints/im_web/im_web_bridge.py:145`).

The hooks are **not** inbound entry points: they only send outbound.

`_handle_inbound` runs its gates in a fixed order: allowlist
(`listener/weixin_listener.py:839`), the single-special-character guard
(`listener/weixin_listener.py:851`), the context-token cache
(`listener/weixin_listener.py:867`), command dispatch
(`listener/weixin_listener.py:872`), the short and blocked-text guard
(`listener/weixin_listener.py:885`), the recent buffer
(`listener/weixin_listener.py:888`), and finally the bus
(`listener/weixin_listener.py:902`).

The bus call is:

```python
await self._bridge_bus.dispatch(
    BridgeMessage(
        source=message.source or SOURCE_USER_WECHAT,
        text=message.text,
        user_id=message.user_id,
        kind=message.kind,
        timestamp_ms=message.timestamp_ms,
        destination=DESTINATION_AGENT,
        direction=DIRECTION_IN,
    )
)
```

(`listener/weixin_listener.py:902-912`.)

**The destination is the caller-written `destination` field, not a decision
made from the message content.** Inbound hardcodes `agent`
(`listener/weixin_listener.py:909`). `resolve`
(`im_bridge/im_bridge.py:204`) splits the value on commas, defaults an empty
value to `agent`, and looks each name up in the endpoint registry; an
unregistered name raises `UnknownDestination` and nothing is delivered. Routing
is by endpoint identity, never by a substring of the text.

From there `AgentEndpoint.deliver` (`endpoints/agent/agent_endpoint.py:32`)
calls `_enqueue_agent_message` (`listener/weixin_listener.py:914`), which
appends to the bounded queue (default 100, `listener/config.py:45`) and marks
the pending reply (`listener/weixin_listener.py:937`). The single delivery
worker `_deliver_forever` (`listener/weixin_listener.py:543`) pops one message
at a time and calls `TopsailAICliAgent.deliver`
(`listener/weixin_listener.py:567`), which reaches the agent through the CLI.

`inject_btw` is the non-launching counterpart: `_action_inject_btw`
(`listener/bridge_server.py:846`) calls `_inject_btw`
(`listener/weixin_listener.py:703`), which delegates to
`TopsailAICliAgent.deliver_btw` (`endpoints/agent/topsailai_cli_agent.py:818`)
and refuses when no live process is recorded. It bypasses the inbound intake
entirely.

## The outbound path

Every outbound text goes through `deliver_or_cache`
(`listener/reply_cache.py:536`) and then `_send_text`
(`listener/weixin_listener.py:1045`), which calls
`WeixinAdapter.send_text` (`endpoints/weixin/weixin_adapter.py:1478`).

The bridge actions that reach it are `send` (`listener/bridge_server.py:315`),
`reply_pending` (`listener/bridge_server.py:540`), `reply_agent`
(`listener/bridge_server.py:615`), and the shared `_send_to_pending` used by
`notify_pending` and `reply_now` (`listener/bridge_server.py:759`). The
listener's own command and rejection replies use the same call
(`listener/weixin_listener.py:998`, `listener/weixin_listener.py:1011`).

`_send_text` records the outbound message **before** the send is attempted
(`listener/weixin_listener.py:1070`) and marks its delivery outcome afterwards
(`listener/weixin_listener.py:1084`, `listener/weixin_listener.py:1087`), so a
failed WeChat send still appears on the im_web page labelled with the channel
that failed. Media follows the same shape through `_send_media`
(`listener/weixin_listener.py:1106`).

On failure, `deliver_or_cache` releases the claim and re-raises
(`listener/reply_cache.py:536`). The failure is final: the text is not cached,
queued, or retried by a later send.

The message store is written through the bus, never directly: `dispatch`
records the message (`im_bridge/im_bridge.py:263`), and the listener records
the outbound leg with `bus.record` (`listener/weixin_listener.py:1242`). The
stored row carries `source`, `destination`, `user_id`, `text`, `kind`,
`timestamp_ms`, `direction`, `delivery` and `created_at_ms`
(`im_bridge/message_store.py:63`).

## Which process runs what

| Piece | Runs as | Evidence |
|---|---|---|
| `listener/weixin_listener.py` | resident systemd service `topsailai-weixin.service` | `docs/Deployment.md:27` |
| `listener/bridge_server.py` | the same process as the listener | `listener/weixin_listener.py:187`, `:460` |
| `im_bridge/im_bridge.py` | the same process as the listener | `listener/weixin_listener.py:317` |
| `im_bridge/message_store.py` | the same process as the listener | `listener/weixin_listener.py:307` |
| `endpoints/agent/agent_endpoint.py`, `endpoints/weixin/user_wechat_endpoint.py` | the same process as the listener | `listener/weixin_listener.py:318-319` |
| `endpoints/im_web/im_web_server.py` | resident systemd service `topsailai-weixin-im-web.service` | `docs/Deployment.md:32` |
| TopsailAI agent | one headless agent session, launched through the CLI | `docs/Deployment.md:33` |
| `hooks/weixin_reply.py`, `hooks/weixin_notice.py` | short-lived hook process per event | `docs/Deployment.md:28-29` |
| `hooks/weixin_tool_notify.py`, `hooks/weixin_summary_notify.py` | Hook Point Module inside the agent process | `docs/Deployment.md:30-31` |
| `endpoints/scheduler/weixin_inject.py` | a command-line client, run on demand | `endpoints/scheduler/weixin_inject.py:223` |

The listener process therefore hosts the bus, both endpoints, the message store
and the socket server. The im_web channel is a second process that owns no
credential and no conversation state. The agent is a third process, not a child
of the listener: it is launched through the CLI, which reparents it.

## Who calls whom

| Caller | Calls | Through | Evidence |
|---|---|---|---|
| WeChat iLink API | `WeixinAdapter.poll` | HTTPS long poll | `endpoints/weixin/weixin_adapter.py:1095` |
| `WeixinAdapter.poll` | `_handle_inbound` | in-process | `listener/weixin_listener.py:635` |
| `_handle_inbound` | `ImBridge.dispatch` | in-process | `listener/weixin_listener.py:902` |
| `ImBridge.dispatch` | `AgentEndpoint.deliver` | endpoint registry | `im_bridge/im_bridge.py:263` |
| `AgentEndpoint.deliver` | `_enqueue_agent_message` | callback | `endpoints/agent/agent_endpoint.py:32` |
| `_deliver_forever` | `TopsailAICliAgent.deliver` | in-process | `listener/weixin_listener.py:567` |
| `TopsailAICliAgent.deliver` | the agent | `topsailai runtime send` / `runtime btw` | `endpoints/agent/topsailai_cli_agent.py:947`, `:987` |
| `TopsailAICliAgent` | the agent | `topsailai workspace agent` | `endpoints/agent/topsailai_cli_agent.py:647` |
| hooks | `BridgeServer` | Unix socket, JSON line | `hooks/weixin_reply.py:315` |
| plugin tools | `BridgeServer` | Unix socket, JSON line | `plugin_weixin/weixin_bridge.py:67` |
| `BridgeServer` | `deliver_or_cache` | in-process | `listener/bridge_server.py:315` |
| `deliver_or_cache` | `_send_text` | callback | `listener/reply_cache.py:536` |
| `_send_text` | `WeixinAdapter.send_text` | in-process | `listener/weixin_listener.py:1082` |
| `_send_text` | `ImBridge.record` | in-process | `listener/weixin_listener.py:1242` |
| `ImBridge.record` | `MessageStore.record_id` | in-process | `im_bridge/im_bridge.py:233` |
| im_web page | `ImWebChannel` | HTTP, loopback | `endpoints/im_web/im_web_page.py:512` |
| `ImWebChannel` | `BridgeServer` | Unix socket, JSON line | `endpoints/im_web/im_web_bridge.py:63` |
| scheduler CLI | `BridgeServer` | Unix socket, JSON line | `endpoints/scheduler/weixin_inject.py:223` |
| `ClusterStateWatcher` | `_inject_btw` | in-process | `listener/weixin_listener.py:823` |

## What is not a component

- **im_web is not a registered endpoint.** It reads the conversation through
  `recent` with `include_outbound` instead of receiving a bus delivery, and it
  appears in the source vocabulary as a message source
  (`endpoints/im_web/im_web_bridge.py:41`). See `docs/Contract.md:423`.
- **The reply cache is not durable state.** It is in memory only; a restart
  drops it on purpose, and no live path replays a failed send.
- **`listener/pipe_writer.py` is not on the live path.** Only tests import it.
- **`reply_pending` has no live caller today.** The action exists and is
  tested, but the final-answer hook uses `reply_agent` instead.
- **The `web` reply-cache direction has no live caller today.** The direction
  and its bound exist in code; every current send uses the `wechat` direction.

## Related documents

- `docs/Contract.md` — the boundary map and the seam rules.
- `docs/PRD.md` — the product positioning and the message structure.
- `docs/DEVELOPMENT.md` — setup, build, test, and the design decisions.
- `docs/Deployment.md` — what runs on a host and how it is installed.
- `docs/Environment_Variables.md` — every configuration variable.
- `docs/State_Hooks.md` — the reaction scripts bound to a state transition.
