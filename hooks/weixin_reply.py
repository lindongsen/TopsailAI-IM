#!/usr/bin/env python3
'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-11-24
Purpose: Send a TopsailAI final answer back to the WeChat conversation that asked.

TopsailAI runs this script after every final answer through
TOPSAILAI_HOOK_SCRIPTS_POST_FINAL_ANSWER and passes the answer in
TOPSAILAI_FINAL_ANSWER.

The hook must not guess a recipient. Most turns are started from a terminal, not
from WeChat, so sending every answer to whoever last messaged the bot would spam
that person. The listener records the conversation that is actually waiting for a
reply, and the bridge reads that marker without consuming it, so the manager and
every member can each deliver their own answer instead of competing for one
recipient. When nothing is pending the bridge addresses the configured operator.

A member agent's final answer is never sent to the user's WeChat. The operator
asked for that on 2026-12-27: one conversation carries the Manager and every
member, and a member's answer is an intermediate result the Manager already
reports, so forwarding it only floods the chat. The member is recognised by
TOPSAILAI_TASK_ID, which TopsailAI sets for a member and leaves absent for the
Manager; the hook returns before it calls the bridge, so nothing is sent and the
pending marker stays untouched for the Manager's own answer.

This script is stdlib-only and does not import the listener package: it runs in a
separate process with a restricted environment, and the bridge socket is the only
contract between them.

Environment:
    TOPSAILAI_FINAL_ANSWER: The answer text, or a JSON message object.
    TOPSAILAI_TASK_ID: Set for a member, absent for the manager; identifies the
        sender so two agents do not overwrite each other's delivery, and marks
        the answer as a member's, which is never sent to WeChat.
    TOPSAILAI_WEIXIN_STATE_DIR: Optional state directory override.
    TOPSAILAI_WEIXIN_BRIDGE_SOCKET: Optional socket path override.
    TOPSAILAI_WEIXIN_TIMEOUT_MS: Optional bridge timeout override.

The hook environment only forwards HOME, PYTHONPATH, PATH, HOSTNAME, SHELL and
the keys named in env_keys, so an override must be listed in env_keys to arrive.
TOPSAILAI_TASK_ID is forwarded by default, so the sender identity needs no
configuration change.
'''

from __future__ import annotations

import json
import os
import socket
import sys

DEFAULT_STATE_DIR = os.path.join(os.path.expanduser("~"), ".topsailai-weixin")
DEFAULT_TIMEOUT_MS = 15000
MAX_TEXT_CHARS = 8000
TRUNCATION_MARKER = "\n[answer truncated for WeChat]"
# The sub-kind this hook declares on every message it sends: a final answer is
# a one-shot report, so a provable refusal drops it instead of replaying it.
# The bridge owns the vocabulary; this script is stdlib-only and cannot import
# it, so the value is repeated here as the wire contract.
SUBKIND_NOTICE = "notice"

# The shared stdlib store module lives beside this hook in the project tree. The
# hook process has a restricted environment, so the path is derived from this
# file rather than from PYTHONPATH.
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.path.join(PROJECT_DIR, "plugin_weixin")


def resolve_state_dir() -> str:
    """Return the listener state directory from the environment or the default.

    Returns:
        str: Absolute path of the listener state directory.
    """
    return os.environ.get("TOPSAILAI_WEIXIN_STATE_DIR") or DEFAULT_STATE_DIR


def resolve_socket_path() -> str:
    """Return the bridge socket path from the environment or the default.

    Returns:
        str: Absolute path of the bridge socket.
    """
    state_dir = resolve_state_dir()
    return (
        os.environ.get("TOPSAILAI_WEIXIN_BRIDGE_SOCKET")
        or os.path.join(state_dir, "bridge.sock")
    )


def _load_direct_store():
    """Import the shared stdlib message-store module.

    The hook is stdlib-only and must not import the listener package, so the
    one module that knows the store's table shape is loaded from the project's
    plugin folder by path.

    Returns:
        module: The imported `weixin_direct_store` module, or None when the
            module cannot be imported.
    """
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)
    try:
        import weixin_direct_store
    except ImportError:
        return None
    return weixin_direct_store


def record_im_web_only(text: str) -> int | None:
    """Persist one answer for im_web when the listener is not running.

    The listener owns the bridge socket and the message store. When the socket
    does not exist the listener is down, so the answer is written directly to
    the same store as an `agent_hook -> im_web` record, which is what the bridge
    writes when WeChat is unavailable. The concrete source names this hook path
    so the record stays distinguishable from the mid-turn reply tool, and the
    family is derived from it. A caller that gets a row id back may report
    acceptance; None means nothing was written.

    Args:
        text (str): The answer text.

    Returns:
        int | None: The new row id, or None when the record was not written.
    """
    store = _load_direct_store()
    if store is None:
        return None
    store_url = store.resolve_store_url(resolve_state_dir())
    return store.record_im_web_message(
        store_url, text, source=store.SOURCE_AGENT_HOOK
    )


def resolve_timeout_s() -> float:
    """Return the bridge timeout in seconds.

    Returns:
        float: Positive timeout, falling back to the default when invalid.
    """
    raw = os.environ.get("TOPSAILAI_WEIXIN_TIMEOUT_MS", "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_MS / 1000.0
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_TIMEOUT_MS / 1000.0
    if value <= 0:
        return DEFAULT_TIMEOUT_MS / 1000.0
    return value / 1000.0


def extract_text(raw_answer: str) -> str:
    """Extract plain text from the value TopsailAI passes to the hook.

    TopsailAI serialises the last message with safe_json_dump, which returns a
    plain string unchanged but renders a message object as JSON. Both shapes
    occur, so both are handled.

    Args:
        raw_answer (str): The raw TOPSAILAI_FINAL_ANSWER value.

    Returns:
        str: The answer text, or an empty string when nothing is sendable.
    """
    if not raw_answer:
        return ""

    text = raw_answer.strip()
    if not text:
        return ""

    if text[0] in "{[":
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return text
        return _text_from_message(parsed)

    return text


def _text_from_message(parsed: object) -> str:
    """Extract text from a decoded message object.

    Args:
        parsed (object): The decoded JSON value.

    Returns:
        str: The message content, or an empty string when absent.
    """
    if isinstance(parsed, str):
        return parsed.strip()
    if not isinstance(parsed, dict):
        return ""

    content = parsed.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts).strip()
    return ""


def clamp_text(text: str) -> str:
    """Keep the text within the bridge limit without losing the marker.

    Args:
        text (str): The answer text.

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


def resolve_session_id() -> str:
    """Return the session id that produced this answer, or an empty string.

    Multi-user mode keeps one pending-reply slot per session, so the bridge
    needs to know which session this answer belongs to. TopsailAI sets
    TOPSAILAI_SESSION_ID for every agent process and forwards it to every hook
    by default, so the value arrives with no configuration change. An empty
    value keeps the shared single-user slot, which is what single-user mode
    uses.

    Returns:
        str: The session id, or an empty string when absent.
    """
    return (
        os.environ.get("TOPSAILAI_SESSION_ID", "").strip()
        or os.environ.get("SESSION_ID", "").strip()
    )


def resolve_agent_id() -> str:
    """Return a stable identity for the agent that produced this answer.

    The bridge needs to tell one agent from another so the manager and every
    member can each deliver their own answer, and so one agent cannot deliver
    the identical answer twice. Two signals are available, and neither is
    invented:

    - ``TOPSAILAI_TASK_ID`` is set for a member and absent for the manager.
      ``hook_tool.build_cmd_parameters`` already forwards it to every hook
      child, so it arrives with no configuration change.
    - ``TOPSAILAI_AGENT_NAME`` names the agent, but it is not in the hook's
      forwarded keys. It is read from the nearest ancestor process that has it,
      which is the agent process that spawned this hook.

    ``TOPSAILAI_AGENT_ROLE`` is deliberately not used: it is empty for both the
    manager and a member, so it cannot distinguish them.

    Returns:
        str: The agent identity, never empty.
    """
    task_id = os.environ.get("TOPSAILAI_TASK_ID", "").strip()
    name = os.environ.get("TOPSAILAI_AGENT_NAME", "").strip() or _ancestor_agent_name()
    if task_id:
        return f"{name or 'member'}:{task_id}"
    return name or "manager"


def is_member_agent() -> bool:
    """Return whether this hook runs for a member agent rather than the Manager.

    ``TOPSAILAI_TASK_ID`` is the discriminator: TopsailAI sets it for a member
    and leaves it absent for the Manager, and ``hook_tool.build_cmd_parameters``
    forwards it to every hook child by default. ``TOPSAILAI_AGENT_ROLE`` is
    deliberately not used because it is empty for both roles.

    Returns:
        bool: True when a task id is present, meaning a member agent.
    """
    return bool(os.environ.get("TOPSAILAI_TASK_ID", "").strip())


def _ancestor_agent_name() -> str:
    """Read the agent name from the nearest ancestor process that carries it.

    The hook runs in a child process whose environment is rebuilt from a small
    allowlist, so the agent's own name is not inherited. The spawning agent
    process still has it, and walking the parent chain is the only way to read
    it without changing the upstream launcher.

    Returns:
        str: The ancestor's agent name, or an empty string when none is found.
    """
    pid = os.getpid()
    for _ in range(8):
        try:
            with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as handle:
                ppid = int(handle.read().split(") ", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            return ""
        if ppid <= 1:
            return ""
        name = _read_env_value(ppid, "TOPSAILAI_AGENT_NAME")
        if name:
            return name
        pid = ppid
    return ""


def _read_env_value(pid: int, key: str) -> str:
    """Read one variable from a process environment.

    Args:
        pid (int): The process to read.
        key (str): The variable name.

    Returns:
        str: The value, or an empty string when absent or unreadable.
    """
    try:
        with open(f"/proc/{pid}/environ", "rb") as handle:
            raw = handle.read()
    except OSError:
        return ""
    prefix = key.encode("utf-8") + b"="
    for item in raw.split(b"\0"):
        if item.startswith(prefix):
            return item[len(prefix):].decode("utf-8", "replace").strip()
    return ""


def main() -> int:
    """Send the final answer to the pending WeChat conversation.

    A member agent's answer is never sent: the operator asked for that, and the
    member is recognised by TOPSAILAI_TASK_ID. The hook returns before it calls
    the bridge, so the pending marker stays untouched for the Manager's answer.

    Returns:
        int: Always 0. A hook failure must never fail the agent turn, so every
            problem is reported on stderr and swallowed.
    """
    if is_member_agent():
        sys.stderr.write("[weixin-reply] skipped: member agent answer is not sent\n")
        return 0

    text = extract_text(os.environ.get("TOPSAILAI_FINAL_ANSWER", ""))
    if not text:
        return 0

    socket_path = resolve_socket_path()
    timeout_s = resolve_timeout_s()
    payload = {
        "action": "reply_agent",
        "text": clamp_text(text),
        "agent_id": resolve_agent_id(),
        "subkind": SUBKIND_NOTICE,
    }
    session_id = resolve_session_id()
    if session_id:
        payload["session_id"] = session_id

    try:
        reply = call_bridge(
            payload,
            socket_path,
            timeout_s,
        )
    except FileNotFoundError:
        sys.stderr.write(
            f"[weixin-reply] bridge socket {socket_path} does not exist; "
            "the weixin listener is not running\n"
        )
        row_id = record_im_web_only(clamp_text(text))
        if row_id is None:
            sys.stderr.write(
                "[weixin-reply] im_web-only record was not written; "
                "the answer is not stored\n"
            )
        else:
            sys.stderr.write(
                f"[weixin-reply] stored for im_web only: message_id={row_id}\n"
            )
        return 0
    except Exception as error:
        sys.stderr.write(
            f"[weixin-reply] bridge call failed: {type(error).__name__}: {error}\n"
        )
        return 0

    if not reply.get("ok"):
        sys.stderr.write(f"[weixin-reply] not sent: {reply.get('error')}\n")
        return 0

    if reply.get("sent"):
        destination = reply.get("destination") or reply.get("to")
        sys.stderr.write(f"[weixin-reply] sent to {destination}\n")
    else:
        sys.stderr.write(f"[weixin-reply] skipped: {reply.get('reason')}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
