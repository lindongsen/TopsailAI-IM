'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-29
Purpose: Unit tests for the per-user session registry and workspace derivation.

Multi-user mode maps one WeChat user to one agent session and, optionally, one
workspace folder. These tests pin the two properties that make that safe: a
session id the CLI accepts, and a workspace folder that can never escape the
configured workspace root.
'''

import config as listener_config
import user_sessions
from user_sessions import (
    SESSION_ID_PATTERN,
    UserSessionRegistry,
    is_safe_folder_name,
    sanitize_session_id,
    user_workspace,
    workspace_folder_name,
)


def test_multi_user_defaults_are_off(monkeypatch):
    """The switch and the per-user workspace must both default to off."""
    for name in (
        "TOPSAILAI_WEIXIN_MULTI_USER",
        "TOPSAILAI_WEIXIN_PER_USER_WORKSPACE",
        "TOPSAILAI_WEIXIN_USER_SESSIONS_MAX",
    ):
        monkeypatch.delenv(name, raising=False)

    resolved = listener_config.load_config()

    assert resolved.multi_user is False
    assert resolved.per_user_workspace is False
    assert resolved.user_sessions_max == listener_config.DEFAULT_USER_SESSIONS_MAX


def test_multi_user_switch_is_configurable(monkeypatch):
    """An explicit value must reach the resolved configuration."""
    monkeypatch.setenv("TOPSAILAI_WEIXIN_MULTI_USER", "1")
    monkeypatch.setenv("TOPSAILAI_WEIXIN_PER_USER_WORKSPACE", "1")
    monkeypatch.setenv("TOPSAILAI_WEIXIN_USER_SESSIONS_MAX", "7")

    resolved = listener_config.load_config()

    assert resolved.multi_user is True
    assert resolved.per_user_workspace is True
    assert resolved.user_sessions_max == 7


def test_sanitized_session_id_matches_the_cli_shape():
    """A WeChat user id contains `@` and dots, which the CLI refuses."""
    session_id = sanitize_session_id("operator@im.wechat")

    assert SESSION_ID_PATTERN.match(session_id)
    assert "." not in session_id
    assert "@" not in session_id


def test_sanitized_session_id_is_stable_and_distinct():
    """A restart must resolve the same user, and two users must not collide."""
    first = sanitize_session_id("a@b.c")
    second = sanitize_session_id("a_b_c")

    assert first == sanitize_session_id("a@b.c")
    assert first != second


def test_sanitized_session_id_is_bounded():
    """A very long user id must still produce a CLI-valid session id."""
    session_id = sanitize_session_id("x" * 500)

    assert len(session_id) <= 128
    assert SESSION_ID_PATTERN.match(session_id)


def test_unsafe_folder_names_are_refused():
    """A path separator or a parent reference must never be a folder name."""
    assert is_safe_folder_name("operator") is True
    assert is_safe_folder_name("..") is False
    assert is_safe_folder_name("a/b") is False
    assert is_safe_folder_name("") is False


def test_workspace_folder_is_named_by_the_user_id():
    """A safe user id is used verbatim as the folder name."""
    assert workspace_folder_name("operator") == "operator"
    assert user_workspace("/srv/workspace", "operator") == "/srv/workspace/operator"


def test_workspace_folder_cannot_escape_the_root():
    """A hostile user id must stay inside the configured workspace root."""
    derived = user_workspace("/srv/workspace", "../../etc")

    assert derived.startswith("/srv/workspace/")
    assert ".." not in derived.split("/srv/workspace/", 1)[1]


def test_registry_returns_the_recorded_session():
    """One user must resolve to the session that was registered for it."""
    registry = UserSessionRegistry()

    registry.register("operator", "u-operator-abc")

    assert registry.session_for("operator") == "u-operator-abc"
    assert registry.session_for("stranger") == ""


def test_registry_is_bounded():
    """An unbounded stream of distinct users must not grow the map forever."""
    registry = UserSessionRegistry(max_entries=2)

    for index in range(5):
        registry.register(f"user-{index}", f"session-{index}")

    assert registry.count() == 2
    assert registry.session_for("user-0") == ""
    assert registry.session_for("user-4") == "session-4"


def test_registry_lookup_keeps_an_active_user():
    """A lookup counts as use, so an active user is not evicted."""
    registry = UserSessionRegistry(max_entries=2)
    registry.register("first", "session-first")
    registry.register("second", "session-second")

    registry.session_for("first")
    registry.register("third", "session-third")

    assert registry.session_for("first") == "session-first"
    assert registry.session_for("second") == ""


def test_registry_forgets_one_user():
    """Forgetting a user must drop only that user's record."""
    registry = UserSessionRegistry()
    registry.register("first", "session-first")
    registry.register("second", "session-second")

    registry.forget("first")

    assert registry.session_for("first") == ""
    assert registry.session_for("second") == "session-second"
