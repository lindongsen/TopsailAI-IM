'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-11-25
Purpose: Shared client for the local weixin bridge socket.

Three tool modules talk to the same bridge: weixin_tool.py exposes the
operator-facing send/recent/status actions, weixin_chat.py exposes the mid-turn
reply the agent uses while a task is still running, and weixin_media_tool.py
exposes the recipient-less media send. All of them need the same socket
resolution, the same timeout handling and the same failure wording, so that
logic lives here once instead of being copied into each module.

This module deliberately exports no TOOLS variable. The plugin loader scans
direct child modules for TOOLS and skips the ones without it, so this file is
imported as a dependency and never registered as a tool itself.

Nothing here performs I/O at import time. The loader imports every module in the
plugin folder before it checks whether the module is enabled, so an import-time
connection would open even when the operator never opted in.
'''

from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass

try:
    from . import weixin_direct_store
except ImportError:  # Loaded as a top-level module, as the unit tests do.
    import weixin_direct_store

DEFAULT_STATE_DIR = os.path.join(os.path.expanduser("~"), ".topsailai-weixin")
DEFAULT_TIMEOUT_MS = 15000


@dataclass
class BridgeConfig:
    """Resolved location and timeout of the local weixin bridge."""

    socket_path: str
    timeout_s: float
    # The message store URL, used only when the listener is not running and the
    # socket does not exist. Empty keeps the default derived from the state
    # directory, so an existing construction keeps working unchanged.
    store_url: str = ""
    # The session that serves this agent, read from TOPSAILAI_SESSION_ID. Multi-
    # user mode keeps one pending-reply slot per session, so a recipient-less
    # request names the session it belongs to. Empty keeps the shared slot.
    session_id: str = ""


def load_config() -> BridgeConfig:
    """Read the bridge configuration from the environment.

    This is the configuration boundary of the tools: environment variables are
    read here once per call and converted into an explicit object, so the rest
    of each module never touches process-wide state.

    Returns:
        BridgeConfig: The resolved socket path, timeout and store URL.
    """
    state_dir = os.environ.get("TOPSAILAI_WEIXIN_STATE_DIR") or DEFAULT_STATE_DIR
    socket_path = (
        os.environ.get("TOPSAILAI_WEIXIN_BRIDGE_SOCKET")
        or os.path.join(state_dir, "bridge.sock")
    )

    raw_timeout = os.environ.get("TOPSAILAI_WEIXIN_TIMEOUT_MS") or ""
    try:
        timeout_ms = int(raw_timeout) if raw_timeout else DEFAULT_TIMEOUT_MS
    except ValueError:
        timeout_ms = DEFAULT_TIMEOUT_MS
    if timeout_ms <= 0:
        timeout_ms = DEFAULT_TIMEOUT_MS

    session_id = (
        os.environ.get("TOPSAILAI_SESSION_ID")
        or os.environ.get("SESSION_ID")
        or ""
    ).strip()

    return BridgeConfig(
        socket_path=socket_path,
        timeout_s=timeout_ms / 1000.0,
        store_url=weixin_direct_store.resolve_store_url(state_dir),
        session_id=session_id,
    )


def call_bridge(payload: dict, config: BridgeConfig) -> dict:
    """Send one JSON request to the local bridge and return its JSON reply.

    A `reply_now` request whose socket does not exist means the listener is not
    running. The answer is then written directly to the configured message store
    as an im_web-only record, so the message is not lost and im_web can read it
    once either process is back. Every other action still fails with the socket
    error, because only an agent answer has an im_web-only destination.

    Args:
        payload (dict): The request body, including an "action" key.
        config (BridgeConfig): The resolved bridge location and timeout.

    Returns:
        dict: The decoded reply from the bridge, or the im_web-only acceptance
            reply when the listener is down.

    Raises:
        OSError: When the bridge socket is missing or unreachable.
        ValueError: When the reply is empty or not valid JSON.
    """
    request = json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n"

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(config.timeout_s)
            sock.connect(config.socket_path)
            sock.sendall(request)

            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
    except FileNotFoundError:
        fallback = _reply_now_without_listener(payload, config)
        if fallback is not None:
            return fallback
        raise

    raw = b"".join(chunks).split(b"\n", 1)[0]
    if not raw:
        raise ValueError("bridge returned an empty reply")
    return json.loads(raw.decode("utf-8"))


def _reply_now_without_listener(payload: dict, config: BridgeConfig) -> dict | None:
    """Persist one mid-turn reply for im_web when the listener is not running.

    Args:
        payload (dict): The request body that failed to reach the bridge.
        config (BridgeConfig): The resolved bridge location and store URL.

    Returns:
        dict | None: The im_web-only acceptance reply, or None when this request
            is not eligible or the record could not be written.
    """
    if payload.get("action") != "reply_now":
        return None
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    store_url = config.store_url or weixin_direct_store.resolve_store_url(
        DEFAULT_STATE_DIR
    )
    row_id = weixin_direct_store.record_im_web_message(
        store_url, text, source=weixin_direct_store.SOURCE_AGENT_TOOL
    )
    if row_id is None:
        return None
    return {
        "ok": True,
        "accepted": True,
        "sent": True,
        "message_id": row_id,
        "destination": weixin_direct_store.SOURCE_IM_WEB,
    }


def send_media(
    to: str,
    media_path: str,
    kind: str,
    config: BridgeConfig,
    fallback_as_file: bool = True,
) -> dict:
    """Request one outbound media send through the local bridge.

    Args:
        to (str): WeChat user id.
        media_path (str): Absolute local source path.
        kind (str): One of image, video, voice, or file.
        config (BridgeConfig): Resolved bridge location and timeout.
        fallback_as_file (bool): For voice, select MP3 file representation.

    Returns:
        dict: The decoded bridge reply.
    """
    return call_bridge(
        {
            "action": "send_media",
            "to": to,
            "media_path": media_path,
            "kind": kind,
            "fallback_as_file": fallback_as_file,
        },
        config,
    )


def send_media_now(
    media_path: str,
    kind: str,
    config: BridgeConfig,
    fallback_as_file: bool = True,
) -> dict:
    """Request one recipient-less media send through the local bridge.

    The bridge resolves the recipient itself: the conversation currently
    recorded as waiting, or the single configured operator when the turn was
    started from a channel that never reached WeChat. The request therefore
    carries no recipient, so the caller cannot address anyone else.

    Args:
        media_path (str): Absolute local source path.
        kind (str): One of image, video, voice, or file.
        config (BridgeConfig): Resolved bridge location and timeout.
        fallback_as_file (bool): For voice, select MP3 file representation.

    Returns:
        dict: The decoded bridge reply.
    """
    payload = {
        "action": "send_media_now",
        "media_path": media_path,
        "kind": kind,
        "fallback_as_file": fallback_as_file,
    }
    if config.session_id:
        payload["session_id"] = config.session_id
    return call_bridge(payload, config)


def describe_failure(error: Exception, config: BridgeConfig) -> str:
    """Build an actionable error string for a failed bridge call.

    Args:
        error (Exception): The exception raised while talking to the bridge.
        config (BridgeConfig): The resolved bridge location, used in the hint.

    Returns:
        str: A single-line message that names the cause and the next step.
    """
    if isinstance(error, FileNotFoundError):
        return (
            f"error: weixin bridge is not running, socket {config.socket_path} "
            "does not exist; start the weixin listener first"
        )
    if isinstance(error, (ConnectionRefusedError, ConnectionResetError)):
        return (
            f"error: weixin bridge refused the connection at {config.socket_path}; "
            "the listener may be restarting"
        )
    if isinstance(error, socket.timeout):
        return (
            f"error: weixin bridge did not answer within {config.timeout_s:.1f}s; "
            "the listener may be blocked"
        )
    return f"error: weixin bridge call failed: {type(error).__name__}: {error}"
