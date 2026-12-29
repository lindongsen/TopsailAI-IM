'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-29
Purpose: Unit tests for the listener's multi-user session registry.

Multi-user mode gives every WeChat user their own agent session. These tests pin
the three facts that make that safe: the switch is off by default, the first
contact from a user creates exactly one session, and the per-user workspace is a
folder under the configured workspace root.
'''

import asyncio
import os

import config as listener_config
import user_sessions
import weixin_listener
from rotating_log import RotatingLog
from weixin_listener import Listener


class RecordingSupervisor:
    """A supervisor that never touches the CLI or the WeChat API."""

    def __init__(self) -> None:
        """Create an empty recorder."""
        self.stopped = 0

    def set_progress(self, progress) -> None:
        """Accept the progress callback without using it."""

    async def deliver(self, text: str) -> bool:
        """Report a successful delivery without sending anything."""
        return True

    def stop(self) -> None:
        """Record that the listener released the agent."""
        self.stopped += 1

    async def observe_status(self) -> tuple:
        """Report no recorded session."""
        return [], "", ""

    async def observe_session_detail(self, session_id: str) -> tuple:
        """Report no stopped-session document."""
        return None, ""


def _listener(tmp_path, **overrides) -> Listener:
    """Build a listener whose state lives in the temporary directory."""
    resolved = listener_config.ListenerConfig(
        state_dir=str(tmp_path),
        socket_path=str(tmp_path / "bridge.sock"),
        token_path=str(tmp_path / "credentials.json"),
        log_path=str(tmp_path / "listener.log"),
        log_max_bytes=1024 * 1024,
        log_backups=2,
        allowed_users=(),
        base_url="",
        workspace=str(tmp_path / "workspace"),
        agent_target_path=str(tmp_path / "agent.target.json"),
        session_history_path=str(tmp_path / "agent.sessions.json"),
        **overrides,
    )
    log = RotatingLog(resolved.log_path, resolved.log_max_bytes, resolved.log_backups)
    return Listener(resolved, log, RecordingSupervisor())


def test_multi_user_is_off_by_default(tmp_path):
    """An existing deployment keeps its single shared agent."""
    listener = _listener(tmp_path)

    assert listener._config.multi_user is False
    assert listener._config.per_user_workspace is False


def test_single_user_mode_returns_the_shared_supervisor(tmp_path):
    """With the switch off every user shares the one supervisor."""
    listener = _listener(tmp_path)

    assert listener._supervisor_for("user-a") is listener._supervisor
    assert listener._supervisor_for("user-b") is listener._supervisor


def test_first_contact_creates_one_session_per_user(tmp_path):
    """Two users get two distinct sessions, and a repeat keeps the same one."""
    listener = _listener(tmp_path, multi_user=True)

    first = listener._session_for_user("user-a")
    second = listener._session_for_user("user-b")
    again = listener._session_for_user("user-a")

    assert first and second
    assert first != second
    assert again == first
    assert listener._user_sessions.count() == 2


def test_session_id_is_cli_valid(tmp_path):
    """A WeChat user id contains characters the CLI refuses, so it is derived."""
    listener = _listener(tmp_path, multi_user=True)

    session_id = listener._session_for_user("operator@im.wechat")

    assert user_sessions.SESSION_ID_PATTERN.match(session_id)
    assert "." not in session_id


def test_per_user_workspace_is_a_folder_under_the_configured_root(tmp_path):
    """The per-user workspace is named by the user id under the workspace root."""
    listener = _listener(tmp_path, multi_user=True, per_user_workspace=True)

    listener._supervisor_for("user-a")

    workspace = listener._user_supervisors["user-a"]._config.workspace
    assert workspace == os.path.join(str(tmp_path / "workspace"), "user-a")
    assert os.path.isdir(workspace)


def test_shared_workspace_is_used_when_per_user_workspace_is_off(tmp_path):
    """With the per-user switch off every session uses the configured workspace."""
    listener = _listener(tmp_path, multi_user=True)

    listener._supervisor_for("user-a")

    workspace = listener._user_supervisors["user-a"]._config.workspace
    assert workspace == str(tmp_path / "workspace")


def test_per_user_target_record_is_per_session(tmp_path):
    """One shared target record would let two users overwrite each other."""
    listener = _listener(tmp_path, multi_user=True)

    listener._supervisor_for("user-a")
    listener._supervisor_for("user-b")

    first = listener._user_supervisors["user-a"]._config.target_path
    second = listener._user_supervisors["user-b"]._config.target_path
    assert first != second
    assert os.path.dirname(first) == str(tmp_path)


def test_multi_user_status_lists_the_registry(tmp_path):
    """`/status` reports the registry instead of one session."""
    listener = _listener(tmp_path, multi_user=True)

    empty = listener._multi_user_status_text()
    listener._session_for_user("user-a")
    listed = listener._multi_user_status_text()

    assert empty == "Multi-user mode is on; no user session has been created yet."
    assert listed.splitlines()[0] == "Multi-user sessions (1):"
    assert "user-a ->" in listed.splitlines()[1]


def test_status_uses_the_registry_in_multi_user_mode(tmp_path):
    """The `/status` reply switches to the registry when the switch is on."""
    listener = _listener(tmp_path, multi_user=True)

    text = asyncio.run(listener._status_text())

    assert text.startswith("Multi-user mode is on")


def _fake_clients(monkeypatch):
    """Replace the CLI client with a recorder and return the created list."""
    created = []

    def build(config, log, progress=None, history=None):
        supervisor = RecordingSupervisor()
        supervisor.config = config
        created.append(supervisor)
        return supervisor

    monkeypatch.setattr(weixin_listener, "TopsailAICliAgent", build)
    return created


def test_explicit_stop_releases_every_user_supervisor(tmp_path, monkeypatch):
    """An explicit stop must not leave a per-user agent running."""
    created = _fake_clients(monkeypatch)
    listener = _listener(tmp_path, multi_user=True)
    listener._supervisor_for("user-a")
    listener._supervisor_for("user-b")

    listener.request_stop(stop_agent=True)
    listener._release_agent()

    assert listener._supervisor.stopped == 1
    assert len(created) == 2
    assert all(supervisor.stopped == 1 for supervisor in created)


def test_restart_preserves_every_user_supervisor(tmp_path, monkeypatch):
    """A restart keeps the agents, because they hold the in-use sessions."""
    created = _fake_clients(monkeypatch)
    listener = _listener(tmp_path, multi_user=True)
    listener._supervisor_for("user-a")

    listener.request_stop(stop_agent=False)
    listener._release_agent()

    assert listener._supervisor.stopped == 0
    assert created[0].stopped == 0


def test_supervisor_map_is_bounded(tmp_path):
    """An unbounded stream of distinct users must not grow the map forever."""
    listener = _listener(tmp_path, multi_user=True, user_sessions_max=2)

    for index in range(4):
        listener._supervisor_for(f"user-{index}")

    assert len(listener._user_supervisors) == 2
    assert "user-0" not in listener._user_supervisors


def test_known_session_does_not_create_a_session(tmp_path):
    """An outbound record must not launch a session of its own."""
    listener = _listener(tmp_path, multi_user=True)

    assert listener._known_session("user-a") == ""
    assert listener._user_sessions.count() == 0


def test_single_user_mode_has_no_session_id(tmp_path):
    """Single-user mode keeps the stored record and every path unchanged."""
    listener = _listener(tmp_path)

    assert listener._session_for_user("user-a") == ""
    assert listener._known_session("user-a") == ""
