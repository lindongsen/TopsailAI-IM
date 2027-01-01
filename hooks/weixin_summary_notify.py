#!/usr/bin/env python3
"""
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-23
Purpose: Tell the WeChat conversation the start and the outcome of a context summary.

TopsailAI fires the summary Hook Points around context summarization, as the two
layers `user2agent` and `agent2llm`. Each layer has four active points:
before_summary_generate, after_summary_apply, error_summary_generate and
error_summary_apply. The two after_summary_generate points are declared but not
enabled, so the "finished" notification comes from after_summary_apply, which
fires once the summary has been applied successfully.

These points do not pass the payload as keyword arguments. They dispatch a
`hook_context` object that holds the event name, the schema version, the
operation id and the metadata payload, so this Module is declared as
`main(*, hook_context)` and unwraps the payload itself.

The payload carries metadata only: schema_version, operation_id, point_name and
outcome, plus error_category and failed_stage on the error points and
partial_apply_possible on the apply error point. No summary body text exists in
the payload and none is forwarded; the message names the layer, the phase and
the classification so the operator can tell what happened without reading the
summary.

Two rules keep this safe:

1. The notice must never fail the summary. Every error is written to stderr and
   the Module returns normally, because an observation must not break the turn.
2. The bridge call is bounded to three seconds. The Hook Point has a five
   second aggregate deadline and an in-process Module cannot be preempted, so a
   slow bridge must not consume the whole budget.

This Module is stdlib-only and does not import the listener package: the bridge
socket is the only contract between them.

A member agent's summary notice is never sent to WeChat: the operator follows
the Manager, and a member's progress belongs in the Manager's report. The
member is identified by TOPSAILAI_TASK_ID, the same discriminator the
final-answer hook uses.

Environment:
    TOPSAILAI_SESSION_ID: The agent's session id, used to read its identity.
    TOPSAILAI_AGENT_NAME: Fallback identity when the session metadata is absent.
    TOPSAILAI_TASK_ID: Present for a member agent; suppresses the notice.
    TOPSAILAI_WEIXIN_ALLOWED_USERS: The operator is its first entry.
    TOPSAILAI_WEIXIN_NOTIFY_RECIPIENT: Optional explicit recipient override.
    TOPSAILAI_WEIXIN_STATE_DIR: Optional state directory override.
    TOPSAILAI_WEIXIN_BRIDGE_SOCKET: Optional socket path override.
    TOPSAILAI_WEIXIN_TIMEOUT_MS: Optional bridge timeout override.
"""

import json
import os
import socket
import sys
from collections.abc import Mapping

DEFAULT_STATE_DIR = os.path.join(os.path.expanduser("~"), ".topsailai-weixin")
DEFAULT_TIMEOUT_MS = 15000
MAX_TIMEOUT_MS = 3000
MAX_TEXT_CHARS = 8000
TRUNCATION_MARKER = "\n[summary notice truncated for WeChat]"
# The sub-kind this hook declares on every message it sends: a summary notice
# is delivered once and dropped on a provable refusal instead of being
# replayed. The bridge owns the vocabulary; this script is stdlib-only and
# cannot import it, so the value is repeated here as the wire contract.
SUBKIND_NOTICE = "notice"

SUMMARY_TAG = "[Summary]"
START_EMOJI = "🔄"
DONE_EMOJI = "✅"
FAILED_EMOJI = "❌"
UNKNOWN_LABEL = "unknown"

SUMMARY_LAYERS = frozenset({"user2agent", "agent2llm"})
SUMMARY_ACTIONS = frozenset({"generate", "apply"})
PHASE_OUTCOMES = {"before": "before", "after": "success", "error": "error"}

# Plain-English names for the two context layers. The point names carry the
# internal identifiers (user2agent, agent2llm, generate, apply); the operator
# asked for a notice a person can read, so the notice names the layer and the
# work in words instead of printing those identifiers. The wording follows the
# framework's own vocabulary: the layer compresses its conversation history and
# the action is either asking the model for that summary or writing it back.
LAYER_PHRASES = {
    "user2agent": "the conversation history you see",
    "agent2llm": "the agent's working context",
}
ACTION_PHRASES = {
    "generate": "asking the model to summarize it",
    "apply": "writing the summary back",
}
# Plain-English names for the bounded failure classifications the framework
# reports. The raw values stay in the log; the notice uses words.
CATEGORY_PHRASES = {
    "timeout": "it timed out",
    "transport": "the connection failed",
    "provider": "the model provider rejected it",
    "invalid_response": "the model returned something unusable",
    "persistence": "saving it failed",
    "state_update": "updating the state failed",
    "unknown": "something went wrong",
}
STAGE_PHRASES = {
    "generation_request": "asking the model",
    "generation_validate": "checking the answer",
    "generation_unknown": "an unknown step",
    "session_write": "saving the session",
    "history_delete": "trimming the old history",
    "session_reload": "reloading the session",
    "memory_update": "updating the memory",
    "runtime_rebuild": "rebuilding the runtime",
    "tool_pairing": "pairing the tool calls",
    "token_stat_update": "updating the token counts",
    "application_unknown": "an unknown step",
}


def _thaw(value):
    """Convert a framework snapshot or container into plain JSON-like values.

    The Hook Point hands a snapshot that may be a Mapping rather than an exact
    dict, so membership and item access must not assume a concrete type.

    Args:
        value: Any payload value, possibly a frozen Mapping or Sequence.

    Returns:
        The same value built from plain dicts and lists.
    """
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(item) for item in value]
    return value


def _parse_point(point_name: str):
    """Parse one summary point name into its phase, action and layer.

    Args:
        point_name (str): The Hook Point name.

    Returns:
        tuple | None: (phase, action, layer), or None when the name is not a
            summary point or the phase and outcome disagree.
    """
    parts = point_name.split("__")
    if len(parts) != 4 or parts[0] != "hook" or parts[1] != "context":
        return None
    phase, token = parts[2], parts[3]
    if phase not in PHASE_OUTCOMES or not token.startswith("summary_"):
        return None
    action, _, layer = token[len("summary_"):].partition("_")
    if action not in SUMMARY_ACTIONS or layer not in SUMMARY_LAYERS:
        return None
    return phase, action, layer


def _payload(context: object) -> dict:
    """Return the validated metadata payload from one hook context.

    Args:
        context: The hook_context value the Hook Point passes.

    Returns:
        dict: The metadata payload, or an empty dict when it is unusable.
    """
    thawed = _thaw(context)
    if not isinstance(thawed, dict):
        return {}
    payload = thawed.get("payload")
    if isinstance(payload, dict):
        payload = dict(payload)
        event_name = thawed.get("event_name")
        if isinstance(event_name, str) and event_name:
            payload.setdefault("point_name", event_name)
        return payload
    return {}


def resolve_identity_label() -> str:
    """Return the identity tag for this notice: manager, member:<name>, unknown.

    The Module runs in the agent process, so the session metadata file is named
    with this process id. A missing or unreadable file degrades to the agent
    name from the environment, and then to "unknown": a wrong label is worse
    than no label.

    Returns:
        str: "manager", "member:<name>", or "unknown".
    """
    meta = _session_meta()
    if meta:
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


def _session_meta() -> dict:
    """Return this process's session metadata, or an empty dict when absent.

    The Module runs in the agent process, so the metadata file is named with
    this process id. A missing or unreadable file yields an empty dict rather
    than an error, because an observation must never break the summary.

    Returns:
        dict: The decoded session metadata, or {} when unavailable.
    """
    session_id = (os.environ.get("TOPSAILAI_SESSION_ID") or "").strip()
    if not session_id:
        return {}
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
        return {}
    return meta if isinstance(meta, dict) else {}


def is_member_agent() -> bool:
    """Return whether this notice comes from a member agent, not the Manager.

    ``TOPSAILAI_TASK_ID`` is the discriminator, the same one the final-answer
    hook uses: TopsailAI sets it for a member and leaves it absent for the
    Manager, and the session metadata records the same value. The environment is
    read first because it is authoritative for this process; the metadata is the
    fallback for a process whose environment was rebuilt.

    Returns:
        bool: True when a task id is present, meaning a member agent.
    """
    if (os.environ.get("TOPSAILAI_TASK_ID") or "").strip():
        return True
    return bool(str(_session_meta().get("task_id") or "").strip())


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


def _phrase(phase: str, action: str, layer: str) -> tuple:
    """Return the leading emoji and the plain-English wording for one phase.

    The operator asked for a notice a person can read, not a field dump, so
    the wording names the context layer and the work in a sentence and the
    outcome is carried by the verb rather than by an ``outcome=`` field.

    Args:
        phase (str): "before", "after", or "error".
        action (str): "generate" or "apply".
        layer (str): "user2agent" or "agent2llm".

    Returns:
        tuple: (emoji, phrase).
    """
    layer_phrase = LAYER_PHRASES.get(layer, layer)
    action_phrase = ACTION_PHRASES.get(action, action)
    if phase == "after":
        return DONE_EMOJI, f"Finished {action_phrase} for {layer_phrase}"
    if phase == "error":
        return FAILED_EMOJI, f"Failed {action_phrase} for {layer_phrase}"
    return START_EMOJI, f"Started {action_phrase} for {layer_phrase}"


def _error_detail(payload: dict) -> str:
    """Return the plain-English failure detail, or "" when there is none.

    The framework reports a bounded category and stage; both are translated
    into words so the notice reads as a sentence instead of a field dump.

    Args:
        payload (dict): The summary hook payload.

    Returns:
        str: The detail sentence, or "" when the payload carries no detail.
    """
    category = payload.get("error_category")
    stage = payload.get("failed_stage")
    category_phrase = CATEGORY_PHRASES.get(category) if isinstance(category, str) else None
    if category_phrase is None:
        return ""
    stage_phrase = STAGE_PHRASES.get(stage) if isinstance(stage, str) else None
    if stage_phrase:
        return f" ({category_phrase} while {stage_phrase})"
    return f" ({category_phrase})"


def build_notice(payload: dict) -> str:
    """Return the English notice text for one payload, or "" to stay silent.

    Args:
        payload (dict): The summary hook payload.

    Returns:
        str: The notice text, or "" when this payload is not a summary point.
    """
    point_name = payload.get("point_name")
    if not isinstance(point_name, str):
        return ""
    parsed = _parse_point(point_name)
    if parsed is None:
        return ""
    phase, action, layer = parsed
    outcome = payload.get("outcome")
    if outcome != PHASE_OUTCOMES[phase]:
        return ""

    emoji, phrase = _phrase(phase, action, layer)
    label = resolve_identity_label()
    detail = _error_detail(payload) if phase == "error" else ""
    if phase == "error" and payload.get("partial_apply_possible"):
        detail += " (some of it may already have been applied)"
    return f"{emoji} [{label}] {SUMMARY_TAG} {phrase}{detail}"


def main(*, hook_context) -> dict:
    """Send one WeChat notice for a summary checkpoint.

    Args:
        hook_context: The hook context value the Hook Point passes, holding the
            event name and the metadata payload.

    Returns:
        dict: A small status record. Never raises: an observation must not
            break the summary.
    """
    try:
        payload = _payload(hook_context)
        if not payload:
            return {"sent": False, "reason": "no summary payload"}
        text = build_notice(payload)
        if not text:
            return {"sent": False, "reason": "not a summary point"}

        if is_member_agent():
            sys.stderr.write(
                "[weixin-summary-notify] skipped: member agent summary is not sent\n"
            )
            return {"sent": False, "reason": "member agent"}

        recipient = resolve_recipient()
        if not recipient:
            sys.stderr.write(
                "[weixin-summary-notify] no recipient configured; "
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
                f"[weixin-summary-notify] bridge socket {socket_path} does not exist; "
                "the weixin listener is not running\n"
            )
            return {"sent": False, "reason": "bridge socket missing"}
        except Exception as error:
            sys.stderr.write(
                f"[weixin-summary-notify] bridge call failed: "
                f"{type(error).__name__}: {error}\n"
            )
            return {"sent": False, "reason": "bridge call failed"}

        if not reply.get("ok"):
            sys.stderr.write(
                f"[weixin-summary-notify] not sent: {reply.get('error')}\n"
            )
            return {"sent": False, "reason": "bridge refused"}

        sys.stderr.write(f"[weixin-summary-notify] sent to {recipient}\n")
        return {"sent": True, "to": recipient}
    except Exception as error:
        sys.stderr.write(
            f"[weixin-summary-notify] unexpected failure: "
            f"{type(error).__name__}: {error}\n"
        )
        return {"sent": False, "reason": "unexpected failure"}


if __name__ == "__main__":
    sys.exit(0)
