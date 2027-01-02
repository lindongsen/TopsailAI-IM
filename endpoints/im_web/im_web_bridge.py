'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-26
Purpose: Talk to the local weixin bridge socket from the im_web channel.

The im_web channel is a bridge client, not a second listener: it never owns the
bot token, never polls WeChat, and never reads the listener's state files. It
speaks the same JSON-line protocol as every other client, and it reuses
`plugin_im/weixin_bridge.py` for the socket call and the failure wording, so
there is exactly one implementation of that logic in the project.

Four existing actions are used: `recent`, `status`, `inject_inbound` and
`send_media`. No action is added for this channel, because the dispatch table is
pinned by the skill document guard and the skill belongs to another ledger.
'''

from __future__ import annotations

import os
import sys

PROJECT_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
TOOLS_DIR = os.path.join(PROJECT_DIR, "plugin_im")

if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import weixin_bridge  # noqa: E402  (path is prepared above)
import weixin_direct_store  # noqa: E402  (path is prepared above)

# The bridge refuses text above this limit rather than truncating it, so the
# channel checks it first and the operator gets a usable message.
MAX_TEXT_CHARS = 8000
# The bridge refuses a `recent` limit above this value.
MAX_RECENT_LIMIT = 50
# The source this channel reports on every message it injects. The bridge
# validates the value against its own closed vocabulary, so the channel names
# itself here rather than letting the bridge fall back to the hook default.
SOURCE_IM_WEB = "im_web"


class BridgeError(Exception):
    """Raised when the bridge cannot be reached or refuses a request."""


def _bridge_config(config):
    """Build the shared client's config from the im_web channel config.

    Args:
        config (im_web_config.ImWebConfig): Resolved im_web channel configuration.

    Returns:
        weixin_bridge.BridgeConfig: The socket location, timeout and store URL.
    """
    return weixin_bridge.BridgeConfig(
        socket_path=config.bridge_socket,
        timeout_s=config.bridge_timeout_s,
        store_url=getattr(config, "message_store_url", ""),
    )


def _call(config, payload):
    """Send one request to the bridge and return its reply.

    Args:
        config (im_web_config.ImWebConfig): Resolved im_web channel configuration.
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
        config (im_web_config.ImWebConfig): Resolved im_web channel configuration.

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
    destination="",
):
    """Read the newest messages the bridge has observed.

    The page asks for both bounded record buffers so it can show one
    arrival-ordered view of bridge activity. The bridge labels each record with
    its direction when the outbound half is requested and adds source,
    destination, and delivery when provenance metadata is requested. Reading
    these records does not make im_web a delivery destination.

    Args:
        config (im_web_config.ImWebConfig): Resolved im_web channel configuration.
        limit (int): How many messages to ask for, 1 to 50.
        include_outbound (bool): Whether to merge the outbound messages in.
        include_meta (bool): Whether to add the source, destination and
            delivery labels.
        after_id (int | None): Select rows newer than this id.
        before_id (int | None): Select rows older than this id.
        session_id (str): Optional session filter; a non-empty value selects
            only the records that belong to that session.
        destination (str): Optional destination filter; a non-empty value
            selects only the records written for that destination.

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
            **({"destination": destination} if destination else {}),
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


def durable_recent(config, limit, session_id="", destination=""):
    """Read the newest messages from the durable store, oldest first.

    This is the one recorded exception to the channel's socket-only rule: when
    the bridge socket is unreachable the listener is not running, so the page
    reads the same message store the listener writes. The reader is the shared
    stdlib module the reply hook uses, so both sides agree on one schema.

    Args:
        config (im_web_config.ImWebConfig): Resolved im_web channel configuration.
        limit (int): How many messages to ask for, 1 to 50.
        session_id (str): Optional session filter; a non-empty value selects
            only the rows that belong to that session.
        destination (str): Optional destination filter; a non-empty value
            selects only the rows written for that destination.

    Returns:
        list[dict]: The newest messages, oldest first.

    Raises:
        BridgeError: When the store cannot be read, so the caller reports an
            explicit error instead of an empty success.
    """
    bounded = max(1, min(int(limit), MAX_RECENT_LIMIT))
    store_url = getattr(config, "message_store_url", "")
    try:
        return weixin_direct_store.read_recent(
            store_url, bounded, session_id, destination
        )
    except (OSError, ValueError) as error:
        raise BridgeError(f"error: durable message store unavailable: {error}") from error


def inject_inbound(config, user_id, text, kind="text"):
    """Feed one message through the listener's own inbound intake.

    Args:
        config (im_web_config.ImWebConfig): Resolved im_web channel configuration.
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
            "source": SOURCE_IM_WEB,
        },
    )



def send_media(config, user_id, media_path, kind, fallback_as_file=True):
    """Send one local media file to the configured WeChat conversation.

    The bridge owns the whole media transaction: it validates the path against
    its approved outbound-media directories, checks the kind and the size cap,
    encrypts the bytes and uploads them to the WeChat CDN. The channel only
    names an absolute path, so binary data never travels through the socket.

    Args:
        config (im_web_config.ImWebConfig): Resolved im_web channel configuration.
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
