'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-26
Purpose: Resolve the im_web channel configuration from the environment at startup.

The im_web channel is a separate process beside the listener, so it has its own
configuration boundary: environment variables are read once here and converted
into an explicit object, and no other module in `im_web/` reads process-wide state.

The channel introduces no user identity. The single recipient it may address is
the configured operator, which is the first entry of
`TOPSAILAI_WEIXIN_ALLOWED_USERS` — the same convention the listener and the
hooks already use, so the concept needs no second spelling and no second key.
An empty allowlist leaves no operator, and the channel then refuses to send
instead of guessing a recipient.

The five channel keys were renamed from `TOPSAILAI_WEIXIN_WEB_*` to
`TOPSAILAI_WEIXIN_IM_WEB_*`. The old names are still read as a fallback, so a
conffile an operator already edited keeps working after the rename.
'''

from __future__ import annotations

import os
from dataclasses import dataclass

# Loopback by default: the channel has no login, so it must not be reachable
# from another host unless the operator deliberately binds one.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
# The bridge refuses a `recent` limit above 50, so the page cannot ask for more.
DEFAULT_MAX_MESSAGES = 50
DEFAULT_TIMEOUT_MS = 15000
# Host names the channel answers to. A request whose Host header is not in this
# set is refused, because a page on another origin could otherwise reach the
# loopback port through DNS rebinding and read the conversation.
DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1", "::1")

# The small message metadata line is hidden by default: the bubble colour and
# the message body already say who spoke, so the provenance labels are opt-in.
DEFAULT_SHOW_META = False

# How a message timestamp is rendered. The default is the message's own local
# time, which is what the page showed before the relative form was introduced;
# the relative form ("1 min ago") is opt-in.
TIME_FORMAT_LOCAL = "local"
TIME_FORMAT_RELATIVE = "relative"
DEFAULT_TIME_FORMAT = TIME_FORMAT_LOCAL
TIME_FORMATS = (TIME_FORMAT_LOCAL, TIME_FORMAT_RELATIVE)

# The topsailai-data CLI the ledger browser runs. A bare name is the portable
# default, because the CLI is normally installed on the operator's PATH; the
# unit publishes the directory that holds it, and an operator who keeps it
# elsewhere names it through `TOPSAILAI_WEIXIN_LEDGER_CLI`.
DEFAULT_LEDGER_CLI = "topsailai-data"

# The channel keys, and the legacy spelling each one replaced. The legacy name
# is read only when the new one is unset or empty, so an operator who already
# edited the old conffile keeps their value after the rename.
ENV_HOST = "TOPSAILAI_WEIXIN_IM_WEB_HOST"
ENV_PORT = "TOPSAILAI_WEIXIN_IM_WEB_PORT"
ENV_MAX_MESSAGES = "TOPSAILAI_WEIXIN_IM_WEB_MAX_MESSAGES"
ENV_ALLOWED_HOSTS = "TOPSAILAI_WEIXIN_IM_WEB_ALLOWED_HOSTS"
ENV_UPLOAD_DIR = "TOPSAILAI_WEIXIN_IM_WEB_UPLOAD_DIR"
ENV_SHOW_META = "TOPSAILAI_WEIXIN_IM_WEB_SHOW_META"
ENV_TIME_FORMAT = "TOPSAILAI_WEIXIN_IM_WEB_TIME_FORMAT"
ENV_LEDGER_OBJECT = "TOPSAILAI_WEIXIN_LEDGER_OBJECT"
ENV_LEDGER_CLI = "TOPSAILAI_WEIXIN_LEDGER_CLI"
LEGACY_ENV_HOST = "TOPSAILAI_WEIXIN_WEB_HOST"
LEGACY_ENV_PORT = "TOPSAILAI_WEIXIN_WEB_PORT"
LEGACY_ENV_MAX_MESSAGES = "TOPSAILAI_WEIXIN_WEB_MAX_MESSAGES"
LEGACY_ENV_ALLOWED_HOSTS = "TOPSAILAI_WEIXIN_WEB_ALLOWED_HOSTS"
LEGACY_ENV_UPLOAD_DIR = "TOPSAILAI_WEIXIN_WEB_UPLOAD_DIR"


@dataclass(frozen=True)
class ImWebConfig:
    """Resolved configuration for one im_web channel run."""

    host: str
    port: int
    max_messages: int
    bridge_socket: str
    bridge_timeout_s: float
    operator_user: str
    allowed_hosts: tuple[str, ...]
    # Where an uploaded file is written before the bridge sends it. It must sit
    # inside one of the listener's approved outbound-media roots, or the bridge
    # refuses the send. Empty disables uploads instead of guessing a directory.
    upload_dir: str = ""
    # Empty disables ledger browsing; no deployment-specific object is guessed.
    ledger_object: str = ""
    # Command name or absolute path of the topsailai-data CLI the ledger browser
    # runs. The service PATH is minimal and does not contain the CLI's install
    # directory, so a bare name resolves only in an interactive shell.
    ledger_cli: str = DEFAULT_LEDGER_CLI
    # The im_bridge message store URL, read only when the bridge socket is
    # unreachable so the page can show the durable recent history. Empty keeps
    # the default derived from the state directory.
    message_store_url: str = ""
    # Whether the page shows the small message metadata line (source,
    # destination, kind, direction, delivery, and the compact id). Off by
    # default: the bubble colour already names the source.
    show_meta: bool = DEFAULT_SHOW_META
    # How a message timestamp is rendered: the message's own local time
    # (`local`, the default) or the relative form (`relative`, "1 min ago").
    time_format: str = DEFAULT_TIME_FORMAT


def _read_env(name: str, legacy_name: str) -> str:
    """Read one channel setting, falling back to its legacy spelling.

    The new name wins when it carries a value; the legacy name is read only
    when the new one is unset or empty, so an operator who edited the old
    conffile keeps their value after the rename.

    Args:
        name (str): The current environment variable name.
        legacy_name (str): The name this key carried before the rename.

    Returns:
        str: The raw value, or an empty string when neither name is set.
    """
    raw = (os.environ.get(name) or "").strip()
    if raw:
        return raw
    return (os.environ.get(legacy_name) or "").strip()


def _read_port(name: str, legacy_name: str, default: int) -> int:
    """Read a TCP port from the environment.

    Args:
        name (str): Environment variable name.
        legacy_name (str): Legacy environment variable name.
        default (int): Value used when unset or invalid.

    Returns:
        int: The resolved port, always inside 1..65535.
    """
    raw = _read_env(name, legacy_name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if 1 <= value <= 65535 else default


def _read_max_messages(name: str, legacy_name: str, default: int) -> int:
    """Read the page's message bound from the environment.

    The bridge refuses a `recent` limit above 50, so a larger value is clamped
    instead of producing a request the bridge would reject.

    Args:
        name (str): Environment variable name.
        legacy_name (str): Legacy environment variable name.
        default (int): Value used when unset or invalid.

    Returns:
        int: The resolved bound, always inside 1..50.
    """
    raw = _read_env(name, legacy_name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    if value < 1:
        return default
    return min(value, 50)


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
    raw = _read_env(ENV_ALLOWED_HOSTS, LEGACY_ENV_ALLOWED_HOSTS)
    parsed = tuple(part.strip().lower() for part in raw.split(",") if part.strip())
    return parsed or DEFAULT_ALLOWED_HOSTS


def _read_operator_user() -> str:
    """Read the single recipient this channel may address.

    The value is the first allowlisted user, which is the same convention the
    listener and the hooks use to resolve the operator. An empty allowlist
    accepts everyone, so there is no single operator to address; returning an
    empty string keeps the send path refused instead of guessing one.

    Returns:
        str: The operator user id, or an empty string when none is configured.
    """
    raw = os.environ.get("TOPSAILAI_WEIXIN_ALLOWED_USERS", "")
    for part in raw.replace(";", ",").split(","):
        if part.strip():
            return part.strip()
    return ""


def _read_upload_dir(state_dir: str) -> str:
    """Read the directory an uploaded file is written to before it is sent.

    The bridge accepts a media source only inside one of its approved
    outbound-media roots, and the listener's default roots are the agent
    workspace and `<state>/media`. The default here therefore sits inside
    `<state>/media`, and it follows `TOPSAILAI_WEIXIN_MEDIA_DIR` when the
    operator moved that directory. An explicit value wins, because an operator
    who moved the approved roots must be able to move the upload directory with
    them.

    Args:
        state_dir (str): The resolved listener state directory.

    Returns:
        str: The absolute upload directory.
    """
    explicit = _read_env(ENV_UPLOAD_DIR, LEGACY_ENV_UPLOAD_DIR)
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    media_dir = (os.environ.get("TOPSAILAI_WEIXIN_MEDIA_DIR") or "").strip()
    base = os.path.abspath(os.path.expanduser(media_dir)) if media_dir else os.path.join(
        state_dir, "media"
    )
    return os.path.join(base, "im-web-uploads")


def _read_message_store_url(state_dir: str) -> str:
    """Read the im_bridge message store URL for the durable read fallback.

    The listener owns this variable and the channel reads the same one, so both
    sides resolve one database. An unset value falls back to the default SQLite
    file beside the other listener state, which is the same default the listener
    uses.

    Args:
        state_dir (str): The resolved listener state directory.

    Returns:
        str: The configured store URL, or the default SQLite URL.
    """
    explicit = (os.environ.get("TOPSAILAI_WEIXIN_MESSAGE_STORE_URL") or "").strip()
    if explicit:
        return explicit
    return f"sqlite:///{os.path.join(state_dir, 'messages.db')}"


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


def _read_time_format(name: str, default: str) -> str:
    """Read how a message timestamp is rendered.

    An unknown or empty value falls back to the default instead of being
    forwarded to the page, so a typo cannot leave the page with a mode it does
    not implement.

    Args:
        name (str): Environment variable name.
        default (str): Value used when unset or invalid.

    Returns:
        str: One of `TIME_FORMATS`.
    """
    raw = os.environ.get(name, "").strip().lower()
    if raw in TIME_FORMATS:
        return raw
    return default


def load_config() -> ImWebConfig:
    """Build the im_web channel configuration from the environment.

    Returns:
        ImWebConfig: The resolved configuration.
    """
    state_dir = os.environ.get("TOPSAILAI_WEIXIN_STATE_DIR") or os.path.join(
        os.path.expanduser("~"), ".topsailai-weixin"
    )
    socket_path = (
        os.environ.get("TOPSAILAI_WEIXIN_BRIDGE_SOCKET")
        or os.path.join(state_dir, "bridge.sock")
    )
    host = _read_env(ENV_HOST, LEGACY_ENV_HOST) or DEFAULT_HOST

    return ImWebConfig(
        host=host,
        port=_read_port(ENV_PORT, LEGACY_ENV_PORT, DEFAULT_PORT),
        max_messages=_read_max_messages(
            ENV_MAX_MESSAGES, LEGACY_ENV_MAX_MESSAGES, DEFAULT_MAX_MESSAGES
        ),
        bridge_socket=socket_path,
        bridge_timeout_s=_read_timeout_s(
            "TOPSAILAI_WEIXIN_TIMEOUT_MS", DEFAULT_TIMEOUT_MS
        ),
        operator_user=_read_operator_user(),
        allowed_hosts=_read_allowed_hosts(),
        upload_dir=_read_upload_dir(state_dir),
        ledger_object=(os.environ.get(ENV_LEDGER_OBJECT) or "").strip(),
        ledger_cli=(os.environ.get(ENV_LEDGER_CLI) or "").strip() or DEFAULT_LEDGER_CLI,
        message_store_url=_read_message_store_url(state_dir),
        show_meta=_read_bool(ENV_SHOW_META, DEFAULT_SHOW_META),
        time_format=_read_time_format(ENV_TIME_FORMAT, DEFAULT_TIME_FORMAT),
    )
