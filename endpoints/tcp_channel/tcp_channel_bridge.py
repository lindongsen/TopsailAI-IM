'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-31
Purpose: Talk to the local weixin bridge socket from the TCP adapter channel.

The TCP adapter is a bridge client, not a second listener: it never owns the
bot token, never polls WeChat, and never reads the listener's state files. It
speaks the same JSON-line protocol as every other client and reuses
`plugin_weixin/weixin_bridge.py` for the socket call and the failure wording, so
there is exactly one implementation of that logic in the project.

The adapter forwards only the four actions the local web channel already uses:
`status`, `recent`, `inject_inbound` and `send_media`. No action is added,
because the dispatch table is pinned by the skill document guard. The actions
that address a recipient the caller does not own (`send`, `reply_*`,
`notify_pending`, `inject_btw`, `send_media_now`) are deliberately absent: a
network caller must not be able to push text to WeChat or to another session.

A network caller also must not be able to name an arbitrary file, so a media
send is accepted only for a path inside the channel's own media directory.
'''

from __future__ import annotations

import os
import sys

PROJECT_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
TOOLS_DIR = os.path.join(PROJECT_DIR, "plugin_weixin")

if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import weixin_bridge  # noqa: E402  (path is prepared above)

# The bridge refuses text above this limit rather than truncating it, so the
# channel checks it first and the caller gets a usable message.
MAX_TEXT_CHARS = 8000
# The bridge refuses a `recent` limit above this value.
MAX_RECENT_LIMIT = 50
# The source this channel reports on every message it injects. The bridge
# validates the value against its own closed vocabulary, so the channel names
# itself here rather than letting the bridge fall back to the hook default.
# The vocabulary is closed and pinned by a unit test, so the adapter reuses the
# existing `im_web` source instead of adding a second spelling for one concept.
SOURCE_TCP_CHANNEL = "im_web"

# The only actions a network caller may reach. Everything else in the dispatch
# table addresses a recipient or a session the caller does not own.
ALLOWED_ACTIONS = frozenset({"status", "recent", "inject_inbound", "send_media"})


class BridgeError(Exception):
    """Raised when the bridge cannot be reached or refuses a request."""


def _bridge_config(config):
    """Build the shared client's config from the TCP channel config.

    Args:
        config (tcp_channel_config.TcpChannelConfig): Resolved channel config.

    Returns:
        weixin_bridge.BridgeConfig: The socket location and timeout.
    """
    return weixin_bridge.BridgeConfig(
        socket_path=config.bridge_socket,
        timeout_s=config.bridge_timeout_s,
    )


def _call(config, payload):
    """Send one request to the bridge and return its reply.

    Args:
        config (tcp_channel_config.TcpChannelConfig): Resolved channel config.
        payload (dict): The request body, including an `action` key.

    Returns:
        dict: The decoded bridge reply.

    Raises:
        BridgeError: When the bridge is unreachable or the reply is unusable.
    """
    bridge_config = _bridge_config(config)
    try:
        reply = weixin_bridge.call_bridge(payload, bridge_config)
    except Exception as error:
        raise BridgeError(
            weixin_bridge.describe_failure(error, bridge_config)
        ) from error
    if not isinstance(reply, dict):
        raise BridgeError("error: bridge returned an unexpected reply")
    return reply


def status(config):
    """Read the bridge login state.

    Args:
        config (tcp_channel_config.TcpChannelConfig): Resolved channel config.

    Returns:
        dict: The bridge reply.

    Raises:
        BridgeError: When the bridge is unreachable.
    """
    return _call(config, {"action": "status"})


def recent(
    config,
    limit,
    include_outbound=True,
    include_meta=True,
    after_id=None,
    before_id=None,
    session_id="",
):
    """Read the newest messages the bridge has observed.

    Args:
        config (tcp_channel_config.TcpChannelConfig): Resolved channel config.
        limit (int): How many messages to ask for, 1 to 50.
        include_outbound (bool): Whether to merge the outbound messages in.
        include_meta (bool): Whether to add the source, destination and
            delivery labels.
        after_id (int | None): Select rows newer than this id.
        before_id (int | None): Select rows older than this id.
        session_id (str): Optional session filter.

    Returns:
        list[dict]: The messages, oldest first.

    Raises:
        BridgeError: When the bridge is unreachable or refuses the request.
    """
    bounded = max(1, min(int(limit), MAX_RECENT_LIMIT))
    reply = _call(
        config,
        {
            "action": "recent",
            "limit": bounded,
            "include_outbound": bool(include_outbound),
            "include_meta": bool(include_meta),
            "persisted": True,
            **({"after_id": after_id} if after_id is not None else {}),
            **({"before_id": before_id} if before_id is not None else {}),
            **({"session_id": session_id} if session_id else {}),
        },
    )
    if not reply.get("ok"):
        raise BridgeError(
            "error: " + (reply.get("error") or "unknown bridge error")
        )
    messages = reply.get("messages")
    if not isinstance(messages, list):
        return []
    return [message for message in messages if isinstance(message, dict)]


def inject_inbound(config, user_id, text, kind="text"):
    """Feed one message through the listener's own inbound intake.

    Args:
        config (tcp_channel_config.TcpChannelConfig): Resolved channel config.
        user_id (str): The WeChat user id the message is attributed to.
        text (str): The message text.
        kind (str): The message kind, normally `text`.

    Returns:
        dict: The bridge reply.

    Raises:
        BridgeError: When the bridge is unreachable.
    """
    return _call(
        config,
        {
            "action": "inject_inbound",
            "user_id": user_id,
            "text": text,
            "kind": kind,
            "source": SOURCE_TCP_CHANNEL,
        },
    )


def send_media(config, user_id, media_path, kind, fallback_as_file=True):
    """Send one local media file to the configured WeChat conversation.

    The bridge owns the whole media transaction: it validates the path against
    its approved outbound-media directories, checks the kind and the size cap,
    encrypts the bytes and uploads them to the WeChat CDN. The channel only
    names an absolute path, so binary data never travels through the socket.

    Args:
        config (tcp_channel_config.TcpChannelConfig): Resolved channel config.
        user_id (str): The WeChat user id to address.
        media_path (str): Absolute path of the file to send.
        kind (str): One of image, video, voice, or file.
        fallback_as_file (bool): For voice, select MP3 file representation.

    Returns:
        dict: The bridge reply.

    Raises:
        BridgeError: When the bridge is unreachable.
    """
    return _call(
        config,
        {
            "action": "send_media",
            "to": user_id,
            "media_path": media_path,
            "kind": kind,
            "fallback_as_file": bool(fallback_as_file),
        },
    )


def media_path_refusal(media_dir, media_path):
    """Report why a network caller may not name this media file.

    A network caller must not be able to name any file the bridge would accept,
    so the path is resolved and checked against the channel's own media
    directory. A symlink that escapes the directory is refused, because the
    containment check runs on the resolved path.

    Args:
        media_dir (str): The channel's media directory, or empty when unset.
        media_path (str): The path the caller named.

    Returns:
        str: The refusal reason, or an empty string when the path is usable.
    """
    if not media_dir:
        return (
            "no media directory is configured; set "
            "TOPSAILAI_WEIXIN_TCP_CHANNEL_MEDIA_DIR to allow a media send"
        )
    if not isinstance(media_path, str) or not media_path.strip():
        return "parameter 'media_path' must be a non-empty string"
    root = os.path.realpath(os.path.expanduser(media_dir))
    candidate = os.path.realpath(os.path.expanduser(media_path.strip()))
    try:
        inside = os.path.commonpath([root, candidate]) == root
    except ValueError:
        inside = False
    if not inside or candidate == root:
        return "media_path must be inside the configured media directory"
    if not os.path.isfile(candidate):
        return "media_path does not name a readable file"
    return ""
