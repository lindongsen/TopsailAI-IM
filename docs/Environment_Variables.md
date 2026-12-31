---
maintainer: AI
workspace: .
ProjectFolder: .
ProjectRootFolder: .
ProjectCode: TOPSAILAI_WEIXIN
programming_language: python
---

# Environment Variables

Every variable is read once in `listener/config.py` and converted into a typed
`ListenerConfig`. Nothing below is read again deeper in the code.

`config/weixin.env` uses the `${VAR:-default}` form, so a value exported by the
operator still wins over the file. The service sources that file with bash
instead of using `EnvironmentFile`, because systemd does not expand `${...}`.

## Bridge settings

| Variable | Type | Default | Meaning |
|---|---|---|---|
| `TOPSAILAI_WEIXIN_STATE_DIR` | path | `<gateway>/workspace/.state` under the service, `<project>/.state` from a checkout | Directory holding the token, lock, bridge socket, and listener log |
| `TOPSAILAI_WEIXIN_BRIDGE_SOCKET` | path | `<state>/bridge.sock` | Unix socket the hooks use to reach the listener |
| `TOPSAILAI_WEIXIN_TOKEN_PATH` | path | `<gateway>/credentials.json` under the service, `<state>/credentials.json` from a checkout | Stored iLink bot credentials |
| `TOPSAILAI_WEIXIN_LOG_PATH` | path | `<state>/listener.log` | Listener log file |
| `TOPSAILAI_WEIXIN_LOG_MAX_BYTES` | int | `5242880` | Rotate the listener log at this size |
| `TOPSAILAI_WEIXIN_LOG_BACKUPS` | int | `3` | Rotated listener logs kept |
| `TOPSAILAI_WEIXIN_BASE_URL` | string | empty | Override the iLink API host; empty means the SDK default |
| `TOPSAILAI_WEIXIN_TIMEOUT_MS` | int | `15000` | HTTP timeout for iLink calls and hook bridge calls |
| `TOPSAILAI_WEIXIN_ALLOWED_USERS` | csv | empty | Inbound `from_user_id` values allowed to drive the agent; empty accepts anyone. The first entry is also the single operator the mid-turn reply tool may address when no WeChat conversation is waiting, which is how a turn started from the ai_team input path, a cluster delivery or a scheduler task can still answer the operator. An empty value leaves no operator, so that fallback stays disabled and the reply is refused instead of guessing a recipient |
| `TOPSAILAI_WEIXIN_CONTEXT_TOKENS` | bool | `1` | Persist conversation context tokens so replies continue after a listener restart; set to `0` to keep them in memory only |
| `TOPSAILAI_WEIXIN_CONTEXT_TOKENS_PATH` | path | `<gateway>/context.tokens.json` under the service, `<state>/context.tokens.json` from a checkout | Owner-only bounded store for the persisted conversation context tokens |
| `TOPSAILAI_WEIXIN_CONTEXT_TOKENS_MAX` | int | `200` | Maximum persisted conversation context tokens; the least recently used entry is dropped beyond this bound |
| `TOPSAILAI_WEIXIN_QUEUE_MAX` | int | `100` | Pending inbound messages before new ones are dropped |
| `TOPSAILAI_WEIXIN_FAILED_REPLY_MAX` | int | `100` | Maximum replies kept in the WeChat outbound queue; the adaptor drains the queue and a provably refused send stays queued and is retried, and the oldest entry is dropped when the bound is exceeded |
| `TOPSAILAI_WEIXIN_WEB_FAILED_REPLY_MAX` | int | `100` | Maximum replies kept in the web outbound queue; the web queue is separate from the WeChat queue, so a burst on one direction never evicts a message of the other |
| `TOPSAILAI_WEIXIN_FAILED_REPLY_TTL_S` | float | `86400` | Seconds a queued reply stays before it is dropped as stale, bounding how long a poison entry can block the queue; the default is 24 hours, and a non-positive value falls back to the default so the queue can never keep entries forever |
| `TOPSAILAI_WEIXIN_REPLY_DEDUPE_WINDOW_S` | float | `300` | Seconds during which a text a flush already delivered is not sent again; the record keeps the most recent 200 texts, and `0` disables the record |
| `TOPSAILAI_WEIXIN_OUTBOUND_RETRY_S` | int | `0` | Seconds the outbound drain worker waits before retrying a provably refused send; `0`, the default, disables the timer retry, and a positive integer retries at that interval |
| `TOPSAILAI_WEIXIN_OUTBOUND_FLUSH_ON_INBOUND` | bool | `1` | Whether an inbound message wakes the outbound drain worker to consume the cached reply queue; `1`, the default, retries a refused reply when the operator messages the bot again and stops the pass at the first error, and `0` restores the timer-only pacing |
| `TOPSAILAI_WEIXIN_PROGRESS` | bool | `1` | Send progress notices into the conversation |
| `TOPSAILAI_WEIXIN_RECEIPT_WINDOW_S` | float | `300` | Sliding window, in seconds, that throttles the two per-message receipts (`Message received.` and `Message delivered to the agent.`) per conversation: every receipt occurrence restarts the window, so a receipt returns only after this much quiet, and a burst of messages does not flood the chat; `0` disables the throttle |
| `TOPSAILAI_WEIXIN_SHORT_MESSAGE_GUARD` | bool | `1` | Silently ignore one Unicode punctuation or symbol character except emoji and the slash command prefix, and refuse other configured short or blocked text, so an accidental send never costs an agent turn; set to `0` to restore unfiltered handling |
| `TOPSAILAI_WEIXIN_SHORT_MESSAGE_REPLY` | string | built-in status line | Reply sent when a message is refused for being too short; an empty value falls back to the built-in wording |
| `TOPSAILAI_WEIXIN_BLOCKED_TEXTS` | csv | `cd,ls,list,lb` | Literal texts refused as a whole message, compared exactly after trimming and case folding; a sentence that merely contains one is still delivered, and a `/`-prefixed command is never matched; an empty value falls back to the default list |
| `TOPSAILAI_WEIXIN_BLOCKED_TEXT_REPLY` | string | built-in status line | Reply sent when a message is refused as a blocked text; an empty value falls back to the built-in wording |
| `TOPSAILAI_WEIXIN_BRIDGE_EXCLUDE_SESSION_IDS` | csv | empty | Session ids the bridge must refuse for `inject_btw` requests carrying a matching `session_id` field, so a producer that loops back into its own session is stopped at the bridge instead of relying on the producer's own guard; a request without `session_id` is never filtered, and an empty value disables the filter |
| `TOPSAILAI_WEIXIN_MEDIA_DIR` | path | `<state>/media` | Directory holding decrypted inbound images, files, voice messages and videos handed to the agent |
| `TOPSAILAI_WEIXIN_OUTBOUND_MEDIA_DIRS` | csv paths | `<workspace>,<state>/media` | Absolute directory roots from which `send_media` may read local files. Paths are resolved before containment checks; a source outside every root or escaping through a symlink is refused. Changes require a listener restart |
| `TOPSAILAI_WEIXIN_CDN_BASE_URL` | string | `https://novac2c.cdn.weixin.qq.com/c2c` | CDN host serving encrypted inbound media |
| `TOPSAILAI_WEIXIN_MEDIA_MAX_AGE_S` | float | `2592000` | Age after which a stored inbound image, file, voice message or video is deleted; the default is 30 days and the value must stay positive |
| `TOPSAILAI_WEIXIN_MEDIA_TIMEOUT_S` | float | `30` | Timeout for one inbound media download |
| `TOPSAILAI_WEIXIN_MEDIA_MAX_BYTES` | int | `20971520` | Size cap for one inbound image, file or voice message; a larger payload keeps its placeholder |
| `TOPSAILAI_WEIXIN_VIDEO_MAX_BYTES` | int | `67108864` | Size cap for one inbound video; a larger payload keeps its placeholder |
| `TOPSAILAI_WEIXIN_MESSAGE_INDEX_PATH` | path | `<state>/messages.json` | Bounded record of observed message ids used to resolve a quote that carries only a `msg_id` |
| `TOPSAILAI_WEIXIN_MESSAGE_INDEX_MAX` | int | `200` | Maximum retained message ids in that record; the oldest entry is dropped beyond it |
| `TOPSAILAI_WEIXIN_MESSAGE_STORE_URL` | url | `sqlite:///<state>/messages.db` | ORM URL of the im_bridge message store; a PostgreSQL URL works without a code change |
| `TOPSAILAI_WEIXIN_MESSAGE_RETENTION_DAYS` | int | `365` | Days a persisted message is kept before it is pruned; a non-positive value falls back to the default |
| `TOPSAILAI_WEIXIN_CONNECT_MARKER` | bool | `1` | Enable the connect-marker gate: when the marker file exists the listener skips WeChat login and polling at startup but keeps the bridge socket, watcher, and agent delivery running; set to `0` to ignore the marker entirely |
| `TOPSAILAI_WEIXIN_CONNECT_MARKER_PATH` | path | `<state>/connect.enabled` | The marker file. Present means do not connect to WeChat; absent means connect; unreadable is logged and treated as absent. Read once at startup, so changing it requires a restart |

## im_web channel settings

The im_web channel is a separate process beside the listener, so it reads its own
variables. It has no user identity and no login; the single recipient it may
address is the configured operator, resolved from the first entry of
`TOPSAILAI_WEIXIN_ALLOWED_USERS`, so no separate recipient key exists.

The five im_web keys live in `config/im-web.env`, which belongs to the
`topsailai-weixin-im-web` package and is declared in its `conffiles`. The five
keys were renamed from `TOPSAILAI_WEIXIN_WEB_*`; the code still reads the old
names as a fallback, and `postinst` copies an operator's old values into the new
file on install. The unit sources the gateway `weixin.env` first and that file second, so a value set in
the gateway file wins over the default here.

| Variable | Type | Default | Meaning |
|---|---|---|---|
| `TOPSAILAI_WEIXIN_IM_WEB_HOST` | string | `127.0.0.1` | Address the im_web channel binds; loopback by default because the channel has no authentication |
| `TOPSAILAI_WEIXIN_IM_WEB_PORT` | int | `8787` | TCP port the im_web channel listens on; an invalid value falls back to the default |
| `TOPSAILAI_WEIXIN_IM_WEB_MAX_MESSAGES` | int | `50` | Ceiling on how many recent messages one page read may ask the bridge for, both directions included; clamped to the bridge's own limit of 50. A request's `limit` query parameter may lower it, never raise it, and an absent `limit` keeps this value |
| `TOPSAILAI_WEIXIN_IM_WEB_ALLOWED_HOSTS` | csv | `localhost,127.0.0.1,::1` | Host names the channel answers to; a request with any other Host header is refused, so a foreign page cannot reach the loopback port through DNS rebinding. An empty value falls back to the loopback names rather than disabling the check |
| `TOPSAILAI_WEIXIN_IM_WEB_UPLOAD_DIR` | path | `<TOPSAILAI_WEIXIN_MEDIA_DIR or <state>/media>/im-web-uploads` | Directory an uploaded file is written to before the bridge sends it. It must sit inside one of the listener's approved outbound-media roots (`TOPSAILAI_WEIXIN_OUTBOUND_MEDIA_DIRS`), or the bridge refuses the send; an empty value derives the default above rather than disabling uploads |
| `TOPSAILAI_WEIXIN_IM_WEB_SHOW_META` | bool | `0` | Whether the page shows the small message metadata line (the compact `#<id>`, `source`, `destination`, `kind`, `direction`, `delivery`). Off by default, because the bubble colour already names the source; `0`, `false`, `no`, `off` and an empty value keep it hidden, any other value shows it |
| `TOPSAILAI_WEIXIN_IM_WEB_TIME_FORMAT` | string | `local` | How a message timestamp is rendered on the page. `local` (the default) shows the message's own local time as `MM-DD HH:MM`; `relative` shows a relative form (`just now`, `N min ago`, `N h ago`) for the recent past and falls back to the local form beyond that. An unknown or empty value falls back to `local` |
| `TOPSAILAI_WEIXIN_LEDGER_OBJECT` | string | empty | topsailai-data object id displayed by the im_web ledger browser; empty disables the browser and no deployment-specific object is guessed |
| `TOPSAILAI_WEIXIN_LEDGER_CLI` | string | `topsailai-data` | Command name or absolute path of the topsailai-data CLI the im_web ledger browser runs. The unit publishes the CLI's install directory on its own PATH at install time, so the bare name normally resolves; set an absolute path when the CLI lives somewhere that PATH does not reach. An empty value keeps the bare name |

The bridge socket and timeout follow the listener's own settings:
`TOPSAILAI_WEIXIN_BRIDGE_SOCKET` and `TOPSAILAI_WEIXIN_TIMEOUT_MS`.

## TCP adapter channel settings

The TCP adapter channel is a sibling channel beside im_web and WeChat: a separate
process that is a client of the bridge socket and offers an HTTP endpoint on a
TCP port. It is off by default, so a deployment that sets nothing keeps the Unix
socket path and every existing behaviour unchanged. It has no user identity and
no login, so the network transport is guarded by a bearer token: an enabled
channel with an empty token refuses to start rather than listening open.

| Variable | Type | Default | Meaning |
|---|---|---|---|
| `TOPSAILAI_WEIXIN_TCP_CHANNEL_ENABLED` | bool | `0` | Whether the TCP adapter channel serves at all. Off by default; `0`, `false`, `no`, `off` and an empty value keep it off, any other value enables it |
| `TOPSAILAI_WEIXIN_TCP_CHANNEL_HOST` | string | `127.0.0.1` | Address the channel binds; loopback by default, and a non-loopback bind also needs its host name in the allowed-host list |
| `TOPSAILAI_WEIXIN_TCP_CHANNEL_PORT` | int | `8788` | TCP port the channel listens on; an invalid value falls back to the default |
| `TOPSAILAI_WEIXIN_TCP_CHANNEL_TOKEN` | string | empty | Bearer token every request must present as `Authorization: Bearer <token>`, compared in constant time. Required when the channel is enabled: an empty value refuses to start instead of listening open |
| `TOPSAILAI_WEIXIN_TCP_CHANNEL_ALLOWED_HOSTS` | csv | `localhost,127.0.0.1,::1` | Host names the channel answers to; a request with any other Host header is refused, so a foreign page cannot reach the port through DNS rebinding. An empty value falls back to the loopback names rather than disabling the check |
| `TOPSAILAI_WEIXIN_TCP_CHANNEL_MEDIA_DIR` | path | empty | The only directory a network caller may name a media file inside; a path outside it, or a symlink escaping it, is refused. An empty value refuses every media send rather than defaulting to a broad root |

The bridge socket and timeout follow the listener's own settings:
`TOPSAILAI_WEIXIN_BRIDGE_SOCKET` and `TOPSAILAI_WEIXIN_TIMEOUT_MS`. The single
recipient a write addresses is the configured operator, resolved from the first
entry of `TOPSAILAI_WEIXIN_ALLOWED_USERS`, so no separate recipient key exists.

## Agent settings

| Variable | Type | Default | Meaning |
|---|---|---|---|
| `TOPSAILAI_WEIXIN_WORKSPACE` | path | `<gateway>/workspace` under the service, `<project>/workspace` from a checkout | Folder the agent is launched in |
| `TOPSAILAI_WEIXIN_MULTI_USER` | bool | `0` | Give every WeChat user their own agent session instead of one shared agent; off by default, so an existing deployment keeps its single agent |
| `TOPSAILAI_WEIXIN_PER_USER_WORKSPACE` | bool | `0` | In multi-user mode, launch each user's agent in its own folder under `TOPSAILAI_WEIXIN_WORKSPACE`, named by the user id; off means every user shares the configured workspace |
| `TOPSAILAI_WEIXIN_USER_SESSIONS_MAX` | int | `200` | Bound of the user-to-session registry, so an unbounded stream of distinct users cannot grow the map until the process is killed |
| `TOPSAILAI_WEIXIN_AGENT_TARGET_PATH` | path | `<state>/agent.target.json` | Latest session record: session id alone while a launch is pending, plus agent PID and process generation once resolved |
| `TOPSAILAI_WEIXIN_SESSION_HISTORY_PATH` | path | `<state>/agent.sessions.json` | Bounded record of the most recent sessions this bridge launched; kept in its own file because `agent.target.json` is deleted once its session is gone |
| `TOPSAILAI_WEIXIN_SESSION_HISTORY_MAX` | int | `5` | How many recent sessions the history keeps; the oldest entry is dropped beyond this bound |
| `TOPSAILAI_WEIXIN_PIPE_WAIT_S` | float | `30` | How long to wait for a live listing row before giving up |
| `TOPSAILAI_WEIXIN_CLI_TIMEOUT_S` | float | `30` | Timeout for one `topsailai` CLI call |
| `TOPSAILAI_WEIXIN_RESTART_BACKOFF_S` | float | `5` | Minimum delay between two launches |
| `TOPSAILAI_WEIXIN_GRACEFUL_WAIT_S` | float | `10` | How long a graceful stop waits for the agent to leave after `/exit` is written |
| `TOPSAILAI_WEIXIN_CLUSTER_CLI_PATH` | path | `/opt/agent-cluster/bin/agent-cluster-cli` | Agent Cluster CLI binary the slash commands run |
| `TOPSAILAI_WEIXIN_CLUSTER_TIMEOUT_S` | float | `10` | Timeout for one Agent Cluster CLI call |
| `TOPSAILAI_WEIXIN_CLUSTER_CONFIRM_TTL_S` | float | `120` | Lifetime of a `/stop` or `/clean` confirmation code |
| `TOPSAILAI_WEIXIN_FAILOVER_ENV_PATH` | path | `/opt/topsailai-weixin-failover/config/failover.env` | Failover env file `/who` reads the role from; only the role key is read |
| `TOPSAILAI_WEIXIN_LOAD_TIMEOUT_S` | float | `2` | Total budget in seconds for one `/load` probe; the budget covers the whole probe, not each file, so a hung read cannot multiply the bound |
| `TOPSAILAI_WEIXIN_AC_CLI_NAME` | string | `topsailai2` | Command name or path of the interactive Agent Cluster REPL that `/ac` drives |
| `TOPSAILAI_WEIXIN_AC_TMUX_NAME` | string | `tmux` | Command name or path of tmux, which hosts the persistent `/ac` session |
| `TOPSAILAI_WEIXIN_AC_TIMEOUT_S` | float | `30` | How long one `/ac` command may take before it is reported as still running |
| `TOPSAILAI_WEIXIN_AC_OUTPUT_MAX_CHARS` | int | `3500` | Cap on the visible text returned for one `/ac` command; an over-long result keeps its head and its tail with a counted elision marker in the middle |
| `TOPSAILAI_WEIXIN_AC_HISTORY_LIMIT` | int | `2000` | tmux scrollback bound for the `/ac` pane, so the session cannot grow without limit |
| `TOPSAILAI_WEIXIN_WATCHER_ENABLED` | bool | `1` | Enable the resident cluster state watcher that polls `agent-cluster-cli list --json` and delivers state-change reports through the bridge; set to `0` to disable |
| `TOPSAILAI_WEIXIN_WATCHER_INTERVAL_S` | float | `10` | Polling interval for the cluster state watcher, in seconds; the value is clamped to the range 2–3600 |
| `TOPSAILAI_WEIXIN_WATCHER_TRANSITIONS` | csv | `running_to_waiting_input` | Comma-separated list of state transitions to report, in the form `<previous>_to_<new>`; only transitions in this list are reported |
| `TOPSAILAI_WEIXIN_WATCHER_STATE_PATH` | path | `<state>/cluster_watcher.json` | Bounded state file the watcher uses to persist the last observed state across restarts; the oldest entries are dropped beyond the bound |
| `TOPSAILAI_WEIXIN_WATCHER_RECHECK_DELAY_S` | float | `30` | Seconds to wait before confirming a `waiting_input` transition; the report is delivered only when a second read of that one session still finds it blocked, and `0` delivers without a re-read |
| `TOPSAILAI_WEIXIN_WATCHER_HOOKS_ENABLED` | bool | `1` | Enable the reaction scripts bound to a reported transition; set to `0` to keep reporting while running no script |
| `TOPSAILAI_WEIXIN_WATCHER_HOOKS_DIR` | path | `<state>/state_hooks` | Root of the reaction scripts; a script under `<root>/<previous>_to_<state>/` is bound to that transition |
| `TOPSAILAI_WEIXIN_WATCHER_HOOK_TIMEOUT_S` | float | `10` | Seconds one reaction script may run before its process group is killed; clamped to 1–300 |
| `TOPSAILAI_WEIXIN_WATCHER_HOOK_BUDGET_S` | float | `30` | Seconds one dispatch may spend across every script bound to one transition |

`TOPSAILAI_WEIXIN_WATCHER_*` variables configure the resident cluster state watcher. The watcher polls `agent-cluster-cli list --json` at a bounded interval and delivers state-change reports through the bridge socket. This replaces the interactive `agent-cluster-cli watch -t` command, which cannot run unattended because any keypress ends it, including a command the agent sends to the tmux REPL. The watcher is enabled by default and survives listener restarts without requiring a terminal session. A `waiting_input` transition is confirmed once after `TOPSAILAI_WEIXIN_WATCHER_RECHECK_DELAY_S` seconds: the confirmation reads that one session through `agent-cluster-cli info <session-id> --json` rather than the whole listing, and the report is delivered only when the session is still blocked; a session that moved on, changed generation, or that the cluster no longer reports is not reported. The wait runs as a background task, so the poll loop never stalls; a failed read is not evidence that the session left `waiting_input`, so the report is delivered and the reason is logged.

`TOPSAILAI_WEIXIN_WATCHER_HOOKS_*` variables configure the reaction scripts bound to a reported transition. A reaction is a file under `<hooks_dir>/<previous>_to_<state>/`, so adding one is a new script and never a code change; a name starting with `.` or `_` is skipped, so one script can be disabled without deleting it. An executable file runs directly, so a reaction may be written in any language; a `.py` file without the executable bit runs through the listener's interpreter. Each script runs in its own process group with a bounded timeout, receives the transition as `TOPSAILAI_WEIXIN_HOOK_*` environment variables, and receives a whitelisted environment that excludes the bot credential. A failing script is logged and never stops the next one, and never changes the report outcome. The default root sits beside the other listener state rather than inside the installed package, because a deb install replaces the package tree and a reaction must survive that.

The `/ac` command names are names, not paths, because the REPL is normally
installed on the operator's PATH and a name keeps the configuration portable. The
bridge still resolves each name to an absolute path before use, searching the
standard system directories and then a login shell, because the service PATH is
minimal and does not contain `/usr/local/sbin`. When a name cannot be resolved the
command fails with an explicit message; the bridge never substitutes a different
program. The tmux socket and the `/ac` state record are derived from
`TOPSAILAI_WEIXIN_STATE_DIR` rather than configured separately, because the
service runs with a private temporary directory and the default tmux socket is not
a stable identity across restarts.

`TOPSAILAI_WEIXIN_CLUSTER_CLI_PATH` is absolute on purpose. The service unit runs
with a PATH that does not contain `/opt/agent-cluster/bin`, so a bare
`agent-cluster-cli` resolves only in an interactive shell and every slash command
would fail under systemd. `TOPSAILAI_WEIXIN_CLUSTER_TIMEOUT_S` stays well below
the poll budget, because a cluster call blocks the reply for that conversation.

`TOPSAILAI_WEIXIN_FAILOVER_ENV_PATH` points at the failover component's own env
file, which is the single source of the `primary`/`secondary` role. The bridge
reads only the role key and streams the file line by line, because the same file
carries the shared secret. A missing or unreadable file makes `/who` report the
role as not reported, never as primary.

`TOPSAILAI_WEIXIN_LOAD_TIMEOUT_S` bounds one `/load` probe. The budget covers the
whole probe rather than each file, so a hung kernel read cannot multiply the
bound by the number of counters. A probe that does not finish inside the budget
is reported as not reported and named as timed out, never as zero, and the reply
still reaches the operator. The default of two seconds is short because the
probe reads a handful of kernel counters; a host that cannot answer in two
seconds is a stalled host.

`TOPSAILAI_WEIXIN_WORKSPACE` is the folder the **agent** runs in, and it is not
the project folder. Three paths are involved:

| Path | Role |
|---|---|
| `<gateway>/workspace` | Agent working directory under the service; a symlink to the real workspace, which holds the agent's own `.topsailai/settings.yaml` |
| `<project>` | Project folder; holds `listener/`, `hooks/`, `config/`, `deploy/` |
| repository root | The git root that contains the project folder |

The listener runs in the project folder, so its relative paths resolve there. The
agent runs in the workspace folder, so it cannot reach this project's source tree.

The target record has two valid shapes. A resolved record names the exact live
process and is the only shape usable for a stop:

```json
{"session_id": "wa-...", "pid": 690948, "process_generation": 648504945}
```

A submitted record names only the generated session and is written immediately
after a launch is accepted, before any process is observable:

```json
{"session_id": "wa-..."}
```

The submitted shape is deliberate. It keeps the latest session authoritative
across readiness timeouts, delivery retries, and listener restarts, so a delayed
launch is resumed instead of duplicated. It is promoted to the resolved shape
once `topsailai workspace list --json` reports a positive PID and generation.

`process_generation` is the identity evidence reported by
`topsailai workspace list --json`. A resolved record without a positive
generation is rejected, because `topsailai workspace kill` requires `-g` and a
record that cannot name the exact process must not be used to stop anything.

## TopsailAI settings the service sets

These belong to TopsailAI, not to this project. They are listed because the
service exports them and they change agent behavior. They live in
`config/weixin.env` (the gateway copy is sourced by the unit), not in the
systemd unit, so an operator can change them without re-running the install
script.

| Variable | Value | Why |
|---|---|---|
| `TOPSAILAI_INPUT_PIPE_ENABLED` | `1` | `topsailai runtime send` writes through the session input pipe |
| `TOPSAILAI_CHAT_MULTI_LINE` | `1` | Without it the agent reads one line and truncates a multi-line message |
| `TOPSAILAI_HOOK_SCRIPTS_POST_FINAL_ANSWER` | `hooks/weixin_reply.py timeout=20` | Sends the agent's answer back to WeChat; a member agent's answer is not sent |
| `TOPSAILAI_HOOK_SCRIPTS_BEFORE_INPUT_MESSAGE` | `hooks/weixin_notice.py timeout=10` | Tells the operator which input the agent waits for |
| `TOPSAILAI_HOOK_SCRIPTS_BEFORE_INPUT_YES` | `hooks/weixin_notice.py timeout=10` | Tells the operator a yes/no confirmation is waiting |
| `TOPSAILAI_HOOK_SCRIPTS_BEFORE_INPUT_DECISION` | `hooks/weixin_notice.py timeout=10` | Tells the operator the agent is blocked on a decision |
| `TOPSAILAI_PLUGIN_TOOLS` | `<project>/plugin_weixin` | Publishes the mid-turn reply tool and the media-send tool; only `weixin_chat.py` and `weixin_media_tool.py` enable themselves, so the conversation-reading tools stay unregistered. The folder must not be named `tools`, because the loader imports a plugin root as a bare top-level package and `tools` resolves to TopsailAI's own package |
| `TOPSAILAI_INTERACTIVE_MODE` | `1` in `.topsailai/settings.yaml` | Interactive mode is what makes the agent ask for input, and only that prompt triggers `BEFORE_INPUT_MESSAGE`; with `0` the operator is never told the agent is waiting |

The systemd unit keeps only host plumbing: `HOME`, `PATH`,
`DBUS_SESSION_BUS_ADDRESS` and `TOPSAILAI_CMD_ENV_KEYS`. Those are host-level
values that must not be overridden by the sourced file.
The project `settings.yaml` environment block overrides a value exported by the
caller, so setting `TOPSAILAI_INTERACTIVE_MODE` there is what actually takes
effect for agents launched in this workspace.

`1` is deliberate, not an oversight. `agent_shell_base.py` resolves
`interactive_enabled` from this variable and, when it is false, replaces
`func_print_pre_input_message` with a no-op. That function is the
`BEFORE_INPUT_MESSAGE` hook, so `0` would silence the notice that tells the
operator the agent is waiting for a message. The agent still blocks on the
session FIFO either way; the difference is only whether the operator is told.

### Enabling the vision tool for inbound images

The bridge hands an inbound image to the agent as an absolute local path, but the
agent can only read that path when a multimodal tool is registered. The tool ships
disabled: `topsailai/tools/multimodal_readonly_tool.py` declares
`FLAG_TOOL_ENABLED = False`, and `is_tool_enabled()` in
`topsailai/tools/base/init.py` honours that flag whenever no allowlist names the
tool.

`TOPSAILAI_ENABLED_TOOLS` is that allowlist, and it is **not** a simple on-switch.
Measured against the installed TopsailAI source with this project's plugin tools
published through `TOPSAILAI_PLUGIN_TOOLS`, the registered tool count is:

| Value | Registered tools | `cmd_tool` | `file_tool` | plugin tool | multimodal |
|---|---|---|---|---|---|
| unset | 25 | yes | yes | yes | no |
| `multimodal_readonly_tool` | 3 | **no** | **no** | **no** | yes |
| `+` | 25 | yes | yes | yes | no |
| `+;multimodal_readonly_tool` | 28 | yes | yes | yes | yes |

A bare tool name is an allowlist, not an addition: naming one tool silently
disables every built-in tool it does not name, which leaves the agent unable to
run a command or edit a file. The `+` entry means "keep the defaults", so the
correct value is:

```text
TOPSAILAI_ENABLED_TOOLS=+;multimodal_readonly_tool
```

`+` alone keeps the defaults and adds nothing, so it does not enable the vision
tool. The separator accepts both `;` and `,`, because the value is parsed with
`separator=''`, which normalises commas to semicolons. A prefix match is enough,
so `multimodal` enables the same three tools.

Set it in the agent workspace `.topsailai/settings.yaml`, not in the service unit:

```yaml
environment:
  _:
    TOPSAILAI_ENABLED_TOOLS: "+;multimodal_readonly_tool"
```

The launcher merges the `environment` block over the inherited process
environment, so this value wins over anything the service exports. The service
unit deliberately leaves the variable unset, because a value without `+` would
disable the built-in tools for every agent it launches.

Enabling the tool registers three actions: `recognize_image`, `recognize_voice`,
and `recognize_video`. `recognize_image` accepts an absolute local path or a URL,
which is why the bridge can pass a file path as plain text.

Without this setting the image still arrives as a path, but the agent has no tool
to open it and will answer from the path string alone.

### Hook binding syntax

Each hook variable carries three parts in one value:

```text
<absolute script path> timeout=<seconds> env_keys=<comma separated names>
The value contains spaces, so it must stay quoted in `config/weixin.env`:

```bash
TOPSAILAI_HOOK_SCRIPTS_BEFORE_INPUT_YES="${TOPSAILAI_HOOK_SCRIPTS_BEFORE_INPUT_YES:-/path/hooks/weixin_notice.py timeout=10 env_keys=TOPSAILAI_WEIXIN_STATE_DIR,TOPSAILAI_WEIXIN_BRIDGE_SOCKET,TOPSAILAI_WEIXIN_TIMEOUT_MS}"
```

An unquoted value is split by the shell into three separate assignments, so the
hook loses `env_keys` and cannot reach the bridge socket. The hook environment
forwards only `HOME`, `PYTHONPATH`, `PATH`, `HOSTNAME`, `SHELL`, the names listed
in `env_keys`, and `TOPSAILAI_INPUT_TIPS`, which TopsailAI always forwards itself.

### Tool-call WeChat notification

`hooks/weixin_tool_notify.py` is a Hook Point Module, not a Script: it is
pointed at by `TOPSAILAI_HOOK_POINTS` and receives the tool-execute payload
directly, so it needs no `env_keys` forwarding. It sends one English WeChat
message for the mutating actions of two tools:

- `ai_team_tool-operate_task_pool`: `submit`, `btw`, `cancel` notify after the
  call; `wait` notifies BEFORE the call, because wait blocks for a long time.
  `status`, `detail` and `list_members` never notify.
- `ac_tool-execute_ac_command`: `start`, `stop`, `btw`, `send`, `interrupt`,
  `resume`, `clean`, `model set`, `project add` and `project remove` notify
  after the call. Read-only commands and read-only subcommands (`model
  registry`, `project list`) never notify.

Every notice is one readable English sentence that names the operation, its
target and the meaningful content, never a raw parameter dump: `Dispatched a
task to wx-dev: do the thing`, `Sent a follow-up to task task-7: please re-run`,
`Cancelled task task-7, task-8`, `Stopped ac.topsail (session res_abc)`,
`Started a new agent on ac.topsail`, `Interrupted ac.topsail (session res_abc)
(soft)`, `Switched ac.ai-dev to model res_abc`, `Added a project to ac.topsail:
/opt/x/workspace`. The compatibility resource positional of `start` is never
printed, because the CLI ignores it and the word `ignored` reads like the
command was ignored. The launch profile ID is never printed either: the Cluster
mints it as an opaque resource ID, which names nothing to the operator and
cannot be resolved to the readable profile name from the argv the hook receives.

Enable it by adding the Module to the two tool-execute points in the agent
environment:

```bash
TOPSAILAI_HOOK_POINTS='{"hook__aibase__before__tool_execute":{"modules":["/opt/topsailai-weixin/hooks/weixin_tool_notify.py"]},"hook__aibase__after__tool_execute":{"modules":["/opt/topsailai-weixin/hooks/weixin_tool_notify.py"]}}'
```

The recipient is the first entry of `TOPSAILAI_WEIXIN_ALLOWED_USERS`, or
`TOPSAILAI_WEIXIN_NOTIFY_RECIPIENT` when set. The bridge socket comes from
`TOPSAILAI_WEIXIN_STATE_DIR` or `TOPSAILAI_WEIXIN_BRIDGE_SOCKET`, and the
bridge timeout is capped at 3000 ms so the Hook Point's five second aggregate
deadline is not consumed. `TOPSAILAI_HOOK_POINTS` is read once at agent
startup, so a running session must be restarted to pick up the change.

`TOPSAILAI_WEIXIN_TOOL_NOTIFY_ENABLED` (bool, default `1`) turns the tool-call
notice class off: set it to `0` and the Module returns before it builds any
notice, so no `operate_task_pool` or `ac` notice is sent. One exception is the
Manager's control class, which covers both families the operator named - the
`ac` control commands and the `operate_task_pool` control actions - and is still
sent while this switch is off, because the switch exists to silence the noisy
task-pool notices and the operator asked to see what the Manager dispatched. It
is on by default, which is the behaviour before the switch existed, and only an
explicit false spelling (`0`, `false`, `no`, `off`) disables it, so a typo cannot
silently silence the notices. The Module runs inside the agent process, so the
value reaches it through the listener's environment and a running agent must be
restarted to pick up a change.

`TOPSAILAI_WEIXIN_MANAGER_AC_CONTENT_NOTIFY` (bool, default `1`) controls
whether the Manager's `ac` control notices carry the call content - the task of
a start, the message of a btw, the input of a send, and the message of an
interrupt - in addition to the operation and the target. The Manager is
recognised by the absence of `TOPSAILAI_TASK_ID`, the same discriminator the
reply and summary hooks use; a member agent always keeps the metadata-only
notice, because the Manager reports the member's result and a second copy of its
text would only duplicate it. The text is read from the option the command uses,
from the positional the CLI accepts, and from the stdin payload when the text
slot is the lone `-` sentinel, in that order. It is bounded to one line of 240
characters. The Hook Point payload bounds every string to 512 characters and
replaces a longer one with its truncation marker, so a long text is recovered
from the session events file, which records the same call with its unbounded
arguments; the read is bounded to the tail of the file and never fatal. When the
recovery finds nothing, the notice says `(too long to show)` instead of
forwarding the marker, and a stdin text that could not be read at all is named
`(sent on stdin)`. The `stop` command carries no reason in the CLI, so its
notice names the endpoint and the target only. It is on by default and only an
explicit false spelling (`0`, `false`, `no`, `off`) turns the content off while
keeping the metadata-only notice.

### Summary WeChat notification

`hooks/weixin_summary_notify.py` is another Hook Point Module bound through
`TOPSAILAI_HOOK_POINTS`. It reports the lifecycle of the two context-summary
layers, `user2agent` and `agent2llm`, as four English WeChat lines per layer:

- `before_summary_generate` fires before the summary request and starts with
  `🔄 `, so the operator knows a summary is running.
- `after_summary_apply` fires once the summary has been applied and starts with
  `✅ `, so the operator knows it finished.
- `error_summary_generate` fires when generation failed and starts with `❌ `,
  naming the error category and the failed stage in words.
- `error_summary_apply` fires when applying failed and starts with `❌ `, naming
  the error category, the failed stage and whether a partial apply is possible.

Every line is one readable English sentence that names the layer in plain words
and never prints a raw field: `Started asking the model to summarize it for the
conversation history you see`, `Finished writing the summary back for the
agent's working context`, `Failed asking the model to summarize it for the
agent's working context (it timed out while asking the model)`. The layer is
named as `the conversation history you see` for `user2agent` and `the agent's
working context` for `agent2llm`; the operation id is never printed, because it
is an opaque identifier that names nothing to the operator.

TopsailAI declares the two `after_summary_generate` points but does not enable
them, so a summary that generated successfully but never applied sends no
completion line. That gap is on the ai core side; this repository cannot and
does not fill it.

The payload carries metadata only (point name, outcome, operation id and the
error classification); no summary body text exists in it and none is forwarded.
The message also carries the identity tag, so the operator can tell which agent
of a shared conversation summarised. A member agent's summary notice is not
sent at all; only the Manager's is.

The eight summary points are bound in `config/weixin.env` together with the two
tool-execute points, and the deployed agent environment therefore needs:

```bash
TOPSAILAI_HOOK_POINTS='{"hook__aibase__before__tool_execute":{"modules":["/opt/topsailai-weixin/hooks/weixin_tool_notify.py"]},"hook__aibase__after__tool_execute":{"modules":["/opt/topsailai-weixin/hooks/weixin_tool_notify.py"]},"hook__context__before__summary_generate_user2agent":{"modules":["/opt/topsailai-weixin/hooks/weixin_summary_notify.py"]},"hook__context__before__summary_generate_agent2llm":{"modules":["/opt/topsailai-weixin/hooks/weixin_summary_notify.py"]},"hook__context__after__summary_apply_user2agent":{"modules":["/opt/topsailai-weixin/hooks/weixin_summary_notify.py"]},"hook__context__after__summary_apply_agent2llm":{"modules":["/opt/topsailai-weixin/hooks/weixin_summary_notify.py"]},"hook__context__error__summary_generate_user2agent":{"modules":["/opt/topsailai-weixin/hooks/weixin_summary_notify.py"]},"hook__context__error__summary_generate_agent2llm":{"modules":["/opt/topsailai-weixin/hooks/weixin_summary_notify.py"]},"hook__context__error__summary_apply_user2agent":{"modules":["/opt/topsailai-weixin/hooks/weixin_summary_notify.py"]},"hook__context__error__summary_apply_agent2llm":{"modules":["/opt/topsailai-weixin/hooks/weixin_summary_notify.py"]}}'
```

The recipient, socket and timeout follow the same rules as the tool-call
notice: the first entry of `TOPSAILAI_WEIXIN_ALLOWED_USERS` (or
`TOPSAILAI_WEIXIN_NOTIFY_RECIPIENT`), the bridge socket, and the 3000 ms cap.
A summary point that sends without a recipient or with the listener stopped is
logged to stderr and skipped, because an observation must never fail the
summary. `TOPSAILAI_HOOK_POINTS` is read once at agent startup, so a running
agent keeps the old bindings until it is restarted.
