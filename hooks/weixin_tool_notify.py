#!/usr/bin/env python3
"""
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-21
Purpose: Tell the WeChat conversation when the agent starts a mutating tool call.

TopsailAI fires the tool-execute Hook Points around every tool call:
hook__aibase__before__tool_execute before the tool body runs,
hook__aibase__after__tool_execute after it returns, and
hook__aibase__error__tool_execute when it raises. This Module is pointed at by
TOPSAILAI_HOOK_POINTS and turns those observations into one English WeChat
message for the mutating actions of two tools:

- ai_team_tool-operate_task_pool: submit, btw, cancel notify after the call;
  wait notifies BEFORE the call, because wait blocks for a long time and the
  operator must learn that the agent started waiting, not that it finished.
  status, detail and list_members are queries and never notify.
- ac_tool-execute_ac_command: start, stop, btw and send notify after the call.
  Every read-only command (list, logs, info, messages, show, profile, ...)
  never notifies.

The message carries metadata only: the tool name, the action, the member or
task id, and the endpoint and resource of an ac command. Message text is never
copied into WeChat, because the hook payload is bounded and masked for audit,
not for forwarding. Two exceptions carry a bounded one-line summary of the
text the call carries, whitespace collapsed and cut with an ellipsis:

- the launch task of an ac start, for every agent (at most TASK_SUMMARY_CHARS
  characters), because the operator cannot otherwise tell which task was
  launched;
- the task or message text of an ac start, btw or stop made by the Manager
  (at most MANAGER_CONTENT_CHARS characters), because the Manager is the one
  agent whose dispatches the operator follows from the phone and needs to see
  what was sent, not only that something was sent. The Manager is recognised
  by the absence of TOPSAILAI_TASK_ID, the same discriminator the reply and
  summary hooks use; a member agent keeps the metadata-only notice.

The full task body is still never forwarded in either case, and the core
bounds the payload itself: a string longer than the core limit arrives as a
truncation marker, which is never forwarded. The compatibility resource
positional of start is never printed, because the CLI ignores it and the word
"ignored" reads like the command was ignored. The launch profile ID is never
printed either: the Cluster mints it as an opaque resource ID, which names
nothing to the operator and cannot be resolved to the readable profile name
from the argv the hook receives.

A Module (not a Script) is the right form here: it receives the payload
directly as keyword arguments and runs in the agent process, so it reads the
agent environment without env_keys forwarding and needs no dependency on the
tool-execute script bridge.

Two rules keep this safe:

1. The notice must never fail the tool call. Every error is written to stderr
   and the Module returns normally, because an observation must not break the
   agent.
2. The bridge call is bounded to three seconds. The Hook Point has a five
   second aggregate deadline and an in-process Module cannot be preempted, so
   a slow bridge must not consume the whole budget.

This Module is stdlib-only and does not import the listener package: the bridge
socket is the only contract between them.

Environment:
    TOPSAILAI_SESSION_ID: The agent's session id, used to read its identity.
    TOPSAILAI_AGENT_NAME: Fallback identity when the session metadata is absent.
    TOPSAILAI_WEIXIN_ALLOWED_USERS: The operator is its first entry.
    TOPSAILAI_WEIXIN_NOTIFY_RECIPIENT: Optional explicit recipient override.
    TOPSAILAI_WEIXIN_STATE_DIR: Optional state directory override.
    TOPSAILAI_WEIXIN_BRIDGE_SOCKET: Optional socket path override.
    TOPSAILAI_WEIXIN_TIMEOUT_MS: Optional bridge timeout override.
    TOPSAILAI_WEIXIN_TOOL_NOTIFY_ENABLED: Set to 0 to stop sending tool-call
        notices; the default is on, which is the behaviour before the switch.
    TOPSAILAI_TASK_ID: Set for a member agent and absent for the Manager; its
        absence is what makes a call a Manager call for the content rule.
    TOPSAILAI_WEIXIN_MANAGER_AC_CONTENT_NOTIFY: Set to 0 to keep the Manager's
        ac start, btw and stop notices metadata-only; the default is on.
"""

import json
import os
import socket
import sys

DEFAULT_STATE_DIR = os.path.join(os.path.expanduser("~"), ".topsailai-weixin")
DEFAULT_TIMEOUT_MS = 15000
MAX_TIMEOUT_MS = 3000
MAX_TEXT_CHARS = 8000
TRUNCATION_MARKER = "\n[tool notice truncated for WeChat]"
# The sub-kind this hook declares on every message it sends: a tool-call notice
# is delivered once and dropped on a provable refusal instead of being
# replayed. The bridge owns the vocabulary; this script is stdlib-only and
# cannot import it, so the value is repeated here as the wire contract.
SUBKIND_NOTICE = "notice"

# A launch task is summarized on one line so the operator can tell which task
# was started. The full body is never forwarded, and the summary is bounded so
# a long task cannot dominate the message.
TASK_SUMMARY_CHARS = 80
TASK_SUMMARY_ELLIPSIS = "..."

TASK_POOL_TOOL = "ai_team_tool-operate_task_pool"
AC_TOOL = "ac_tool-execute_ac_command"

TASK_POOL_BEFORE_ACTIONS = frozenset({"wait"})
TASK_POOL_AFTER_ACTIONS = frozenset({"submit", "btw", "cancel"})

# The control-class commands the operator asked to see. Every one of them is
# rendered as a readable sentence rather than as an argv prefix, because the
# operator reads these on a phone and an argv dump tells him nothing.
AC_MUTATING_COMMANDS = frozenset({
    "start", "stop", "btw", "send", "interrupt", "resume", "clean",
    "model", "project",
})

# The Manager's control notices carry the text the call carries, because the
# operator follows the Manager from the phone and needs to see what was sent.
# The bound is wider than the launch-task summary because a dispatch message is
# usually a sentence rather than a task title, and narrower than the bridge
# limit because several notices can arrive in one turn.
MANAGER_CONTENT_CHARS = 240
MANAGER_CONTENT_COMMANDS = frozenset({"start", "btw", "send", "interrupt"})
MANAGER_CONTENT_ENV = "TOPSAILAI_WEIXIN_MANAGER_AC_CONTENT_NOTIFY"
# The core replaces a payload string longer than its own limit with this
# marker; forwarding it would tell the operator nothing, so it is dropped.
CORE_TRUNCATED_MARKER = "<truncated>"

# The Cluster mints every resource ID with this prefix. A launch profile ID is
# such a resource ID, so it names nothing to the operator and is never printed.
CLUSTER_RESOURCE_PREFIX = "res_"

# Options that consume the next argv element as their value. The command word
# is not always argv[0]: a global option such as --json or -c may precede it,
# and its value must not be mistaken for the command.
AC_VALUE_OPTIONS = frozenset({
    "--auth-mode", "--endpoint", "--endpoint-token", "--event-types",
    "--exclude-event-types", "--folder", "--generation", "--limit", "--lines",
    "--max-bytes", "--max-chars", "--max-events", "--max-tokens", "--profile",
    "--profile-revision", "--server-profile", "--server-url", "--session",
    "--task", "--token", "--wait-timeout-ms", "-c", "-n", "-s", "-t",
})

# The past-tense verb for each control command. The notice is built on the
# after phase, so the operation has already happened and the sentence reads as
# a report of what the Manager did rather than as a command line.
AC_COMMAND_PHRASES = {
    "start": "Started a new agent on",
    "stop": "Stopped",
    "btw": "Sent a message to",
    "send": "Sent input to",
    "interrupt": "Interrupted",
    "resume": "Resumed",
    "clean": "Cleaned up",
    "model": "Changed the model of",
    "project": "Changed the projects of",
}

# The subcommands of the two commands whose second positional is a subcommand
# rather than a target. `model registry` and `project list` are read-only and
# never reach the notice, so only the mutating subcommands are named here.
AC_SUBCOMMAND_PHRASES = {
    ("model", "set"): "Switched",
    ("project", "add"): "Added a project to",
    ("project", "remove"): "Removed a project from",
}

# The interrupt modes the CLI accepts as the first positional. A mode is part
# of the sentence, not a bare token, so the operator reads what kind of
# interrupt was sent.
AC_INTERRUPT_MODES = frozenset({"soft", "hard"})

# The session events file is the only place the complete task or message text
# exists: the Hook Point payload bounds every string to 512 characters and
# replaces a longer one with the truncation marker, while the events record
# carries the unbounded arguments. The read is bounded and never fatal.
EVENTS_TAIL_BYTES = 262144
EVENTS_TOOL_CALL_START = "tool_call.start"

NOTICE_EMOJI = "🛠️"
WAIT_EMOJI = "⏳"
NOTICE_TAG = "[Tool call]"
UNKNOWN_LABEL = "unknown"
WAIT_SENTENCE = "waiting for a task message"

# The switch that turns every tool-call notice off. It is on by default, which
# is the behaviour before the switch existed, and only an explicit false
# spelling turns it off, so a typo cannot silently silence the notices.
DEFAULT_TOOL_NOTIFY_ENABLED = True
TOOL_NOTIFY_ENABLED_ENV = "TOPSAILAI_WEIXIN_TOOL_NOTIFY_ENABLED"
FALSE_SPELLINGS = frozenset({"0", "false", "no", "off"})


def _phase(payload: dict) -> str:
    """Identify the tool lifecycle phase from its point-specific metadata.

    Args:
        payload (dict): The Hook Point payload.

    Returns:
        str: "error", "after", or "before".
    """
    if "error_category" in payload:
        return "error"
    if "duration_sec" in payload:
        return "after"
    return "before"


def _argument_values(payload: dict) -> dict:
    """Return the bounded argument mapping, or an empty dict when absent.

    Args:
        payload (dict): The Hook Point payload.

    Returns:
        dict: The argument values, never None.
    """
    values = payload.get("argument_values")
    return values if isinstance(values, dict) else {}


def _task_pool_action(values: dict) -> str:
    """Return the operate_task_pool action name, or an empty string.

    Args:
        values (dict): The argument values.

    Returns:
        str: The action, lowercased and stripped, or "".
    """
    action = values.get("action")
    if not isinstance(action, str):
        return ""
    return action.strip().lower()


def _ac_argv(values: dict) -> list:
    """Return the ac argv list, decoding a JSON array string when needed.

    Args:
        values (dict): The argument values.

    Returns:
        list: The argv elements, or an empty list when unusable.
    """
    argv = values.get("argv")
    if isinstance(argv, str):
        text = argv.strip()
        if not text.startswith("["):
            return []
        try:
            argv = json.loads(text)
        except (ValueError, TypeError):
            return []
    if not isinstance(argv, list):
        return []
    return [item for item in argv if isinstance(item, str)]


def _ac_command(argv: list) -> str:
    """Return the ac command word, skipping option values.

    Args:
        argv (list): The ac argv list.

    Returns:
        str: The command word, lowercased, or "".
    """
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in AC_VALUE_OPTIONS:
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        return arg.strip().lower()
    return ""


def _ac_command_index(argv: list, command: str) -> int:
    """Return the index of the command word, skipping option values.

    A plain list.index would also match a command word that happens to be an
    option value, such as a task text of "start", so the walk skips option
    values the same way _ac_command does.

    Args:
        argv (list): The ac argv list.
        command (str): The command word to find.

    Returns:
        int: The 0-based index, or -1 when the command word is absent.
    """
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in AC_VALUE_OPTIONS:
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        if arg.strip().lower() == command:
            return index
        index += 1
    return -1


def _ac_positionals(argv: list, command: str) -> list:
    """Return the positional values that follow one ac command.

    Args:
        argv (list): The ac argv list.
        command (str): The command word to start after.

    Returns:
        list: Positional values, excluding option values.
    """
    index = _ac_command_index(argv, command)
    if index < 0:
        return []
    index += 1
    positionals = []
    while index < len(argv):
        arg = argv[index]
        if arg in AC_VALUE_OPTIONS:
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        positionals.append(arg)
        index += 1
    return positionals


def _short_id(value) -> str:
    """Return a compact task id for the message.

    Args:
        value: A task id, short id, or numeric string.

    Returns:
        str: The id as text, or "" when absent.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        return str(int(value))
    if isinstance(value, str):
        return value.strip()
    return ""


def _task_ids(values: dict, key: str) -> list:
    """Return a list of task ids from one argument.

    Args:
        values (dict): The argument values.
        key (str): The argument name, "task_id" or "task_ids".

    Returns:
        list: Non-empty id strings.
    """
    raw = values.get(key)
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("["):
            try:
                raw = json.loads(text)
            except (ValueError, TypeError):
                raw = [text]
        else:
            raw = [text]
    if not isinstance(raw, list):
        raw = [raw]
    ids = []
    for item in raw:
        text = _short_id(item)
        if text:
            ids.append(text)
    return ids


def _submit_requests(values: dict) -> list:
    """Return the (member, task) pairs of a submit request list.

    The task text is the meaningful content of a dispatch, so it is read here
    and bounded by the caller. A request without a member id is skipped.

    Args:
        values (dict): The argument values.

    Returns:
        list: (member_id, task_text) pairs, in request order.
    """
    raw = values.get("requests")
    if isinstance(raw, str):
        text = raw.strip()
        if not text.startswith("["):
            return []
        try:
            raw = json.loads(text)
        except (ValueError, TypeError):
            return []
    if not isinstance(raw, list):
        return []
    requests = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        member = item.get("member_id")
        if not isinstance(member, str) or not member.strip():
            continue
        task = item.get("task")
        requests.append((member.strip(), task if isinstance(task, str) else ""))
    return requests


def _task_pool_summary(action: str, values: dict) -> str:
    """Return the readable summary of one operate_task_pool call.

    The operator reads these on a phone, so each line is a sentence that names
    the action, the target and the meaningful content rather than a bare verb
    and an identifier. The content is bounded to one line of
    MANAGER_CONTENT_CHARS characters.

    Args:
        action (str): The action name.
        values (dict): The argument values.

    Returns:
        str: A short English summary, possibly spanning a few lines.
    """
    if action == "submit":
        requests = _submit_requests(values)
        count = len(requests)
        if count == 0:
            return "Dispatched a task"
        if count == 1:
            member, task = requests[0]
            summary = _task_summary(task, MANAGER_CONTENT_CHARS)
            if summary:
                return f"Dispatched a task to {member}: {summary}"
            return f"Dispatched a task to {member}"
        lines = [f"Dispatched {count} tasks"]
        for member, task in requests:
            summary = _task_summary(task, MANAGER_CONTENT_CHARS)
            lines.append(f"   {member}: {summary}" if summary else f"   {member}")
        return "\n".join(lines)
    if action == "wait":
        return WAIT_SENTENCE
    if action == "btw":
        ids = _task_ids(values, "task_id")
        target = f"task {', '.join(ids)}" if ids else "a task"
        summary = _task_summary(_task_pool_text(values), MANAGER_CONTENT_CHARS)
        if summary:
            return f"Sent a follow-up to {target}: {summary}"
        return f"Sent a follow-up to {target}"
    if action == "cancel":
        ids = _task_ids(values, "task_ids")
        target = f"task {', '.join(ids)}" if ids else "a task"
        return f"Cancelled {target}"
    return action


def _task_pool_text(values: dict) -> str:
    """Return the message text of one operate_task_pool call.

    Args:
        values (dict): The argument values.

    Returns:
        str: The message text, or an empty string when absent.
    """
    for key in ("message", "task"):
        text = values.get(key)
        if isinstance(text, str) and text.strip():
            return text
    return ""


def _ac_options(argv: list, command: str) -> dict:
    """Return the option values that follow one ac command.

    The walk skips option values the same way _ac_command does, so a task text
    that happens to contain "--folder" is never read as an option.

    Args:
        argv (list): The ac argv list.
        command (str): The command word to start after.

    Returns:
        dict: Option name to its value, for the options that carry one.
    """
    index = _ac_command_index(argv, command)
    if index < 0:
        return {}
    index += 1
    options = {}
    while index < len(argv):
        arg = argv[index]
        if arg in AC_VALUE_OPTIONS:
            if index + 1 < len(argv):
                options[arg] = argv[index + 1]
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        index += 1
    return options


def _one_line(text: str) -> str:
    """Collapse every whitespace run in a field to a single space.

    This mirrors listener/chat_format.py::one_line. The Module is stdlib-only
    and does not import the listener package, so the rule is restated here
    rather than imported: a task body can contain newlines, and a field may
    never introduce a line of its own into the message.

    Args:
        text (str): The raw field value.

    Returns:
        str: The value on one line, with runs of whitespace collapsed.
    """
    return " ".join(text.split())


def _short_folder(path: str) -> str:
    """Reduce a folder path to its last two components.

    This mirrors listener/chat_format.py::short_workspace, for the same reason:
    a full absolute path wraps on a phone, and the trailing components are what
    identify the project. The leading marker keeps it obvious that the path was
    shortened rather than being the whole path.

    Args:
        path (str): The folder path from the argv.

    Returns:
        str: The shortened path, or an empty string when none was given.
    """
    if not path:
        return ""
    parts = [part for part in path.split("/") if part]
    if len(parts) <= 2:
        return path
    return ".../" + "/".join(parts[-2:])


def _task_summary(text: str, max_chars: int = TASK_SUMMARY_CHARS) -> str:
    """Return a bounded one-line summary of a task or message text.

    The full body is never forwarded: it can be long or private. A short
    summary is enough for the operator to tell what the call carries.

    Args:
        text (str): The raw task or message text.
        max_chars (int): The bound for the summary, in characters.

    Returns:
        str: The summary, or an empty string when there is no usable text.
    """
    collapsed = _one_line(text)
    if not collapsed or collapsed == CORE_TRUNCATED_MARKER:
        return ""
    if len(collapsed) <= max_chars:
        return collapsed
    keep = max_chars - len(TASK_SUMMARY_ELLIPSIS)
    return collapsed[:keep].rstrip() + TASK_SUMMARY_ELLIPSIS


def _events_file_path() -> str:
    """Return this process's session events file path, or "" when unknown.

    The events file is named ``{session_id}.{pid}.session.events`` under the
    workspace task folder, the same convention the core's file backend uses.
    The Module is stdlib-only and does not import the core, so the path is
    restated here from the two environment values the core publishes.

    Returns:
        str: The absolute path, or "" when neither the session id nor the home
            directory can be resolved.
    """
    home = os.environ.get("TOPSAILAI_HOME", "").strip()
    if not home:
        home = os.path.join(os.path.expanduser("~"), ".topsailai")
    if home.startswith("~"):
        home = os.path.expanduser(home)
    session_id = os.environ.get("TOPSAILAI_SESSION_ID", "").strip()
    name = (f"{session_id}.{os.getpid()}.session.events" if session_id
            else f"topsailai.{os.getpid()}.session.events")
    return os.path.join(home, "workspace", "task", name)


def _argv_matches(candidate, argv: list) -> bool:
    """Return whether a recorded argv is the argv of this call.

    The Hook Point payload bounds every string to 512 characters, so a long
    text that travelled as an argv element arrives as the truncation marker.
    The recorded argv carries the full text, so a marker on the payload side
    matches any recorded value at that position.

    Args:
        candidate: The argv recorded in the events file.
        argv (list): The argv of the payload.

    Returns:
        bool: True when the two argv lists describe the same call.
    """
    if not isinstance(candidate, list) or len(candidate) != len(argv):
        return False
    for recorded, bounded in zip(candidate, argv):
        if recorded == bounded or bounded == CORE_TRUNCATED_MARKER:
            continue
        return False
    return True


def _recover_tool_args(tool_name: str, argv: list) -> dict:
    """Return the unbounded arguments of the newest matching tool call.

    The Hook Point payload bounds every string to 512 characters and replaces
    a longer one with the truncation marker, so a task or message that travels
    on standard input arrives as that marker. The session events file records
    the same call with its unbounded arguments, and the record is written
    before the after-hook fires, so the real text can be recovered from it.

    The read is bounded to the tail of the file and never fatal: a missing or
    unreadable file, a record that has not been flushed yet, or a record whose
    argv differs all yield an empty dict, and the caller falls back to the
    payload-only rendering.

    Args:
        tool_name (str): The tool name to match.
        argv (list): The argv of the call, used to pick the exact record.

    Returns:
        dict: The recovered argument mapping, or {} when none was found.
    """
    path = _events_file_path()
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - EVENTS_TAIL_BYTES))
            tail = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return {}
    for line in reversed(tail.splitlines()):
        if EVENTS_TOOL_CALL_START not in line:
            continue
        try:
            record = json.loads(line)
        except (ValueError, TypeError):
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        if payload.get("tool_name") != tool_name:
            continue
        args = payload.get("args")
        if not isinstance(args, dict):
            continue
        if not _argv_matches(args.get("argv"), argv):
            continue
        return args
    return {}

def _ac_target(positionals: list) -> tuple:
    """Return the endpoint and the resource of one ac action command.

    Args:
        positionals (list): The positional values that follow the command.

    Returns:
        tuple: (endpoint, resource), each an empty string when absent.
    """
    endpoint = positionals[0] if len(positionals) >= 1 else ""
    resource = positionals[1] if len(positionals) >= 2 else ""
    return endpoint, resource


def _ac_target_phrase(endpoint: str, resource: str) -> str:
    """Return the readable target phrase of one ac action command.

    The resource id is the only identifier the argv carries for a session, so
    it is named as a session rather than left as a bare token.

    Args:
        endpoint (str): The endpoint name.
        resource (str): The cluster resource id.

    Returns:
        str: The target phrase, or "" when neither is present.
    """
    if endpoint and resource:
        return f"{endpoint} (session {resource})"
    if endpoint:
        return endpoint
    if resource:
        return f"session {resource}"
    return ""


def _start_summary(argv: list, positionals: list, values: dict,
                   content_chars: int) -> str:
    """Return the readable summary of one ac start, naming what it launches.

    The second positional of start is a compatibility resource identifier the
    CLI ignores, so it is never printed: the word "ignored" reads like the
    command was ignored. What identifies the launch is the endpoint, the folder,
    the launch profile, and a bounded summary of the task. The launch profile is
    named only when the caller passed a readable name: the Cluster mints its
    launch profile ID as an opaque resource ID, which names nothing to the
    operator and cannot be resolved to the readable profile name from the argv
    the hook receives, so it is never printed.

    The task text is read from the option the command uses, from the positional
    the CLI accepts, and from the stdin payload when the text slot is the lone
    "-" sentinel. When the payload carries the core's truncation marker, the
    unbounded text is recovered from the session events file, so the notice
    names the real task instead of saying "task from stdin".

    Args:
        argv (list): The ac argv list.
        positionals (list): The positional values that follow start.
        values (dict): The bounded argument values of the call.
        content_chars (int): The bound for the task summary.

    Returns:
        str: A short English summary, possibly spanning a few lines.
    """
    options = _ac_options(argv, "start")
    endpoint = positionals[0] if positionals else ""
    header = f"Started a new agent on {endpoint}" if endpoint else "Started a new agent"

    detail = []
    folder = _short_folder(options.get("--folder", ""))
    if folder:
        detail.append(folder)
    profile = options.get("--profile", "")
    if profile and not profile.startswith(CLUSTER_RESOURCE_PREFIX):
        detail.append(f"profile {profile}")

    lines = [header]
    if detail:
        lines.append("   " + " · ".join(detail))

    task, _label, from_stdin, truncated = _ac_content_text(
        "start", argv, positionals, values
    )
    summary = _task_summary(task, content_chars)
    if summary:
        lines.append(f"   task: {summary}")
    elif truncated:
        lines.append("   task: (too long to show)")
    elif from_stdin:
        lines.append("   task: (sent on stdin)")
    return "\n".join(lines)


def _recovered_stdin_text(tool_name: str, argv: list) -> str:
    """Return the unbounded stdin text of one call, or "" when unavailable.

    Args:
        tool_name (str): The tool name to match.
        argv (list): The argv of the call.

    Returns:
        str: The recovered stdin text, or "" when none was found.
    """
    args = _recover_tool_args(tool_name, argv)
    text = args.get("stdin_text")
    return text if isinstance(text, str) else ""


def _stdin_text(values: dict) -> str:
    """Return the stdin payload of the call, when the payload carries one.

    The ac tool accepts a long or quote-heavy text on standard input instead of
    an argv element. The Hook Point payload carries the tool arguments, so the
    text is present there under its argument name; it is bounded by the core
    like every other value.

    Args:
        values (dict): The bounded argument values of the call.

    Returns:
        str: The stdin text, or an empty string when absent.
    """
    text = values.get("stdin_text")
    return text if isinstance(text, str) else ""


def _has_stdin_sentinel(argv: list, command: str) -> bool:
    """Return whether the argv carries the lone "-" stdin sentinel.

    The CLI reads the text from standard input when the text slot is a lone
    "-". The positional walk skips every token that starts with "-", so the
    sentinel never appears in the positional list and must be looked for in
    the raw argv.

    Args:
        argv (list): The ac argv list.
        command (str): The command word.

    Returns:
        bool: True when a lone "-" follows the command word.
    """
    index = _ac_command_index(argv, command)
    if index < 0:
        return False
    return "-" in argv[index + 1:]


def _ac_text_slot(command: str, argv: list) -> str:
    """Return the text slot of one ac control command.

    The text is read from the option the command uses, and from the positional
    the CLI accepts when the option is absent. interrupt takes an optional mode
    as its first positional, so the text slot shifts by one; reading
    positionals[2] without dropping the mode would name the resource id as the
    message.

    Args:
        command (str): The command word.
        argv (list): The ac argv list.

    Returns:
        str: The text slot, or "" when the command carries none.
    """
    options = _ac_options(argv, command)
    text = options.get("--task", "")
    slots = _ac_positionals(argv, command)
    if command == "interrupt" and slots and slots[0] in AC_INTERRUPT_MODES:
        slots = slots[1:]
    if not text and len(slots) >= 3:
        text = slots[2]
    return text


def _ac_content_text(command: str, argv: list, positionals: list,
                     values: dict) -> tuple:
    """Return the content text and its label for one ac control command.

    The text is read from the option the command uses, from the positional the
    CLI accepts, and from the stdin payload when the text slot is the lone "-"
    sentinel, in that order. When the payload carries the core's truncation
    marker, the unbounded text is recovered from the session events file: the
    marker can stand for a long argv element as well as for a long stdin
    payload, so both paths recover.

    Args:
        command (str): The command word.
        argv (list): The ac argv list.
        positionals (list): The positional values that follow the command.
        values (dict): The bounded argument values of the call.

    Returns:
        tuple: (text, label, from_stdin, truncated). The text is the raw text,
            the label is the word the notice uses for it, from_stdin reports
            whether the text travelled on standard input, and truncated reports
            whether the payload carried the core's truncation marker.
    """
    text = _ac_text_slot(command, argv)
    from_stdin = text == "-" or (not text and _has_stdin_sentinel(argv, command))
    truncated = False
    if from_stdin:
        text = _stdin_text(values)
        if text == CORE_TRUNCATED_MARKER:
            truncated = True
            text = _recovered_stdin_text(AC_TOOL, argv)
    elif text == CORE_TRUNCATED_MARKER:
        truncated = True
        text = _recovered_argv_text(command, argv)
    label = {"start": "task", "btw": "message", "send": "input",
             "interrupt": "message"}.get(command, "text")
    return text, label, from_stdin, truncated


def _recovered_argv_text(command: str, argv: list) -> str:
    """Return the unbounded argv text of one call, or "" when unavailable.

    Args:
        command (str): The command word.
        argv (list): The argv of the call.

    Returns:
        str: The recovered text slot, or "" when none was found.
    """
    args = _recover_tool_args(AC_TOOL, argv)
    recorded = args.get("argv")
    if not isinstance(recorded, list):
        return ""
    return _ac_text_slot(command, recorded)


def _manager_content_lines(command: str, argv: list, positionals: list,
                           values: dict) -> list:
    """Return the content lines of one Manager ac control call.

    The Manager is the agent the operator follows from the phone, so its
    control notices name what was sent: the task of a start, the message of a
    btw, the input of a send, and the message of an interrupt. The text is
    bounded to one line of MANAGER_CONTENT_CHARS characters. A text the core
    replaced with its truncation marker is recovered from the session events
    file, and when that fails it is named as too long to show so the operator
    still learns that a text was sent.

    Args:
        command (str): The command word.
        argv (list): The ac argv list.
        positionals (list): The positional values that follow the command.
        values (dict): The bounded argument values of the call.

    Returns:
        list: Zero or one content lines, each indented like the start block.
    """
    text, label, from_stdin, truncated = _ac_content_text(
        command, argv, positionals, values
    )
    summary = _task_summary(text, MANAGER_CONTENT_CHARS)
    if summary:
        return [f"   {label}: {summary}"]
    if truncated:
        return [f"   {label}: (too long to show)"]
    if from_stdin:
        return [f"   {label}: (sent on stdin)"]
    return []


def _ac_action_phrase(command: str, positionals: list, options: dict) -> str:
    """Return the readable sentence of one ac control command.

    The sentence names the operation and its target in plain words. The
    interrupt mode is part of the sentence, and the two commands whose second
    positional is a subcommand read their subcommand from the phrase table.

    Args:
        command (str): The command word.
        positionals (list): The positional values that follow the command.
        options (dict): The option values of the call.

    Returns:
        str: The readable sentence, or "" when the command has no phrase.
    """
    if command == "interrupt":
        mode = ""
        if positionals and positionals[0] in AC_INTERRUPT_MODES:
            mode = positionals[0]
            positionals = positionals[1:]
        endpoint, resource = _ac_target(positionals)
        target = _ac_target_phrase(endpoint, resource)
        phrase = f"Interrupted {target}" if target else "Interrupted an agent"
        return f"{phrase} ({mode})" if mode else phrase

    if command in ("model", "project"):
        subcommand = positionals[0] if positionals else ""
        phrase = AC_SUBCOMMAND_PHRASES.get((command, subcommand))
        if not phrase:
            return ""
        rest = positionals[1:]
        endpoint = rest[0] if rest else ""
        value = rest[1] if len(rest) >= 2 else ""
        if command == "model":
            return (f"{phrase} {endpoint} to model {value}" if value
                    else f"{phrase} the model of {endpoint}")
        return (f"{phrase} {endpoint}: {value}" if value
                else f"{phrase} {endpoint}")

    phrase = AC_COMMAND_PHRASES.get(command)
    if not phrase:
        return ""
    endpoint, resource = _ac_target(positionals)
    if command == "resume" and not resource:
        session = options.get("-s", "")
        if session:
            return f"{phrase} {endpoint} (session {session})"
    target = _ac_target_phrase(endpoint, resource)
    return f"{phrase} {target}" if target else phrase


def _ac_summary(command: str, argv: list, values: dict,
                content_chars: int) -> str:
    """Return the readable summary of one ac control command.

    Args:
        command (str): The command word.
        argv (list): The ac argv list.
        values (dict): The bounded argument values of the call.
        content_chars (int): The bound for the task summary; the launch-task
            bound for a member, the wider Manager bound for a Manager call
            that carries content.

    Returns:
        str: A short English summary, possibly spanning a few lines.
    """
    positionals = _ac_positionals(argv, command)
    if command == "start":
        return _start_summary(argv, positionals, values, content_chars)
    options = _ac_options(argv, command)
    phrase = _ac_action_phrase(command, positionals, options)
    if not phrase:
        return ""
    content = _manager_ac_content(command, argv, values)
    return "\n".join([phrase] + content) if content else phrase


def _manager_ac_content(command: str, argv: list, values: dict) -> list:
    """Return the content lines of one Manager ac control call.

    Only the commands that carry a text carry content, and only for the
    Manager: a member agent keeps the metadata-only notice, because the Manager
    reports the member's result and a second copy of its text would only
    duplicate it.

    Args:
        command (str): The command word.
        argv (list): The ac argv list.
        values (dict): The bounded argument values of the call.

    Returns:
        list: The content lines, or an empty list when none apply.
    """
    if command not in MANAGER_CONTENT_COMMANDS or not is_manager_agent():
        return []
    if not resolve_manager_content_enabled():
        return []
    return _manager_content_lines(command, argv, _ac_positionals(argv, command),
                                  values)


def is_manager_control_call(payload: dict) -> bool:
    """Return whether this payload is a Manager control-class notice.

    The Manager's control notices are their own class: the operator asked to
    see what the Manager dispatched even while the general tool-call notice
    switch is off, because the general switch exists to silence the noisy
    task-pool notices. The class covers both control families the operator
    named: the ac control commands and the task-pool control actions.

    Args:
        payload (dict): The Hook Point payload.

    Returns:
        bool: True when the payload is a Manager control-class notice.
    """
    tool_name = payload.get("tool_name")
    if _phase(payload) != "after":
        return False
    if not is_manager_agent():
        return False
    if tool_name == TASK_POOL_TOOL:
        return _task_pool_action(_argument_values(payload)) in TASK_POOL_AFTER_ACTIONS
    if tool_name != AC_TOOL:
        return False
    command = _ac_command(_ac_argv(_argument_values(payload)))
    return command in AC_MUTATING_COMMANDS


def resolve_identity_label() -> str:
    """Return the identity tag for this notice: manager, member:<name>, unknown.

    The Module runs in the agent process, so the session metadata file is named
    with this process id. A missing or unreadable file degrades to the agent
    name from the environment, and then to "unknown": a wrong label is worse
    than no label.

    Returns:
        str: "manager", "member:<name>", or "unknown".
    """
    session_id = (os.environ.get("TOPSAILAI_SESSION_ID") or "").strip()
    if session_id:
        meta_path = os.path.join(
            os.path.expanduser("~"),
            ".topsailai",
            "workspace",
            "task",
            f"{session_id}.{os.getpid()}.session.meta",
        )
        try:
            with open(meta_path, "r", encoding="utf-8") as handle:
                meta = json.load(handle)
        except (OSError, ValueError):
            meta = {}
        role = meta.get("agent_role")
        if role == "manager":
            return "manager"
        if role == "worker":
            name = str(meta.get("agent_name") or "").replace("AIMember.", "").strip()
            if name:
                return f"member:{name}"

    name = (os.environ.get("TOPSAILAI_AGENT_NAME") or "").strip()
    if name:
        return name.replace("AIMember.", "")
    return UNKNOWN_LABEL


def is_manager_agent() -> bool:
    """Return whether this hook runs for the Manager rather than a member.

    ``TOPSAILAI_TASK_ID`` is the discriminator: TopsailAI sets it for a member
    and leaves it absent for the Manager, and the same rule the reply and
    summary hooks use. ``TOPSAILAI_AGENT_ROLE`` is deliberately not used
    because it is empty for both roles, and the session metadata file is not
    used because a missing file must not turn a Manager into a member.

    Returns:
        bool: False when a task id is present, meaning a member agent.
    """
    return not (os.environ.get("TOPSAILAI_TASK_ID") or "").strip()


def resolve_manager_content_enabled() -> bool:
    """Return whether the Manager's ac notices carry the call content.

    The switch is on by default, so the Manager sees what it dispatched
    without any configuration, and only an explicit false spelling turns the
    content off while keeping the metadata-only notice.

    Returns:
        bool: True when the content lines may be added.
    """
    raw = (os.environ.get(MANAGER_CONTENT_ENV) or "").strip().lower()
    if not raw:
        return True
    return raw not in FALSE_SPELLINGS


def resolve_recipient() -> str:
    """Return the WeChat recipient for the notice.

    An explicit override wins; otherwise the configured operator is the first
    entry of TOPSAILAI_WEIXIN_ALLOWED_USERS. An empty value means no recipient
    is configured and the notice is skipped rather than guessed.

    Returns:
        str: The recipient id, or "" when none is configured.
    """
    override = (os.environ.get("TOPSAILAI_WEIXIN_NOTIFY_RECIPIENT") or "").strip()
    if override:
        return override
    allowed = (os.environ.get("TOPSAILAI_WEIXIN_ALLOWED_USERS") or "").strip()
    if not allowed:
        return ""
    for item in allowed.replace(";", ",").split(","):
        if item.strip():
            return item.strip()
    return ""


def resolve_socket_path() -> str:
    """Return the bridge socket path from the environment or the default.

    Returns:
        str: Absolute path of the bridge socket.
    """
    state_dir = os.environ.get("TOPSAILAI_WEIXIN_STATE_DIR") or DEFAULT_STATE_DIR
    return (
        os.environ.get("TOPSAILAI_WEIXIN_BRIDGE_SOCKET")
        or os.path.join(state_dir, "bridge.sock")
    )


def resolve_timeout_s() -> float:
    """Return the bridge timeout in seconds, capped for the hook deadline.

    Returns:
        float: Positive timeout, never above MAX_TIMEOUT_MS.
    """
    raw = os.environ.get("TOPSAILAI_WEIXIN_TIMEOUT_MS", "").strip()
    value = DEFAULT_TIMEOUT_MS
    if raw:
        try:
            parsed = int(raw)
        except ValueError:
            parsed = 0
        if parsed > 0:
            value = parsed
    return min(value, MAX_TIMEOUT_MS) / 1000.0


def resolve_tool_notify_enabled() -> bool:
    """Return whether tool-call notices are sent at all.

    The switch covers every notice this Module builds, so one key silences the
    whole class. It is on by default, which is the behaviour before the switch
    existed, and only an explicit false spelling turns it off: a typo must not
    silently silence the notices.

    Returns:
        bool: True when the notices may be sent.
    """
    raw = (os.environ.get(TOOL_NOTIFY_ENABLED_ENV) or "").strip().lower()
    if not raw:
        return DEFAULT_TOOL_NOTIFY_ENABLED
    return raw not in FALSE_SPELLINGS


def clamp_text(text: str) -> str:
    """Keep the text within the bridge limit without losing the marker.

    Args:
        text (str): The notice text.

    Returns:
        str: The original text, or a truncated copy with a marker.
    """
    if len(text) <= MAX_TEXT_CHARS:
        return text
    keep = MAX_TEXT_CHARS - len(TRUNCATION_MARKER)
    return text[:keep] + TRUNCATION_MARKER


def call_bridge(payload: dict, socket_path: str, timeout_s: float) -> dict:
    """Send one JSON request to the bridge and return its JSON reply.

    Args:
        payload (dict): The request body, including an "action" key.
        socket_path (str): Absolute path of the bridge socket.
        timeout_s (float): Socket timeout in seconds.

    Returns:
        dict: The decoded reply.

    Raises:
        OSError: When the socket is missing or unreachable.
        ValueError: When the reply is empty or not valid JSON.
    """
    request = json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n"

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout_s)
        sock.connect(socket_path)
        sock.sendall(request)

        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            if b"\n" in chunk:
                break

    raw = b"".join(chunks).split(b"\n", 1)[0]
    if not raw:
        raise ValueError("bridge returned an empty reply")
    return json.loads(raw.decode("utf-8"))


def build_notice(payload: dict) -> str:
    """Return the English notice text for one payload, or "" to stay silent.

    Args:
        payload (dict): The Hook Point payload.

    Returns:
        str: The notice text, or "" when this call must not notify.
    """
    tool_name = payload.get("tool_name")
    if not isinstance(tool_name, str):
        return ""
    phase = _phase(payload)
    if phase == "error":
        return ""
    values = _argument_values(payload)
    label = resolve_identity_label()

    if tool_name == TASK_POOL_TOOL:
        action = _task_pool_action(values)
        if phase == "before":
            if action not in TASK_POOL_BEFORE_ACTIONS:
                return ""
            emoji = WAIT_EMOJI
        else:
            if action not in TASK_POOL_AFTER_ACTIONS:
                return ""
            emoji = NOTICE_EMOJI
        summary = _task_pool_summary(action, values)
        return f"{emoji} [{label}] {NOTICE_TAG} {summary}"

    if tool_name == AC_TOOL:
        if phase == "before":
            return ""
        argv = _ac_argv(values)
        command = _ac_command(argv)
        if command not in AC_MUTATING_COMMANDS:
            return ""
        content = _manager_ac_content(command, argv, values)
        # A Manager start already names its task in the launch block, so the
        # content line would repeat it; the wider bound applies to the block
        # itself instead of adding a second line.
        if command == "start" and content:
            summary = _ac_summary(command, argv, values, MANAGER_CONTENT_CHARS)
        elif command == "start":
            summary = _ac_summary(command, argv, values, TASK_SUMMARY_CHARS)
        else:
            summary = _ac_summary(command, argv, values, TASK_SUMMARY_CHARS)
        if not summary:
            return ""
        return f"{NOTICE_EMOJI} [{label}] {NOTICE_TAG} {summary}"

    return ""


def main(**payload) -> dict:
    """Send one WeChat notice for a mutating tool call.

    Args:
        **payload: The Hook Point payload.

    Returns:
        dict: A small status record. Never raises: an observation must not
            break the tool call.
    """
    try:
        # The Manager's control-class notices are their own class: the
        # operator asked to see what the Manager dispatched even while the
        # general tool-call switch is off, because that switch exists to
        # silence the noisy task-pool notices. The class covers both control
        # families the operator named: the ac control commands and the
        # task-pool control actions.
        if not is_manager_control_call(payload) and not resolve_tool_notify_enabled():
            sys.stderr.write(
                "[weixin-tool-notify] disabled by "
                f"{TOOL_NOTIFY_ENABLED_ENV}\n"
            )
            return {"sent": False, "reason": "disabled"}

        text = build_notice(payload)
        if not text:
            return {"sent": False, "reason": "not a mutating call"}

        recipient = resolve_recipient()
        if not recipient:
            sys.stderr.write(
                "[weixin-tool-notify] no recipient configured; "
                "set TOPSAILAI_WEIXIN_ALLOWED_USERS or "
                "TOPSAILAI_WEIXIN_NOTIFY_RECIPIENT\n"
            )
            return {"sent": False, "reason": "no recipient"}

        socket_path = resolve_socket_path()
        timeout_s = resolve_timeout_s()
        try:
            reply = call_bridge(
                {
                    "action": "send",
                    "to": recipient,
                    "text": clamp_text(text),
                    "subkind": SUBKIND_NOTICE,
                },
                socket_path,
                timeout_s,
            )
        except FileNotFoundError:
            sys.stderr.write(
                f"[weixin-tool-notify] bridge socket {socket_path} does not exist; "
                "the weixin listener is not running\n"
            )
            return {"sent": False, "reason": "bridge socket missing"}
        except Exception as error:
            sys.stderr.write(
                f"[weixin-tool-notify] bridge call failed: "
                f"{type(error).__name__}: {error}\n"
            )
            return {"sent": False, "reason": "bridge call failed"}

        if not reply.get("ok"):
            sys.stderr.write(
                f"[weixin-tool-notify] not sent: {reply.get('error')}\n"
            )
            return {"sent": False, "reason": "bridge refused"}

        sys.stderr.write(f"[weixin-tool-notify] sent to {recipient}\n")
        return {"sent": True, "to": recipient}
    except Exception as error:
        sys.stderr.write(
            f"[weixin-tool-notify] unexpected failure: "
            f"{type(error).__name__}: {error}\n"
        )
        return {"sent": False, "reason": "unexpected failure"}


if __name__ == "__main__":
    sys.exit(0)
