'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-31
Purpose: Resolve the TCP adapter channel configuration from the environment.

The TCP adapter is a sibling channel beside im_web and WeChat: a separate
process that connects to the bridge socket and offers a network-facing
transport. It is off by default, so a deployment that sets nothing keeps the
Unix socket path and every existing behaviour unchanged.

The channel has no user identity and no login of its own, so the network
transport is guarded by a bearer token read from the environment. An enabled
channel with an empty token refuses to start instead of listening unguarded.

The channel never names a recipient: the single recipient it may address is the
configured operator, resolved from the first entry of
`TOPSAILAI_WEIXIN_ALLOWED_USERS`, the same convention the listener and the
im_web channel already use.
'''

from __future__ import annotations

import os
from dataclasses import dataclass

# Loopback by default: the channel is a local adapter unless the operator
# deliberately binds another address, and a non-loopback bind also needs its
# host name in the allowed-host list.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8788
DEFAULT_TIMEOUT_MS = 15000
# Host names the channel answers to. A request whose Host header is not in this
# set is refused, because a page on another origin could otherwise reach the
# port through DNS rebinding.
DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1", "::1")

ENV_ENABLED = "TOPSAILAI_WEIXIN_TCP_CHANNEL_ENABLED"
ENV_HOST = "TOPSAILAI_WEIXIN_TCP_CHANNEL_HOST"
ENV_PORT = "TOPSAILAI_WEIXIN_TCP_CHANNEL_PORT"
ENV_TOKEN = "TOPSAILAI_WEIXIN_TCP_CHANNEL_TOKEN"
ENV_ALLOWED_HOSTS = "TOPSAILAI_WEIXIN_TCP_CHANNEL_ALLOWED_HOSTS"
ENV_MEDIA_DIR = "TOPSAILAI_WEIXIN_TCP_CHANNEL_MEDIA_DIR"


@dataclass(frozen=True)
class TcpChannelConfig:
    """Resolved configuration for one TCP adapter channel run."""

    enabled: bool
    host: str
    port: int
    bridge_socket: str
    bridge_timeout_s: float
    allowed_hosts: tuple[str, ...]
    # The bearer token that guards the network transport. Empty means the
    # channel refuses to start when it is enabled, never that it listens open.
    token: str = ""
    # The single recipient the channel may address, resolved from the first
    # entry of TOPSAILAI_WEIXIN_ALLOWED_USERS. Empty leaves no recipient, so a
    # write is refused instead of guessing one.
    operator_user: str = ""
    # The only directory a network caller may name a media file inside. Empty
    # refuses every media send, because a network caller must not be able to
    # name any file the bridge would accept.
    media_dir: str = ""


def _read_bool(name: str, default: bool) -> bool:
    """Read a boolean flag from the environment.

    A flag is off only for an explicit false spelling, so a typo cannot silently
    disable a feature the operator expected to be on.

    Args:
        name (str): Environment variable name.
        default (bool): Value used when unset.

    Returns:
        bool: The resolved value.
    """
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("0", "false", "no", "off"):
        return False
    return True


def _read_port(name: str, default: int) -> int:
    """Read a TCP port from the environment.

    Args:
        name (str): Environment variable name.
        default (int): Value used when unset or invalid.

    Returns:
        int: The resolved port, always inside 1..65535.
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if 1 <= value <= 65535 else default


def _read_timeout_s(name: str, default_ms: int) -> float:
    """Read the bridge timeout in milliseconds and convert it to seconds.

    Args:
        name (str): Environment variable name.
        default_ms (int): Value used when unset or invalid.

    Returns:
        float: The resolved timeout in seconds.
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default_ms / 1000.0
    try:
        value = int(raw)
    except ValueError:
        return default_ms / 1000.0
    if value <= 0:
        return default_ms / 1000.0
    return value / 1000.0


def _read_allowed_hosts() -> tuple[str, ...]:
    """Read the host names the channel answers to.

    An empty value falls back to the loopback names instead of disabling the
    check: an unset variable and a deliberately emptied one are
    indistinguishable here, and silently disabling a guard is the worse
    mistake.

    Returns:
        tuple[str, ...]: The allowed host names, never empty.
    """
    raw = os.environ.get(ENV_ALLOWED_HOSTS, "").strip()
    parsed = tuple(part.strip().lower() for part in raw.split(",") if part.strip())
    return parsed or DEFAULT_ALLOWED_HOSTS


def _read_operator_user() -> str:
    """Read the single recipient this channel may address.

    The value is the first allowlisted user, which is the same convention the
    listener and the im_web channel use to resolve the operator. An empty
    allowlist accepts everyone, so there is no single operator to address;
    returning an empty string keeps the write path refused instead of guessing
    one.

    Returns:
        str: The operator user id, or an empty string when none is configured.
    """
    raw = os.environ.get("TOPSAILAI_WEIXIN_ALLOWED_USERS", "")
    for part in raw.replace(";", ",").split(","):
        if part.strip():
            return part.strip()
    return ""


def _read_media_dir() -> str:
    """Read the only directory a network caller may name a media file inside.

    An empty value refuses every media send rather than defaulting to a broad
    root: the bridge accepts any file under its approved outbound-media roots,
    and a network caller must not be able to name an arbitrary file there.

    Returns:
        str: The absolute media directory, or an empty string when unset.
    """
    raw = (os.environ.get(ENV_MEDIA_DIR) or "").strip()
    if not raw:
        return ""
    return os.path.abspath(os.path.expanduser(raw))


def load_config() -> TcpChannelConfig:
    """Build the TCP adapter channel configuration from the environment.

    Returns:
        TcpChannelConfig: The resolved configuration.
    """
    state_dir = os.environ.get("TOPSAILAI_WEIXIN_STATE_DIR") or os.path.join(
        os.path.expanduser("~"), ".topsailai-weixin"
    )
    socket_path = (
        os.environ.get("TOPSAILAI_WEIXIN_BRIDGE_SOCKET")
        or os.path.join(state_dir, "bridge.sock")
    )
    host = (os.environ.get(ENV_HOST) or "").strip() or DEFAULT_HOST

    return TcpChannelConfig(
        enabled=_read_bool(ENV_ENABLED, False),
        host=host,
        port=_read_port(ENV_PORT, DEFAULT_PORT),
        bridge_socket=socket_path,
        bridge_timeout_s=_read_timeout_s(
            "TOPSAILAI_WEIXIN_TIMEOUT_MS", DEFAULT_TIMEOUT_MS
        ),
        allowed_hosts=_read_allowed_hosts(),
        token=(os.environ.get(ENV_TOKEN) or "").strip(),
        operator_user=_read_operator_user(),
        media_dir=_read_media_dir(),
    )
