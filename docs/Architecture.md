---
maintainer: AI
author: DawsonLin
workspace: .
ProjectFolder: .
ProjectRootFolder: .
ProjectCode: TOPSAILAI_IM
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
│ listener process  (systemd: topsailai-im.service)               │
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
│              per-session queue   WeixinChannelPolicy                │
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
│  MessageStore (messages.db)   WeixinChannelState (recent buffers)   │
└──────────────────────────┼──────────────────────────────────────────┘
                           │ topsailai CLI
                           ▼
              TopsailAI agent  (separate process; one session per user
                                in multi-user mode)
                           │
                           └── hooks / plugin tools ──▶ BridgeServer

┌──────────────────────────┐        ┌──────────────────────────┐
│ im_web process           │        │ scheduler CLI            │
│ topsailai-im-web  │        │ endpoints/scheduler/     │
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
(`listener/weixin_listener.py:129`), entry point `main()`
(`listener/weixin_listener.py:1888`), lifecycle `run()`
(`listener/weixin_listener.py:647`).

It constructs and wires everything else in the process: the context-token store
(`listener/weixin_listener.py:153`), the shared channel state
(`listener/weixin_listener.py:159`), the WeChat adapter
(`listener/weixin_listener.py:172`), the message store
(`listener/weixin_listener.py:200`), the message bus
(`listener/weixin_listener.py:202`) with its two registered endpoints
(`listener/weixin_listener.py:204-205`), the bridge socket server with its
channel policy (`listener/weixin_listener.py:220`, policy at `:230`), the
progress reporter (`listener/weixin_listener.py:247`), the session history
(`listener/weixin_listener.py:256`), the CLI agent client
(`listener/weixin_listener.py:261`), the per-user session registry
(`listener/weixin_listener.py:285`), the confirmation store
(`listener/weixin_listener.py:294`), the `/ac` terminal service
(`listener/weixin_listener.py:300`), the command dispatcher
(`listener/weixin_listener.py:311`), the state-hook runner
(`listener/weixin_listener.py:334`), the cluster state watcher
(`listener/weixin_listener.py:341`), and the shared delivery queue
(`listener/weixin_listener.py:356`).

Its loops are the poll loop (`listener/weixin_listener.py:890`), the shared
delivery worker (`listener/weixin_listener.py:782`), and one delivery worker per
session in multi-user mode, created on first enqueue
(`listener/weixin_listener.py:1312`). The bridge socket server is started at
`listener/weixin_listener.py:665` and the watcher at
`listener/weixin_listener.py:672`.

### bridge_server

`listener/bridge_server.py` — the Unix-socket server every other component
talks to. `class BridgeServer` (`listener/bridge_server.py:94`), bound at
`listener/bridge_server.py:164` with mode `0600` inside a `0700` directory
(`listener/bridge_server.py:170-178`). It is **not a separate process**: the
listener constructs it (`listener/weixin_listener.py:220`) and starts it in the
same event loop (`listener/weixin_listener.py:665`).

One request is one JSON line; one reply is one JSON line
(`listener/bridge_server.py:217-252`). The dispatch table has eleven actions
(`listener/bridge_server.py:275-296`):

| Action | Handler | What it does |
|---|---|---|
| `send` | `listener/bridge_server.py:326` | text to a named WeChat user |
| `send_media` | `listener/bridge_server.py:444` | media to a named WeChat user |
| `send_media_now` | `listener/bridge_server.py:471` | media to the waiting conversation |
| `reply_pending` | `listener/bridge_server.py:528` | text to the waiting conversation, consuming the marker |
| `reply_agent` | `listener/bridge_server.py:575` | one agent's final answer, marker kept |
| `notify_pending` | `listener/bridge_server.py:742` | notice to the waiting conversation, marker kept |
| `reply_now` | `listener/bridge_server.py:760` | mid-turn reply, marker kept |
| `recent` | `listener/bridge_server.py:1079` | read the recent buffer or the persisted history |
| `inject_inbound` | `listener/bridge_server.py:930` | feed a synthetic inbound message |
| `inject_btw` | `listener/bridge_server.py:1004` | queue into a running agent, never launching |
| `status` | `listener/bridge_server.py:1153` | login state and cache counts |

The table is pinned at eleven by `tests/unit/test_skill_document.py:68`, so a
new capability reuses an existing action rather than adding a twelfth.

The core is channel-neutral. It reads and writes state through the
`BridgeState` protocol (`im_bridge/bridge_state.py:16`) and asks a channel for
every transport-dependent decision through the `ChannelPolicy` protocol
(`im_bridge/channel_policy.py:20`), supplied when the server is constructed
(`listener/bridge_server.py:108`). It never imports a channel module. The
optional `session_id` field on a request is read by `_request_session`
(`listener/bridge_server.py:299`): an absent or empty value keeps the single
shared pending-reply slot, so every existing caller is unchanged.

The optional `marker` field on a delivery request is read by `_request_marker`
(`listener/bridge_server.py`): one string of at most `MAX_MARKER_CHARS` (128)
characters, carried verbatim and never interpreted, so the meaning belongs to
the business side that set it. A non-string or an over-long value is refused and
nothing is delivered; an absent value leaves every reply and record unchanged.
`inject_btw` refuses a marker because that action writes no message record.

`reply_agent` and `reply_now` route by channel availability. When the channel
is unavailable, the answer is persisted as an `agent -> im_web` record with
delivery `sent` and the transport is never called
(`listener/bridge_server.py:648`, `listener/bridge_server.py:810`). A stage
notice or a pending-target notification is never rerouted this way; it fails
closed (`listener/bridge_server.py:914`).

### im_bridge

`im_bridge/im_bridge.py` — the message bus: the source vocabulary, the endpoint
registry, the routing decision, and the persistence call. `class ImBridge`
(`im_bridge/im_bridge.py:188`), `register` (`im_bridge/im_bridge.py:205`),
`resolve` (`im_bridge/im_bridge.py:230`), `record`
(`im_bridge/im_bridge.py:259`), `mark_delivery` (`im_bridge/im_bridge.py:278`),
`history` (`im_bridge/im_bridge.py:289`), `dispatch`
(`im_bridge/im_bridge.py:329`).

The source vocabulary is closed: `user_wechat`, `im_web`, `scheduler`, `hook`,
`agent`, `agent_tool`, `agent_hook`, `system`, `command`
(`im_bridge/im_bridge.py:37-44`). `agent` is kept for a record written before the
two agent paths were split; the reply tool writes `agent_tool` and the hook
writes `agent_hook`. A message is one `BridgeMessage`
(`im_bridge/im_bridge.py:103`) carrying `source`, `source_kind`, `destination`,
`user_id`, `text`, `kind`, `timestamp_ms`, `direction`, `delivery`, an optional
`session_id` that is empty in single-user mode, and an optional `marker` that is
empty when the business side set none. `source_kind` names the family its source
belongs to (`agent`, `user`, `scheduler`, `hook`, `system`), is derived from
`source` when the message is built, and keeps the source's own name when the
source is outside the mapping, so the family vocabulary stays open-ended. An
endpoint is any object with a
`name` and a `deliver` coroutine (`im_bridge/im_bridge.py:132`).

`dispatch` resolves the destination, persists the message as `pending`, calls
`deliver` on every resolved endpoint, and writes `sent` or `failed` on the same
row afterwards (`im_bridge/im_bridge.py:329-375`). A failure on one endpoint
never suppresses another.

### The channel policy seam

`im_bridge/channel_policy.py` — the protocol a channel implements so the bridge
core stays channel-neutral. `class ChannelPolicy`
(`im_bridge/channel_policy.py:20`) owns the direction label, availability,
recipient reachability, pending-target claim/peek/restore, the missing-target
reason, media refusal, reply decoration, and the delivery call.
`class NoOpChannelPolicy` (`im_bridge/channel_policy.py:59`) is the default for
a channel with no reachability or pending state.

`endpoints/weixin/weixin_channel_policy.py` — the WeChat implementation.
`class WeixinChannelPolicy` (`endpoints/weixin/weixin_channel_policy.py:20`),
availability (`:54`), recipient refusal (`:68`), pending target (`:79`), media
refusal (`:112`), reply decoration (`:121`), delivery (`:125`). It is the only
place that knows WeChat's rules: a conversation is reachable only while it has a
cached context token, and in multi-user mode a scoped pending-target lookup
never falls back to the operator.

`im_bridge/bridge_state.py` — the three state operations the bridge core needs:
record an error, read the recent view, read the status snapshot
(`im_bridge/bridge_state.py:16`).

### The endpoints

Only two endpoints are registered, both by the listener
(`listener/weixin_listener.py:204-205`):

- `AgentEndpoint` (`endpoints/agent/agent_endpoint.py:18`, `name = "agent"`
  at `endpoints/agent/agent_endpoint.py:21`) — hands the message to the
  listener's delivery queue (`endpoints/agent/agent_endpoint.py:34`), passing
  the message's `session_id` so the listener can pick that session's queue.
- `UserWechatEndpoint` (`endpoints/weixin/user_wechat_endpoint.py:14`,
  `name = "user_wechat"` at `endpoints/weixin/user_wechat_endpoint.py:17`) —
  sends the message to the WeChat conversation
  (`endpoints/weixin/user_wechat_endpoint.py:27`), keeping the message's own
  source on the outbound record.

`endpoints/scheduler/weixin_inject.py` is a message **source**, not a
registered endpoint: it is a command-line client that calls the bridge socket's
`inject_inbound` action (`endpoints/scheduler/weixin_inject.py:223`) with
source `scheduler` (`endpoints/scheduler/weixin_inject.py:61`).

`endpoints/im_web/` is also a message source, not a registered endpoint; see
the im_web section below.

### The agent

`endpoints/agent/topsailai_cli_agent.py` — the client that launches and feeds
the TopsailAI session. `class TopsailAICliAgent`
(`endpoints/agent/topsailai_cli_agent.py:142`), launch
(`endpoints/agent/topsailai_cli_agent.py:652`), delivery
(`endpoints/agent/topsailai_cli_agent.py:796`), non-launching injection
(`endpoints/agent/topsailai_cli_agent.py:829`).

The agent is a **separate process**, launched through the public `topsailai`
CLI (`workspace agent -b --json --non-interactive`,
`endpoints/agent/topsailai_cli_agent.py:652`). In multi-user mode the launch
also carries `--session-id` (`endpoints/agent/topsailai_cli_agent.py:673`).
Delivery goes through the CLI too: `runtime send` into the input pipe when the
agent is waiting (`endpoints/agent/topsailai_cli_agent.py:958`), or
`runtime btw` into the injection queue when it is busy
(`endpoints/agent/topsailai_cli_agent.py:998`).

### The WeChat adapter

`endpoints/weixin/weixin_adapter.py` — the only code that speaks the iLink
protocol. `class WeixinAdapter` (`endpoints/weixin/weixin_adapter.py:817`),
long poll (`endpoints/weixin/weixin_adapter.py:1095`), text send
(`endpoints/weixin/weixin_adapter.py:1478`), image, video, file and voice sends
(`endpoints/weixin/weixin_adapter.py:1397`, `:1415`, `:1458`, `:1466`). Media
bytes are stored and encrypted by `endpoints/weixin/weixin_media.py`
(`class MediaStore` at `endpoints/weixin/weixin_media.py:279`), whose
`transcode_media` (`endpoints/weixin/weixin_media.py:193`) returns `None` when
no transcoder is available.

### The message store

`im_bridge/message_store.py` — the ORM record of every message the bus carried.
`class BridgeMessageRow` (`im_bridge/message_store.py:76`, table
`bridge_messages` at `im_bridge/message_store.py:86`), `class MessageStore`
(`im_bridge/message_store.py:136`), write (`im_bridge/message_store.py:232`),
write with row id (`im_bridge/message_store.py:244`), delivery update
(`im_bridge/message_store.py:284`), retention prune
(`im_bridge/message_store.py:308`), recent read
(`im_bridge/message_store.py:347`), id-cursor history
(`im_bridge/message_store.py:370`).

The default is SQLite at `<state>/messages.db`
(`im_bridge/message_store.py:105`, `im_bridge/message_store.py:57`); the URL is
configuration, so PostgreSQL works without a code change. Rows older than the
retention window (default 365 days, `im_bridge/message_store.py:53`) are
deleted on write. The store is an observation, never a delivery guarantee: a
store that cannot be opened is logged and treated as absent.

The row carries `session_id` (`im_bridge/message_store.py:100`). A database
created before that column existed is migrated in place by
`_migrate_columns` (`im_bridge/message_store.py:199`), which adds only the
missing columns from `ADDED_COLUMNS` (`im_bridge/message_store.py:67`) with a
portable `ALTER TABLE ... ADD COLUMN`.

### The reply cache

`listener/reply_cache.py` — the adaptor-owned outbound queue and the
duplicate-send claim. `class ReplyCache` (`listener/reply_cache.py:67`),
`class ReplyCacheSet` (`listener/reply_cache.py:419`), the enqueue entry point
`deliver_or_cache` (`listener/reply_cache.py:617`), and the drain
`flush_pending_replies` (`listener/reply_cache.py:532`). The bridge and the
listener only enqueue: `deliver_or_cache` claims the text, appends it to the
queue the adaptor owns, and returns, so a successful enqueue is the delivery
success the caller sees. The listener's drain worker
(`_drain_outbound_forever`, `listener/weixin_listener.py:888`) consumes the
queue oldest-first and owns the send. A send the platform provably refuses
keeps its entry queued and stops the pass while the flush-on-inbound switch
(`TOPSAILAI_IM_OUTBOUND_FLUSH_ON_INBOUND`, on by default) or the configured
retry interval (`TOPSAILAI_IM_OUTBOUND_RETRY_S`, zero by default) is on, so
the remaining entries keep their order. With the flush-on-inbound switch on, any
inbound message wakes the drain worker (`_wake_outbound_flush`,
`listener/weixin_listener.py:955`) and the worker waits for that wake instead of
polling; with the retry interval positive it also retries after that interval.
The wake belongs to the arrival of a message, not to its content: a message the
bridge ignores, such as a lone punctuation mark, still consumes the cached queue,
because receiving a message from WeChat proves the channel is healthy
(`docs/Contract.md` S-13).
When both are off, the refused entry is dropped instead of being kept queued
forever. An ambiguous outcome is counted as delivered and is never resent.

It is **in memory only and never persisted**. Each delivery direction owns its
own queue (`wechat` and `web`, `listener/reply_cache.py:57-58`), with a bound of
100 entries (`listener/reply_cache.py:40`), a TTL of 86400 s
(`listener/reply_cache.py:45`), a dedupe window of 300 s
(`listener/reply_cache.py:48`), and a bounded record of flushed texts of 200
(`listener/reply_cache.py:51`). A message whose sender declared the sub-kind
`notice` is enqueued like any other entry so it is delivered once, but it is
marked non-retryable: a provable refusal drops it instead of keeping it queued
for replay, because a notice reports a stage rather than an answer and replaying
it after channel recovery would re-deliver stale noise
(`listener/reply_cache.py:619`). The decision reads the declared field, never the
text: `retryable_for_subkind` (`im_bridge/im_bridge.py:128`) is the one rule, and
both enqueue paths call it, so no path can leave a notice retryable — the
listener dispatches with `retryable=retryable_for_subkind(subkind)`
(`listener/weixin_listener.py:225`) and the channel policy does the same for the
bridge `action=send` path (`endpoints/weixin/weixin_channel_policy.py:176`). The
sub-kind is the sub-classification of `kind`, its vocabulary is closed
(`body`, `notice`), and the bridge refuses a value outside it
(`listener/bridge_server.py:421`), because a typo that turned a notice into body
content would bring back the replay flood the field exists to stop. The four
automatic hooks declare `notice`; a mid-turn reply, a listener command reply, and
a rejection reply declare nothing, which reads as body content.

### The listener state

`listener/state.py` — the channel-neutral in-memory view the bridge server and
the poll loop both read. `class ListenerState` (`listener/state.py:109`). It
holds the two bounded recent-message buffers, 200 each
(`listener/state.py:29`, `listener/state.py:115-116`), the login status, and the
error slot. Writes: `add_recent` (`listener/state.py:123`), `add_outbound`
(`listener/state.py:142`), `seed_outbound` (`listener/state.py:163`),
`mark_outbound_delivery` (`listener/state.py:195`). Reads: `recent`
(`listener/state.py:209`), `snapshot` (`listener/state.py:288`).

`endpoints/weixin/weixin_channel_state.py` — the WeChat-owned state, a subclass
of `ListenerState` (`endpoints/weixin/weixin_channel_state.py:31`). It owns the
per-conversation context tokens (`:51`, `:79`, `:107`), the pending-reply
marker (`:125`, `:154`, `:174`, `:204`), and the reply caches (`:269`, `:281`).
The bridge core sees only the channel-neutral half.

The context tokens are mirrored to disk by `listener/context_store.py`
(`class ContextStore` at `listener/context_store.py:62`) so a restart does not
kill the reply channel.

### The per-user session registry

`listener/user_sessions.py` — the bounded map from one WeChat user to one agent
session, used only in multi-user mode. `class UserSessionRegistry`
(`listener/user_sessions.py:111`), `session_for` (`:125`), `register` (`:145`).
`sanitize_session_id` (`:33`) derives a CLI-valid session id from a user id and
keeps two users from collapsing onto one id; `user_workspace` (`:98`) derives
one user's folder under the configured workspace root, and
`is_safe_folder_name` (`:58`) refuses a name that could escape it.

The listener resolves a user's session before dispatch
(`listener/weixin_listener.py:1210`), builds that user's agent client on first
contact (`listener/weixin_listener.py:538`), and gives each session its own
queue, event, and worker (`listener/weixin_listener.py:1287`). The registry and
the client map are bounded by `TOPSAILAI_IM_USER_SESSIONS_MAX`
(`listener/config.py:153`).

### The hooks

`hooks/` — scripts and Hook Point Modules TopsailAI runs inside the agent's
lifecycle. They are stdlib-only, never import the listener, and reach the
bridge only through the socket.

| Hook | Fires | Action | Evidence |
|---|---|---|---|
| `hooks/weixin_reply.py` | after every final answer | `reply_agent` | `hooks/weixin_reply.py:389` |
| `hooks/weixin_notice.py` | before an input prompt | `notify_pending` | `hooks/weixin_notice.py:336` |
| `hooks/weixin_tool_notify.py` | around a mutating tool call | `send` | `hooks/weixin_tool_notify.py:1314` |
| `hooks/weixin_summary_notify.py` | around a context summary | `send` | `hooks/weixin_summary_notify.py:431` |

The first two are short-lived scripts; the last two are Hook Point Modules that
run inside the agent process. A member agent's answer is suppressed by
`TOPSAILAI_TASK_ID` (`hooks/weixin_reply.py:304`). The reply hook carries the
session id the CLI forwards (`hooks/weixin_reply.py:257`), and when the bridge
socket does not exist it writes the answer directly to the message store as an
`agent -> im_web` record (`hooks/weixin_reply.py:107`), so the page still shows
it while the listener is down. `TOPSAILAI_IM_TOOL_NOTIFY_ENABLED`
(`hooks/weixin_tool_notify.py:185`) is checked in `main`
(`hooks/weixin_tool_notify.py:1314`) before `build_notice`
(`hooks/weixin_tool_notify.py:1259`), so one key silences the whole notice class.
The Manager's control class is the exception: `is_manager_control_call`
(`hooks/weixin_tool_notify.py:1039`) covers both control families - the `ac`
control commands and the `operate_task_pool` control actions - and is sent even
while that key is off, because the key exists to silence the noisy task-pool
notices and the operator asked to see what the Manager dispatched. Every notice
is one readable English sentence built by `_task_pool_summary` and
`_ac_summary`, and a text the Hook Point payload truncated is recovered from the
session events file by `_recover_tool_args`.

### The plugin tools

`plugin_im/` — the tools the agent calls. `plugin_im/weixin_bridge.py`
is the shared socket client (`class BridgeConfig` at
`plugin_im/weixin_bridge.py:40`, `load_config` at
`plugin_im/weixin_bridge.py:55`, `call_bridge` at
`plugin_im/weixin_bridge.py:93`); it exports no `TOOLS`, so it is never
registered as a tool itself. `plugin_im/weixin_direct_store.py` is the
shared stdlib store reader and writer used when the listener is not running
(`resolve_store_url` at `plugin_im/weixin_direct_store.py:87`,
`record_im_web_message` at `:182`, `read_recent` at `:249`).

| Module | Tool | Action | Evidence |
|---|---|---|---|
| `plugin_im/im_chat.py` | `im-reply` | `reply_now` | `plugin_im/im_chat.py:70` |
| `plugin_im/im_media_tool.py` | `im-media_tool-send_media` | `send_media_now` | `plugin_im/im_media_tool.py:68` |
| `plugin_im/im_tool.py` | `im-tool-send`, `-send_media`, `-recent`, `-status` | `send`, `send_media`, `recent`, `status` | `plugin_im/im_tool.py:39`, `:76`, `:122`, `:160` |

`plugin_im/im_tool.py` is disabled by default
(`plugin_im/im_tool.py:312`), because enabling it would also expose the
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
(`endpoints/im_web/im_web_server.py:93`), HTTP handler
(`endpoints/im_web/im_web_server.py:294`), entry point
(`endpoints/im_web/im_web_server.py:542`).

It uses four existing bridge actions and adds none: `status`
(`endpoints/im_web/im_web_bridge.py:90`), `recent`
(`endpoints/im_web/im_web_bridge.py:105`), `inject_inbound`
(`endpoints/im_web/im_web_bridge.py:192`), and `send_media`
(`endpoints/im_web/im_web_bridge.py:220`).

The page polls `api/messages` every 2 s
(`endpoints/im_web/im_web_page_script.py:587`), which reads the listener's
recent view through `recent` with `include_outbound`, `include_meta`, and
`persisted` (`endpoints/im_web/im_web_bridge.py:147`). The in-memory buffer is
the listener's own bounded deque of 200 messages per direction
(`listener/state.py:29`), and the bridge caps one read at 50
(`listener/bridge_server.py:1103`), which is also the channel's default
(`endpoints/im_web/im_web_config.py:33`). A read is bounded by the request's
`limit` query parameter, resolved by `_effective_limit`
(`endpoints/im_web/im_web_server.py:117`): the configured maximum stays the
ceiling, an absent value keeps it, and the same bound is passed to the durable
fallback read. The page keeps a cursor: `refresh`
asks for messages after the newest id it holds
(`endpoints/im_web/im_web_page_script.py:299`) and `loadOlder` asks for messages
before the oldest (`endpoints/im_web/im_web_page_script.py:318`), both through
the `after_id` / `before_id` parameters of `recent`
(`listener/bridge_server.py:1126`). A session filter box narrows the view
through the same action's `session_id` parameter
(`endpoints/im_web/im_web_page_script.py:45`).

Both reads land in one list through `mergeMessages`
(`endpoints/im_web/im_web_page_script.py:168`), which drops a message already
held by id and, when a read carries no id, by a content key of timestamp,
source, and text (`endpoints/im_web/im_web_page_script.py:164`). The durable
reader selects the row id (`plugin_im/weixin_direct_store.py:283`), so a
socket read and a durable read of the same message agree on its identity. Each
message's meta line shows that id first, then source, destination, kind,
direction, delivery, the business marker when the message carries one, and time
(`endpoints/im_web/im_web_page_script.py:248`). The provenance labels are
gated by `SHOW_META`, which the server injects from
`TOPSAILAI_IM_IM_WEB_SHOW_META` and which is off by default, so the
default page keeps only the time and the quote action.

It has **no cache of its own**: it never imports the message store, never reads
the listener's state files, and never owns the bot token. One recorded
exception: when the bridge socket is unreachable the listener is not running, so
the read falls back to the durable message store through the shared stdlib
reader and the page reports that the listener is down
(`endpoints/im_web/im_web_server.py:151`,
`endpoints/im_web/im_web_bridge.py:163`). Because it is a reader rather than a
delivery channel, a stopped web process means nothing "fails to send" — the
listener keeps working and the page simply shows nothing until it is started
again.

A message typed on the page goes through `POST /api/send`
(`endpoints/im_web/im_web_server.py:414`), which injects it into the listener's
intake as source `im_web` and sends nothing to WeChat
(`endpoints/im_web/im_web_server.py:179`). An upload goes through
`POST /api/media` (`endpoints/im_web/im_web_server.py:452`), is written into
the channel's upload directory (`endpoints/im_web/im_web_media.py:109`), is
sent by the bridge's `send_media`, and is deleted once the bridge answers.

The page also carries a quote action: choosing a message prefixes the sent text
with a `[Quoted message] ... [End quote]` block
(`endpoints/im_web/im_web_page_script.py:385`), and an incoming text in that
shape is rendered with the quoted part collapsed
(`endpoints/im_web/im_web_page_script.py:197`).

A sidebar browses one configured `topsailai-data` ledger object through
`GET /api/ledger/tree` and `GET /api/ledger/file`
(`endpoints/im_web/im_web_server.py:361`), served by
`class LedgerReader` (`endpoints/im_web/im_web_ledger.py:72`). The object id is
configuration (`TOPSAILAI_IM_LEDGER_OBJECT`,
`endpoints/im_web/im_web_config.py:68`); an empty value disables the browser.
The CLI it runs is configuration too (`TOPSAILAI_IM_LEDGER_CLI`,
`endpoints/im_web/im_web_config.py:69`, default `topsailai-data`), and the unit
publishes the CLI's install directory on its own PATH because systemd gives a
service a minimal PATH that never includes it. The reader is read-only, refuses
a path that traverses, reads only Markdown files, and caps one file at 256 KiB
(`endpoints/im_web/im_web_ledger.py:16`).

Below 800 px the sidebar is hidden and a header toggle opens it as a full-screen
panel; Escape or the panel's close button returns to the chat. The same breakpoint
collapses the header to one line: the session filter and the Ledger button move
into `#header-details`, which the header toggle opens, while the desktop header
keeps `display: contents` so its flex row is unchanged.

The page markup, script, and style are four modules:
`endpoints/im_web/im_web_page.py` (`render_page` at `:55`),
`endpoints/im_web/im_web_page_script.py` (with the pure Markdown parser in
`endpoints/im_web/im_web_page_parser.py`), and
`endpoints/im_web/im_web_page_style.py`.

### The TCP adapter channel

`endpoints/tcp_channel/` — a sibling channel beside im_web and WeChat: a
**bridge-socket client in its own process** that offers an HTTP endpoint on a TCP
port, so a network client reaches the same four bridge actions the local page
uses. It is off by default (`TOPSAILAI_IM_TCP_CHANNEL_ENABLED`), so a
deployment that sets nothing keeps the Unix socket path unchanged.

`class TcpChannel` (`endpoints/tcp_channel/tcp_channel_server.py:71`), HTTP
handler (`endpoints/tcp_channel/tcp_channel_server.py:268`), entry point
(`endpoints/tcp_channel/tcp_channel_server.py:427`). One route,
`POST /api/action`, carries a JSON object whose `action` names one of the four
existing actions: `status`, `recent`, `inject_inbound` and `send_media`
(`endpoints/tcp_channel/tcp_channel_bridge.py:53`). The adapter adds no bridge
action, so the dispatch table stays at eleven.

The socket's `0600` same-host trust model does not carry over to TCP, so the
network transport is guarded by a bearer token read from
`TOPSAILAI_IM_TCP_CHANNEL_TOKEN`: an enabled channel with an empty token
refuses to start, every request must carry `Authorization: Bearer <token>`
compared in constant time, the bind stays loopback by default, a request whose
Host header is not an allowed host name is refused, the content type must be
`application/json`, and the body is bounded at 64 KiB. A write addresses the
configured operator from the first entry of `TOPSAILAI_IM_ALLOWED_USERS`,
never a caller-supplied recipient, and a media send is accepted only for a path
inside `TOPSAILAI_IM_TCP_CHANNEL_MEDIA_DIR`.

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
| `listener/command_errors.py` | the shared command error type and JSON boundary helper | `listener/command_errors.py:17` |
| `listener/slash_commands.py` | parses and runs cluster commands | `listener/slash_commands.py:615` |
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
| `listener/config.py` | the listener's configuration boundary | `listener/config.py:156` |

`listener/pipe_writer.py` (`listener/pipe_writer.py:168`) is imported only by
tests today; delivery to the agent goes through the CLI, not through this
module.

## The inbound path

Every inbound message ends in the same place: `_handle_inbound`
(`listener/weixin_listener.py:1107`). There are four entry points.

1. **WeChat poll.** `_poll_forever` (`listener/weixin_listener.py:890`) calls
   `WeixinAdapter.poll` and hands each accepted message to `_handle_inbound`
   (`listener/weixin_listener.py:917`).
2. **Bridge socket `inject_inbound`.** `_action_inject_inbound`
   (`listener/bridge_server.py:930`) calls the listener's `_inject_inbound`
   (`listener/weixin_listener.py:950`), which builds the same `InboundMessage`
   and calls `_handle_inbound` (`listener/weixin_listener.py:1107`). The
   scheduler CLI and the im_web page both arrive this way.
3. **Scheduler.** `endpoints/scheduler/weixin_inject.py` sends
   `inject_inbound` with source `scheduler`.
4. **im_web page.** `POST /api/send` calls `inject_inbound` with source
   `im_web` (`endpoints/im_web/im_web_bridge.py:192`).

The hooks are **not** inbound entry points: they only send outbound.

`_handle_inbound` runs its gates in a fixed order: allowlist
(`listener/weixin_listener.py:1121`), the single-special-character guard
(`listener/weixin_listener.py:1133`), the context-token cache
(`listener/weixin_listener.py:1144`), command dispatch
(`listener/weixin_listener.py:1149`), the short and blocked-text guard
(`listener/weixin_listener.py:1163`), the session lookup
(`listener/weixin_listener.py:1176`), the recent buffer
(`listener/weixin_listener.py:1177`), and finally the bus
(`listener/weixin_listener.py:1192`).

The contract requires the outbound drain wake (`_wake_outbound_flush`) for every
inbound message, including one a guard drops, because the arrival of a message
from WeChat is the proof that the channel is healthy and the cached queue should
be consumed (`docs/Contract.md` S-13). In the code as it stands the wake is
issued after the single-special-character guard, so a lone punctuation mark
returns before it; moving the wake ahead of the guards is the implementation
side of that rule and is tracked separately.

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
        session_id=session_id,
    )
)
```

(`listener/weixin_listener.py:1192-1203`.)

**The destination is the caller-written `destination` field, not a decision
made from the message content.** Inbound hardcodes `agent`
(`listener/weixin_listener.py:1196`). `resolve`
(`im_bridge/im_bridge.py:230`) splits the value on commas, defaults an empty
value to `agent`, and looks each name up in the endpoint registry; an
unregistered name raises `UnknownDestination` and nothing is delivered. Routing
is by endpoint identity, never by a substring of the text.

From there `AgentEndpoint.deliver` (`endpoints/agent/agent_endpoint.py:34`)
calls `_enqueue_agent_message` (`listener/weixin_listener.py:1251`), which
appends to the queue of the session that serves this user (the shared queue in
single-user mode, `listener/weixin_listener.py:1287`), refuses when that queue
is at its bound (default 100, `listener/config.py:45`), and marks the pending
reply (`listener/weixin_listener.py:1281`). The Agent adaptor therefore follows
the same rule as the WeChat adaptor: the bridge only enqueues, a successful
enqueue is the delivery success the bus records, and the adaptor's worker
consumes the queue. A message the agent cannot consume stays queued — the
worker re-appends it to the front and retries after `QUEUE_RETRY_S` — and the
bound is the only growth control. Unlike the WeChat queue, a full Agent queue
refuses the enqueue with `QueueFull` instead of dropping the oldest entry,
because an inbound operator message is a distinct event and silently dropping
one would lose it. The delivery worker
`_deliver_forever` (`listener/weixin_listener.py:782`) or, in multi-user mode,
that session's own worker (`listener/weixin_listener.py:797`) pops one message
at a time and calls `TopsailAICliAgent.deliver`
(`listener/weixin_listener.py:848`), which reaches the agent through the CLI.

`inject_btw` is the non-launching counterpart: `_action_inject_btw`
(`listener/bridge_server.py:1004`) calls `_inject_btw`
(`listener/weixin_listener.py:985`), which delegates to
`TopsailAICliAgent.deliver_btw` (`endpoints/agent/topsailai_cli_agent.py:829`)
and refuses when no live process is recorded. It bypasses the inbound intake
entirely. A request naming a session id in the bridge's exclude list is refused
before the callback runs (`listener/bridge_server.py:1051`).

## The outbound path

Every outbound text goes through `deliver_or_cache`
(`listener/reply_cache.py:560`) and then `_send_text`
(`listener/weixin_listener.py:1424`), which calls
`WeixinAdapter.send_text` (`endpoints/weixin/weixin_adapter.py:1478`). The
bridge reaches it through the channel policy's `deliver`
(`endpoints/weixin/weixin_channel_policy.py:125`).

The bridge actions that reach it are `send` (`listener/bridge_server.py:326`),
`reply_pending` (`listener/bridge_server.py:528`), `reply_agent`
(`listener/bridge_server.py:575`), and the shared `_send_to_pending` used by
`notify_pending` and `reply_now` (`listener/bridge_server.py:857`). The
listener's own command and rejection replies use the same call
(`listener/weixin_listener.py:1346`, `listener/weixin_listener.py:1389`).

`_send_text` records the outbound message **before** the send is attempted
(`listener/weixin_listener.py:1454`) and marks its delivery outcome afterwards, so a
failed WeChat send still appears on the im_web page labelled with the channel
that failed. Media follows the same shape through `_send_media`
(`listener/weixin_listener.py:1554`).

The outcome is classified by `is_ambiguous_delivery`
(`im_bridge/im_bridge.py:69`). Only a provable platform refusal — an HTTP 2xx
carrying a non-zero business `ret`, or any 4xx — records `failed`. A timeout, a
connection reset, a 5xx, or an unparseable response records `sent`, because the
WeChat platform may already hold the message in its own cache queue and only the
answer was lost. The classification decides whether the entry stays queued: a
provable refusal keeps it queued for the next drain pass, while an ambiguous
outcome is counted as delivered and is never resent.

On a provable refusal, the drain releases the claim, reports the cause through
`on_error`, and stops the pass while the flush-on-inbound switch
(`TOPSAILAI_IM_OUTBOUND_FLUSH_ON_INBOUND`) or the configured retry interval
(`TOPSAILAI_IM_OUTBOUND_RETRY_S`) is on (`listener/reply_cache.py:559`).
The entry stays in the queue and is retried on the next wake (an inbound message)
or after that interval, so the remaining entries keep their order. When both are
off, the refused entry is dropped and the pass continues with the next entry.

The message store is written through the bus, never directly: `dispatch`
records the message (`im_bridge/im_bridge.py:354`), and the listener records
the outbound leg with `bus.record` (`listener/weixin_listener.py:1698`). The
stored row carries `source`, `source_kind`, `destination`, `user_id`, `text`,
`kind`, `timestamp_ms`, `direction`, `delivery`, `session_id`, `marker` and
`created_at_ms` (`im_bridge/message_store.py:86`).

## Which process runs what

| Piece | Runs as | Evidence |
|---|---|---|
| `listener/weixin_listener.py` | resident systemd service `topsailai-im.service` | `docs/Deployment.md:27` |
| `listener/bridge_server.py` | the same process as the listener | `listener/weixin_listener.py:220`, `:662` |
| `im_bridge/im_bridge.py` | the same process as the listener | `listener/weixin_listener.py:202` |
| `im_bridge/message_store.py` | the same process as the listener | `listener/weixin_listener.py:197` |
| `endpoints/agent/agent_endpoint.py`, `endpoints/weixin/user_wechat_endpoint.py` | the same process as the listener | `listener/weixin_listener.py:204-205` |
| `endpoints/im_web/im_web_server.py` | resident systemd service `topsailai-im-web.service` | `docs/Deployment.md:32` |
| TopsailAI agent | one headless agent session, launched through the CLI | `docs/Deployment.md:33` |
| `hooks/weixin_reply.py`, `hooks/weixin_notice.py` | short-lived hook process per event | `docs/Deployment.md:28-29` |
| `hooks/weixin_tool_notify.py`, `hooks/weixin_summary_notify.py` | Hook Point Module inside the agent process | `docs/Deployment.md:30-31` |
| `endpoints/scheduler/weixin_inject.py` | a command-line client, run on demand | `endpoints/scheduler/weixin_inject.py:223` |

The listener process therefore hosts the bus, both endpoints, the message store
and the socket server. The im_web channel is a second process that owns no
credential and no conversation state. The agent is a third process, not a child
of the listener: it is launched through the CLI, which reparents it. In
multi-user mode there is one agent session per WeChat user, each with its own
target record (`listener/weixin_listener.py:570`).

## Who calls whom

| Caller | Calls | Through | Evidence |
|---|---|---|---|
| WeChat iLink API | `WeixinAdapter.poll` | HTTPS long poll | `endpoints/weixin/weixin_adapter.py:1095` |
| `WeixinAdapter.poll` | `_handle_inbound` | in-process | `listener/weixin_listener.py:917` |
| `_handle_inbound` | `ImBridge.dispatch` | in-process | `listener/weixin_listener.py:1192` |
| `ImBridge.dispatch` | `AgentEndpoint.deliver` | endpoint registry | `im_bridge/im_bridge.py:329` |
| `AgentEndpoint.deliver` | `_enqueue_agent_message` | callback | `endpoints/agent/agent_endpoint.py:34` |
| `_deliver_forever` | `TopsailAICliAgent.deliver` | in-process | `listener/weixin_listener.py:848` |
| `TopsailAICliAgent.deliver` | the agent | `topsailai runtime send` / `runtime btw` | `endpoints/agent/topsailai_cli_agent.py:958`, `:998` |
| `TopsailAICliAgent` | the agent | `topsailai workspace agent` | `endpoints/agent/topsailai_cli_agent.py:652` |
| hooks | `BridgeServer` | Unix socket, JSON line | `hooks/weixin_reply.py:398` |
| plugin tools | `BridgeServer` | Unix socket, JSON line | `plugin_im/weixin_bridge.py:93` |
| `BridgeServer` | `ChannelPolicy.deliver` | in-process | `listener/bridge_server.py:354` |
| `ChannelPolicy.deliver` | `deliver_or_cache` | in-process | `endpoints/weixin/weixin_channel_policy.py:134` |
| `deliver_or_cache` | `_send_text` | callback | `listener/reply_cache.py:560` |
| `_send_text` | `WeixinAdapter.send_text` | in-process | `listener/weixin_listener.py:1467` |
| `_send_text` | `ImBridge.record` | in-process | `listener/weixin_listener.py:1698` |
| `ImBridge.record` | `MessageStore.record_id` | in-process | `im_bridge/im_bridge.py:259` |
| im_web page | `ImWebChannel` | HTTP, loopback | `endpoints/im_web/im_web_page_script.py:366` |
| `ImWebChannel` | `BridgeServer` | Unix socket, JSON line | `endpoints/im_web/im_web_bridge.py:65` |
| `ImWebChannel` | `LedgerReader` | `topsailai-data` CLI | `endpoints/im_web/im_web_ledger.py:75` |
| scheduler CLI | `BridgeServer` | Unix socket, JSON line | `endpoints/scheduler/weixin_inject.py:223` |
| `ClusterStateWatcher` | `_inject_btw` | in-process | `listener/weixin_listener.py:1105` |

## What is not a component

- **im_web is not a registered endpoint.** It reads the conversation through
  `recent` with `include_outbound` instead of receiving a bus delivery, and it
  appears in the source vocabulary as a message source
  (`endpoints/im_web/im_web_bridge.py:42`). See `docs/Contract.md:435`.
- **The channel policy is not a component.** It is a protocol the bridge core
  calls; the WeChat implementation lives in the WeChat endpoint folder and the
  core never imports it.
- **The reply cache is not durable state.** It is in memory only; a restart
  drops it on purpose. The queue is the live outbound path, not a replay log:
  a restart loses the queued entries, and the pending-reply marker plus the
  per-agent digest suppression cover the same-turn duplicate.
- **`listener/pipe_writer.py` is not on the live path.** Only tests import it.
- **`reply_pending` has no live caller today.** The action exists and is
  tested, but the final-answer hook uses `reply_agent` instead.
- **The `web` reply-cache direction has no live caller today.** The direction
  and its bound exist in code; every current send uses the `wechat` direction,
  and the drain worker consumes only the `wechat` queue.

## Related documents

- `docs/Contract.md` — the boundary map and the seam rules.
- `docs/PRD.md` — the product positioning and the message structure.
- `docs/DEVELOPMENT.md` — setup, build, test, and the design decisions.
- `docs/Deployment.md` — what runs on a host and how it is installed.
- `docs/Environment_Variables.md` — every configuration variable.
- `docs/State_Hooks.md` — the reaction scripts bound to a state transition.
