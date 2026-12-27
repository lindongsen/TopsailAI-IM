'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Unit tests for the listener's single-session cluster query.

The watcher's `waiting_input` confirmation asks about one session, so the
listener reads that session through `agent-cluster-cli info <id> --json`
instead of re-reading the whole listing. Three properties matter:

1. The argv names the one session and asks for JSON.
2. A session the cluster no longer reports is a confirmed absence, so the
   reader returns None and the watcher drops the report.
3. Any other failure raises, because a failed query must never be read as
   "the session left waiting_input".
'''

import asyncio
import tempfile

import config
import weixin_listener
from slash_commands import CliResult
from weixin_listener import Listener


class _LogStub:
    """Accept log writes without touching the disk."""

    def __init__(self) -> None:
        """Start with an empty log."""
        self.lines = []

    def write(self, message: str) -> None:
        """Record one log line.

        Args:
            message (str): The line to record.
        """
        self.lines.append(message)


def _listener() -> Listener:
    """Build only the state the cluster session reader needs.

    Returns:
        Listener: A listener with config and log only.
    """
    listener = object.__new__(Listener)
    listener._config = config.ListenerConfig(
        state_dir=tempfile.gettempdir(),
        socket_path="/tmp/weixin-cluster-session-test.sock",
        token_path="/tmp/weixin-cluster-session-test.json",
        log_path="/tmp/weixin-cluster-session-test.log",
        log_max_bytes=1024 * 1024,
        log_backups=2,
        allowed_users=(),
        base_url="",
    )
    listener._log = _LogStub()
    return listener


def _patch(monkeypatch, result: CliResult) -> list:
    """Replace the cluster invocation with a recorder.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        result (CliResult): The outcome every invocation returns.

    Returns:
        list: The argv lists the reader passed, in call order.
    """
    calls = []

    def recorder(argv, binary_path, timeout_s, max_output_chars, cap_output):
        """Record one invocation and return the canned outcome."""
        calls.append(list(argv))
        return result

    monkeypatch.setattr(weixin_listener, "run_cluster_command", recorder)
    return calls


def test_the_reader_asks_the_cluster_about_the_one_session(monkeypatch):
    """The query must name the session and ask for JSON, never the listing."""
    calls = _patch(
        monkeypatch,
        CliResult(ok=True, output='{"session": {"state": "waiting_input"}}'),
    )
    listener = _listener()

    session = asyncio.run(listener._read_cluster_session("prov-1"))

    assert calls == [["info", "prov-1", "--json"]]
    assert session == {"state": "waiting_input"}


def test_a_session_the_cluster_no_longer_reports_is_a_confirmed_absence(monkeypatch):
    """Exit 2 with the not-found message means the session is gone."""
    _patch(
        monkeypatch,
        CliResult(
            ok=False,
            error='session "prov-1" was not found on any endpoint',
            exit_code=2,
        ),
    )
    listener = _listener()

    assert asyncio.run(listener._read_cluster_session("prov-1")) is None


def test_another_failure_raises_rather_than_reporting_absence(monkeypatch):
    """A timeout or a non-zero exit must not look like a vanished session."""
    _patch(
        monkeypatch,
        CliResult(ok=False, error="cluster timed out", exit_code=1, timed_out=True),
    )
    listener = _listener()

    try:
        asyncio.run(listener._read_cluster_session("prov-1"))
    except RuntimeError as error:
        assert "cluster timed out" in str(error)
    else:
        raise AssertionError("a failed query must raise")


def test_an_answer_without_a_session_record_raises(monkeypatch):
    """A document of the wrong shape is an error, not an empty session."""
    _patch(monkeypatch, CliResult(ok=True, output='{"endpoint_id": "ep1"}'))
    listener = _listener()

    try:
        asyncio.run(listener._read_cluster_session("prov-1"))
    except RuntimeError as error:
        assert "no session record" in str(error)
    else:
        raise AssertionError("a document without a session must raise")


def test_an_answer_that_is_not_json_raises(monkeypatch):
    """Unparseable output must raise instead of inventing a state."""
    _patch(monkeypatch, CliResult(ok=True, output="not json at all"))
    listener = _listener()

    try:
        asyncio.run(listener._read_cluster_session("prov-1"))
    except RuntimeError as error:
        assert "not valid JSON" in str(error)
    else:
        raise AssertionError("unparseable output must raise")
