---
maintainer: AI
author: DawsonLin
workspace: .
ProjectFolder: .
ProjectRootFolder: .
ProjectCode: topsailai-im
programming_language: python
---

# Development

Setup, build, test, and the design decisions behind the bridge. Deployment on a
host is documented in `Deployment.md`; the boundary map is in `Contract.md`.

## Requirements

- Python 3.11 or newer, managed with `uv`.
- A WeChat account that can be logged in by QR scan.
- An agent cluster endpoint reachable from this machine, for the slash commands
  that talk to a running agent.

## Setup

Install the dependencies into a local virtual environment:

```bash
uv sync
```

`config/im.env` is the operator configuration template. It documents every
variable, and the authoritative reference for the variables themselves is
`Environment_Variables.md`. The installed service does not read this file: it
sources the gateway copy at `{TOPSAILAI_HOME}/gateway/im/im.env`,
which `scripts/install-service.sh` seeds from this template when it is absent.

## Build and test

The `Makefile` is the single entry point. Run `make help` for the full list.

| Target | What it does |
| --- | --- |
| `make build` | Resolves the dependency lock without installing the project. |
| `make test` | Runs the unit, integration, and BDD suites. |
| `make package` | Assembles the listener payload under `.tmp/deb`. |
| `make deb` | Builds the listener Debian package from the payload. |
| `make package-im-web` | Assembles the im_web channel payload under `.tmp/deb-im-web`. |
| `make deb-im-web` | Builds the im_web channel Debian package from its payload. |
| `make verify-package` | Installs the listener package into a throwaway root and checks the layout. |
| `make verify-im-web-package` | Installs the im_web channel package into a throwaway root and checks the layout. |
| `make sync-check` | Confirms `VERSION` and the package version agree. |
| `make release` | Cuts a release: verifies the version, tags, pushes, and verifies the tag. |
| `make clean` | Removes build output. |

Run a single suite directly:

```bash
./scripts/test.sh --ignore=tests/integration
```

The test script accepts the same arguments as the test runner, so a single file
or directory can be selected. Tests run without colour by default.

## Layout

```text
listener/          The long-running bridge process and the shared runtime.
im_bridge/         The message bus core and its ORM message store.
endpoints/         One folder per endpoint: weixin/, im_web/, agent/, scheduler/.
plugin_im/     The tool the agent calls to send a message back.
hooks/             Event hooks the bridge installs into the agent.
config/            Operator configuration templates.
deploy/            Service unit and packaging resources.
scripts/           Start, stop, login, install, and test helpers.
tests/             Unit, integration, and BDD suites.
docs/              This documentation.
```

## Design decisions

### The bridge owns a session, not a conversation

The bridge launches an agent session and keeps a record of it. The record is the
authority for what is running: the session identifier, the process generation,
and the workspace. Everything else — liveness, counters, the last observation —
is read from the listing, never inferred from a local guess.

A failed or malformed observation is reported as unknown, not as absent. A query
that did not answer is not evidence that no agent is running.

### A restart must not destroy the agent

The agent is the valuable state. `systemctl restart` stops the bridge and starts
it again, and the next start adopts the live process from the target record,
including a replacement generation. The service therefore runs with
`KillMode=process`, not `control-group`: systemd signals only the main process,
so the agent, which is launched in its own session and process group, survives.

The agent is asked to leave only by an explicit intent — a human SIGINT at a
terminal, or the marker written by `scripts/stop.sh` before `systemctl stop`.
Even then it is only asked: a mid-task agent refuses and is left running.

### Stopping is a two-step, identity-checked operation

`scripts/stop.sh` writes a marker, stops the service, and asks the agent to
leave. The listener asks the agent to leave on its own first and signals it only
when that is not possible. Both forms of the request carry the process
generation, which is the only thing that distinguishes the recorded process from
a later process that reused the same session identifier. A mismatched generation
is rejected and the live process is left alone.

The graceful form is a preference, never a substitute for confirmation. It is
refused unless the session lock is idle and the agent is waiting for input, so a
busy agent is never interrupted mid-turn. A refusal, a delivery failure, a
failed listing query, or a timeout all fall back to the signal form. A failed
stop never blocks the rest of shutdown.

### The resident cluster state watcher replaces the interactive `watch -t`

The interactive `agent-cluster-cli watch -t` command cannot run unattended: any keypress ends it, including a command the agent sends to the tmux REPL. For resident state-change notifications, the bridge owns a watcher that polls `agent-cluster-cli list --json` at a bounded interval and delivers transition reports through the bridge socket. The watcher survives listener restarts and does not depend on a terminal session.

The watcher is enabled by default and reports only transitions whose target state is configured, because a generation change is a replacement, not a state transition. A session first observed in the target state of a configured transition is reported once, because a session that finishes its first turn inside one poll interval is never seen in its previous state; the persisted state file is the restart baseline, so a restart does not turn a known session into a first observation. The state file is bounded and the oldest entries are dropped beyond the bound.

A `waiting_input` transition is confirmed once before delivery: the watcher waits `TOPSAILAI_IM_WATCHER_RECHECK_DELAY_S` seconds (default 30) as a background task, re-reads that one session through `agent-cluster-cli info <session-id> --json` rather than the whole listing, and delivers the report only when the session is still `waiting_input` with the same generation. A session that moved on, changed generation, or that the cluster no longer reports is not reported. A failed read is not evidence that the session left `waiting_input`, so the report is delivered and the reason is logged. The wait runs off the poll loop, so the watcher never stalls, and `stop()` cancels a pending confirmation.

A reported transition also runs the reaction scripts bound to it: every file under `<hooks_dir>/<previous>_to_<state>/`, so adding a reaction is a new script and never a code change. The runner is `listener/state_hooks.py`; the default root is `<state>/state_hooks`, beside the other listener state rather than inside the installed package, because a deb install replaces the package tree. A script runs in its own process group with a bounded timeout, receives the transition as `TOPSAILAI_IM_HOOK_*` environment variables, and receives a whitelisted environment that excludes the bot credential. A failing script is logged and never stops the next one, and never changes the report outcome. The layout, the payload variables and the bounds are in `State_Hooks.md`.

The watcher is implemented in `listener/cluster_state_watcher.py` and is wired into the listener lifecycle in `listener/weixin_listener.py`. It is configured through the `TOPSAILAI_IM_WATCHER_*` environment variables documented in `Environment_Variables.md`.

### Accidental messages are refused before they cost a turn

A message that is exactly one Unicode punctuation or symbol character, such as
`、`, is silently ignored before command dispatch. A lone `/` is excluded on
purpose: it is the command prefix, so the dispatcher owns it and answers it with
the bare-slash error. Emoji are excluded, and letters, digits, CJK ideographs,
real commands, and multi-character messages keep their existing handling. Any
remaining message that is only one character, or
one word of a space-delimited language, is refused with a status reply. Control
tokens, confirmation codes, numeric menu choices, single emoji, and
multi-character text containing digits or punctuation remain deliverable.

The ignored message sends no reply of its own, but it still consumes the WeChat
adaptor's cached outbound queue: receiving a message from WeChat proves the
channel is healthy, and a healthy channel means a cached reply is consumed
instead of left waiting. The ignore suppresses that message's own delivery and
nothing else.

A message whose whole content is a bare shell word is refused the same way. The
list is configuration, and the comparison is exact after trimming and case
folding, never a substring search, so a real request is never swallowed. A
message starting with a slash is never matched by this rule, because a command is
answered by the dispatcher.

An empty blocked-text list falls back to the default list rather than disabling
the rule, because an unset and a deliberately emptied value are
indistinguishable and silently disabling a guard is the worse mistake.

### A mistyped command is never read as prose

An unknown command is refused with an explicit message. A bare slash is not a
command either, and the dispatcher answers it with its own bare-slash error; the
lone-special-character filter excludes `/` so it reaches the dispatcher and never
starts an agent turn.

Only a leading slash counts. A message that starts with an absolute path is
therefore treated as a command and refused as unknown; send it with a leading
word when the intent is to discuss a path.

### Destructive commands take two messages

`/stop` and `/clean` destroy something, so the first message runs nothing. It
resolves the exact target, prints it, and mints a short code bound to the
sender, the action, and the resolved target. The code dies after a configured
interval, and one code is pending per conversation.

Success is read from the receipt, never from the exit code. A stop against a
nonexistent target exits zero while the receipt says the action was rejected, so
the reply names the reason instead of claiming success.

### Status is grouped for a phone screen

`/status` reports the session this bridge launched, taken from its own record,
and never an arbitrary cluster session. The reply is grouped into sections
because a chat window is read on a phone and a proportional font does not line
up padded columns.

A value the source did not report is named `not reported`, never rendered as
zero, because zero is a real measurement. An old observation is reported as
stale with its timestamp, so a frozen reading is never mistaken for a live one.
The listing is the only liveness authority; a second call reads the counters
that survive the process, and a failure of that call is reported beside the
counters and never changes the verdict.

### Load is read from the kernel, never from a shell

`/load` reports the machine this bridge runs on: uptime and load average, core
count and load per core, memory and swap, root filesystem usage, and memory
pressure. It is a local command, so it runs no subprocess and never reaches the
agent.

Every probe reads a portable Linux interface — `/proc/loadavg`, `/proc/uptime`,
`/proc/meminfo`, `/proc/pressure/memory`, `os.cpu_count`, `os.statvfs("/")` —
and all of them share one deadline, `TOPSAILAI_IM_LOAD_TIMEOUT_S`. A probe
that does not finish in time is reported as unfinished, never as a zero
reading, and a value the kernel did not report is named `not reported`. Memory
pressure is optional: a kernel without `/proc/pressure/memory` simply omits
that line. Only aggregate counters are read, so no process command line, host
secret, address, or credential can appear in the reply.

### Clearing the outbound queue is a local command

`/clearcache` clears any queued WeChat replies and reports how many it cleared.
It is a local command, so it runs no subprocess and never reaches the agent.

Only the WeChat queue is cleared. The im_web queue is a separate delivery
direction and the web page reads everything at once, so the reply states that the
im_web queue was not touched. The flushed record and the in-flight claims survive
the clear, because clearing the queue must not make a text that was already
delivered sendable again.

### Commands are executed as data, never as a shell

The cluster CLI is invoked with an argv array and no shell, so shell
metacharacters in a chat message stay literal data. Output is capped below the
bridge's refusal limit with an explicit truncation marker. A timeout kills the
whole process group, so a wrapper's real work cannot survive as an orphan.

The allowlist is checked before dispatch. If it ran after, any stranger who
found the bot could run a destructive command against a live session.

### A destination is a registered endpoint name, not a fixed value set

`im_bridge` routes a message by the name of a registered endpoint
(`im_bridge/im_bridge.py:204` `resolve`). The destination is not a closed list:
`resolve` splits the value on commas, trims each name, defaults an empty value
to `agent`, and looks each name up in the endpoint registry; an unregistered
name raises `UnknownDestination` and nothing is delivered. Several names are
delivered in the named order, and there is no collective name that expands to
several endpoints. The listener registers two endpoints — `agent`
(`endpoints/agent/agent_endpoint.py:21`) and `user_wechat`
(`endpoints/weixin/user_wechat_endpoint.py:17`) — at
`listener/weixin_listener.py:319-320`. The local im_web page is not a registered
destination endpoint: it reads the conversation through `recent` with
`include_outbound` instead of receiving a bus delivery, and `im_web` appears in
the source as a message source (`endpoints/im_web/im_web_bridge.py:41`).

### The im_web channel is a bridge client, not a second listener

The im_web channel lives in `endpoints/im_web/` and runs as its own process beside the listener. It speaks the same JSON-line protocol over the bridge socket through the shared client in `plugin_im/weixin_bridge.py`, so there is one implementation of the socket call and its failure wording. It never owns the bot token, never polls WeChat, and never reads the listener's state files.

It adds no bridge action: it uses the existing `recent`, `status`, `inject_inbound` and `send_media` actions. The page reads `recent` with `include_outbound` and `include_meta`, so it receives one arrival-ordered view carrying `source`, `destination`, `kind`, `direction`, `delivery`, and — when the bridge reported one — the persisted message `id`. The server removes `user_id` before returning the page API. The page puts a message whose source belongs to the user (`user_wechat` or `im_web`) on the right and every other source on the left, and colours the bubble background by source with a prominent tint that the small source, destination and kind labels sit directly on, painting no chip of their own; direction and delivery remain secondary metadata, and a persisted id is shown as a compact `#<id>` label at the start of the meta line. Those provenance labels are one display switch, `TOPSAILAI_IM_IM_WEB_SHOW_META`, off by default: the server injects it into the page script as `SHOW_META`, and with the switch off the meta line keeps only the time and the quote action. A new message scrolls the view only when the reader is already at the bottom; otherwise the scroll position is preserved and a hint offers to jump to the newest message. A text typed on the page enters the listener's normal inbound intake through `inject_inbound` with source `im_web`; the bridge's default destination routes it to `agent`. The channel does not call `send`, so it does not copy that text to external WeChat. Enter submits, while Shift+Enter inserts a newline.

The page posts an explicitly selected image, video, or file to `POST /api/media` as an octet-stream body. The channel writes it into its upload directory and asks `send_media` to deliver it to external WeChat, then deletes the file whether delivery succeeded or failed. This explicit media operation is separate from text input. Markdown is rendered through DOM nodes built with `textContent`; message content is never written as markup.

There is no user identity: no login, account, or user id appears in the page or API. The first entry of `TOPSAILAI_IM_ALLOWED_USERS` supplies the intake context needed by `inject_inbound`; an empty value is refused instead of guessed. Access control is structural: loopback bind by default, an allowed Host check, a required content type and custom header on writes, and bounded request bodies.

The channel ships as its own Debian package, `topsailai-im-web`, with its own unit `topsailai-im-web.service` and configuration template `config/im-web.env`. The listener package does not carry `endpoints/im_web/`, so the channel has one owner. The unit runs `/usr/bin/python3` directly because the channel is stdlib-only Python. `make deb-im-web` builds the package and `make verify-im-web-package` proves its layout and that no secret ships.

## Related documents

- `Deployment.md` — installing and operating on a host.
- `Environment_Variables.md` — every configuration variable.
- `Contract.md` — boundaries, ownership, and invariants.
- `PRD.md` — requirements and acceptance criteria.
