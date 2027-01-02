'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-11-24
Purpose: Run the weixin listener: long-poll WeChat and feed a TopsailAI session.

This process is the single owner of the bot token and of the getupdates cursor.
The weixin tool module talks to it over a local Unix socket, so the tool never
holds the token and two processes never compete for the same cursor.

Inbound flow:
    WeChat -> getupdates long poll -> allowlist filter -> session FIFO -> agent

Outbound flow:
    agent -> im-tool-send tool -> bridge socket -> sendmessage -> WeChat

A tool is a capability the model chooses to call; it cannot wake the agent when
a message arrives. That is why inbound delivery is this separate process.

Session expiry (-14) cannot be repaired without a human scanning a QR code, so
it is surfaced as an operator action instead of an infinite retry loop.
'''

import argparse
import asyncio
import os
import signal
import sys
import time
from collections import OrderedDict, deque

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_DIR = os.path.dirname(_HERE)
for _relative in ("listener", "im_bridge", "endpoints/weixin", "endpoints/agent"):
    _absolute = os.path.join(_PROJECT_DIR, _relative)
    if _absolute not in sys.path:
        sys.path.insert(0, _absolute)

from ac_command import AcCommandService
from agent_status import build_status_report
from agent_status_render import render_status
from bridge_server import BridgeServer, MediaSendResult
from cluster_state_watcher import ClusterStateWatcher
from command_dispatch import CommandDispatcher
from command_errors import CommandError, parse_json_document
from confirmations import ConfirmationStore
from config import ListenerConfig, load_config
from context_store import ContextStore
from host_identity import host_facts, render_who
from host_load import collect_load, render_load
from inbound_validation import (
    REASON_BLOCKED_TEXT,
    is_single_special_character,
    rejection_reason,
    reply_for_reason,
)
from instance_lock import InstanceLock
from agent_endpoint import AgentEndpoint, QueueFull
from user_wechat_endpoint import UserWechatEndpoint
from im_bridge import (
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    DELIVERY_SENT,
    DESTINATION_AGENT,
    DIRECTION_IN,
    DIRECTION_OUT,
    SOURCE_AGENT,
    SOURCE_COMMAND,
    SOURCE_HOOK,
    SOURCE_KIND_AGENT,
    SOURCE_SYSTEM,
    SOURCE_IM_WEB,
    SOURCE_USER_WECHAT,
    BridgeMessage,
    ImBridge,
    is_ambiguous_delivery,
    retryable_for_subkind,
    source_kind_for,
)
from message_index import MessageIndex
from message_store import MessageStore, default_store_url
from progress import ProgressReporter, format_stage
from reply_cache import (
    DIRECTION_WECHAT,
    DIRECTION_WEB,
    ReplyCacheSet,
    deliver_or_cache,
    flush_pending_replies,
)
from rotating_log import RotatingLog
from session_history import SessionHistory
from slash_commands import run_cluster_command
from state import MAX_RECENT_MESSAGES, RecentMessage
from weixin_channel_state import WeixinChannelState
from weixin_channel_policy import WeixinChannelPolicy
from state_hooks import StateHookRunner
from topsailai_cli_agent import CliAgentConfig, TopsailAICliAgent
from user_sessions import UserSessionRegistry, sanitize_session_id, user_workspace
from weixin_adapter import InboundMessage, SessionExpired, WeixinAdapter
from weixin_media import MediaStore

RETRY_MIN_S = 1.0
RETRY_MAX_S = 30.0
QUEUE_RETRY_S = 2.0
# How long the outbound drain worker waits when the queue is empty before it
# checks again. The retry interval after a provably refused send is
# configuration (`TOPSAILAI_IM_OUTBOUND_RETRY_S`), and zero, the default,
# disables the retry so a refused reply is dropped instead of kept queued.
OUTBOUND_POLL_S = 1.0
# Filesystem mtime granularity can be a whole second, so a marker written just
# after this process started may appear slightly older than it. A marker is only
# treated as belonging to an earlier run when it predates this one by more than
# this tolerance, which keeps a legitimate stop from being discarded.
STOP_MARKER_TOLERANCE_S = 2.0


def _now_ms() -> int:
    """Return the current wall-clock time in epoch milliseconds.

    Returns:
        int: Milliseconds since the Unix epoch.
    """
    return int(time.time() * 1000)


def _format_ms(value: int) -> str:
    """Render an epoch-millisecond timestamp for a chat reply.

    Args:
        value (int): Milliseconds since the Unix epoch.

    Returns:
        str: Local time in `YYYY-MM-DDTHH:MM:SS` form.
    """
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(value / 1000))



class Listener:
    """Owns the WeChat connection, the bridge socket and inbound delivery."""

    def __init__(
        self,
        config: ListenerConfig,
        log: RotatingLog,
        supervisor: TopsailAICliAgent | None = None,
    ) -> None:
        """Store configuration and create the shared state.

        Args:
            config (ListenerConfig): Resolved listener configuration.
            log (RotatingLog): Bounded log sink.
            supervisor (TopsailAICliAgent, optional): Injected agent client.
                Any object exposing set_progress, deliver and stop is accepted,
                so tests can substitute a fake without touching the CLI.
        """
        self._config = config
        self._log = log
        # The token store is built before the state so the state can mirror
        # every write into it. It is created here rather than at login because
        # the file is read once, at construction, and a restart must restore
        # the tokens before the first reply is attempted.
        self._context_store = ContextStore(
            path=config.context_tokens_path,
            log=log.write,
            max_entries=config.context_tokens_max,
            enabled=config.context_tokens_enabled,
        )
        self._state = WeixinChannelState(
            _token_store=self._context_store,
            _reply_caches=ReplyCacheSet(
                bounds={
                    DIRECTION_WECHAT: config.failed_reply_max,
                    DIRECTION_WEB: config.web_failed_reply_max,
                },
                dedupe_window_s=config.reply_dedupe_window_s,
                ttl_s=config.failed_reply_ttl_s,
                log=log.write,
            ),
        )
        self._state.restore_context(self._context_store.tokens())
        self._adapter = WeixinAdapter(
            token_path=config.token_path,
            base_url=config.base_url or None,
            media_store=MediaStore(
                directory=config.media_dir,
                cdn_base_url=config.cdn_base_url,
                max_age_s=config.media_max_age_s,
                timeout_s=config.media_timeout_s,
                log=log.write,
                max_bytes=config.media_max_bytes,
                video_max_bytes=config.video_max_bytes,
            ),
            cdn_base_url=config.cdn_base_url,
            media_timeout_s=config.media_timeout_s,
            message_index=MessageIndex(
                path=config.message_index_path,
                log=log.write,
                max_entries=config.message_index_max,
            ),
            log=log.write,
        )
        # The ORM message store: the bus persists every message it carries so an
        # operator can answer, after the fact, where a message came from and
        # where it went. Most paths treat the store as observation, while the
        # mid-turn reply tool explicitly requires a successful write.
        self._message_store = MessageStore(
            url=config.message_store_url or default_store_url(config.state_dir),
            log=log.write,
            retention_days=config.message_retention_days,
        )
        self._bridge_bus = ImBridge(log=log.write, store=self._message_store)
        self._seed_outbound_from_store()
        self._bridge_bus.register(AgentEndpoint(self._enqueue_agent_message))
        self._bridge_bus.register(
            UserWechatEndpoint(
                lambda user_id, text, source=SOURCE_AGENT, row_id=None, marker="", subkind="": (
                    deliver_or_cache(
                        self._state,
                        user_id,
                        text,
                        DIRECTION_WECHAT,
                        source,
                        row_id=row_id,
                        retryable=retryable_for_subkind(subkind),
                        marker=marker,
                    )
                )
            )
        )
        self._bridge = BridgeServer(
            socket_path=config.socket_path,
            state=self._state,
            send_text=self._send_text,
            send_media=self._send_media,
            outbound_media_dirs=config.outbound_media_dirs,
            media_max_bytes=config.media_max_bytes,
            video_max_bytes=config.video_max_bytes,
            inject_inbound=self._inject_inbound,
            inject_btw=self._inject_btw,
            channel_policy=WeixinChannelPolicy(
                self._state,
                config.operator_user,
                connect_enabled=self.connect_enabled,
                configured=self.wechat_configured,
                multi_user=config.multi_user,
            ),
            exclude_session_ids=config.bridge_exclude_session_ids,
            message_bus=self._bridge_bus,
        )
        self._stopped = asyncio.Event()
        # Set only when the exit is an explicit stop. A restart leaves it False
        # so the agent, and the session the operator is talking to, survives.
        self._stop_agent = False
        # The moment this process started. A stop marker written before it
        # belongs to an earlier run and must never stop this run's agent.
        self._started_at = time.time()
        self._progress = ProgressReporter(
            send=self._send_system_text,
            log=log,
            enabled=config.progress_enabled,
            receipt_window_s=config.receipt_window_s,
        )
        # History is created before the agent so the agent can record every
        # launch it adopts. It is kept on the listener as well, because `/sessions`
        # must read the same store the agent writes.
        self._session_history = SessionHistory(
            path=config.session_history_path,
            log=log,
            max_entries=config.session_history_max,
        )
        self._supervisor = supervisor or TopsailAICliAgent(
            CliAgentConfig(
                workspace=config.workspace,
                target_path=config.agent_target_path,
                ready_timeout_s=config.pipe_wait_s,
                command_timeout_s=config.cli_timeout_s,
                restart_backoff_s=config.restart_backoff_s,
                graceful_wait_s=config.graceful_wait_s,
            ),
            log,
            progress=self._report_stage,
            history=self._session_history,
        )
        # Attach the callback after construction so an injected supervisor is
        # reported on exactly like the default one. Without this an injected
        # supervisor keeps progress=None and silently emits nothing.
        self._supervisor.set_progress(self._report_stage)
        # Multi-user mode gives every WeChat user their own agent session. The
        # registry is the single answer to which session serves which user, and
        # the supervisor map holds the clients that were created for them. Both
        # are bounded, because WeChat traffic is unbounded: an unbounded map
        # would grow until the process is killed. Evicting a client is safe
        # because its target record lives on disk, so a re-created client
        # adopts the session it launched.
        self._user_sessions = UserSessionRegistry(config.user_sessions_max)
        self._user_supervisors: OrderedDict = OrderedDict()
        # Reverse index of the registry, so a session id resolves back to the
        # user whose conversation it serves. A worker is started by session id,
        # and it must report to that user's conversation, not to whoever
        # happened to be delivered last.
        self._session_owners: dict = {}
        # One confirmation store per listener process, so a code minted for one
        # conversation can never be confirmed from another.
        self._confirmations = ConfirmationStore(
            ttl_ms=int(config.cluster_confirm_ttl_s * 1000)
        )
        # `/ac` drives one persistent Agent Cluster terminal. The service owns
        # the serialisation lock and the resolved command paths, so the
        # dispatcher only forwards the raw tail and never imports the driver.
        self._ac_service = AcCommandService(
            cli_name=config.ac_cli_name,
            tmux_name=config.ac_tmux_name,
            socket_path=config.ac_socket_path,
            state_path=config.ac_state_path,
            timeout_s=config.ac_timeout_s,
            max_output_chars=config.ac_output_max_chars,
            history_limit=config.ac_history_limit,
            notify=self._report_ac_stage,
            log=log,
        )
        self._dispatcher = CommandDispatcher(
            binary_path=config.cluster_cli_path,
            timeout_s=config.cluster_timeout_s,
            confirmations=self._confirmations,
            status_provider=self._status_text,
            sessions_provider=self._sessions_text,
            who_provider=self._who_text,
            load_provider=self._load_text,
            clear_cache_provider=self._clear_cache_text,
            ttl_s=config.cluster_confirm_ttl_s,
            terminal_provider=self._ac_service.run,
        )
        # The resident session-state watcher. It polls the same public listing
        # the foreground `watch --trigger` command reads and reports a
        # configured transition through this listener's own delivery path, so
        # no second socket, service or systemd unit is introduced. The own
        # session id is resolved at report time, because the CLI-agent layer
        # records it after the listener starts.
        #
        # A reaction script is bound to a transition by the directory it sits
        # in, so adding one is a new file under the hooks root rather than an
        # edit here. The runner is injected, so the watcher stays free of
        # subprocess knowledge and a test can observe the dispatch.
        self._state_hooks = StateHookRunner(
            root=config.watcher_hooks_dir,
            timeout_s=config.watcher_hook_timeout_s,
            budget_s=config.watcher_hook_budget_s,
            enabled=config.watcher_hooks_enabled,
            log=log.write,
        )
        self._watcher = ClusterStateWatcher(
            read_list=self._read_cluster_list,
            deliver=self._deliver_cluster_report,
            transitions=config.watcher_transitions,
            interval_s=config.watcher_interval_s,
            state_path=config.watcher_state_path,
            log=log.write,
            run_hooks=self._state_hooks.run,
            recheck_delay_s=config.watcher_recheck_delay_s,
            read_session=self._read_cluster_session,
        )
        # The single-user queue. It stays the queue of the shared supervisor, so
        # every existing path and test keeps its meaning. Multi-user sessions
        # get their own queue, event and worker, created on first enqueue, so
        # one user's slow turn never blocks another user's message.
        self._pending = deque()
        self._pending_event = asyncio.Event()
        self._session_queues: dict = {}
        self._session_events: dict = {}
        self._session_workers: dict = {}
        self._queue_max = config.queue_max
        self._worker = None
        self._outbound_worker = None
        self._delivering_user = ""

    async def _status_text(self) -> str:
        """Render the state of the agent this listener itself launched.

        The session comes from the bridge's own record, which `MEMORY.md` makes
        the exclusive lifecycle authority, so `/status` never describes a
        session this bridge did not launch. A failed or malformed observation is
        reported as unknown, never as absent, because a failed query is not
        evidence that no agent is running.

        The listing is the only liveness authority, so the second observation is
        made only after the listing has already proved absence. A stopped
        session has no listing row at all, and its persisted counters survive
        only in `session info`, so that call enriches the absent answer without
        ever deciding it.

        Returns:
            str: The `/status` reply text.
        """
        if self._config.multi_user:
            return self._multi_user_status_text()
        items, session_id, detail = await self._supervisor.observe_status()
        report = build_status_report(items, session_id, _now_ms(), detail=detail)
        if report.is_absent:
            document, detail_error = await self._supervisor.observe_session_detail(
                session_id
            )
            report = build_status_report(
                items,
                session_id,
                _now_ms(),
                detail_document=document,
                detail_error=detail_error,
            )
        return render_status(report)

    def _multi_user_status_text(self) -> str:
        """Render the multi-user session registry for `/status`.

        Multi-user mode has no single session to describe, so the answer is the
        registry itself: how many users are recorded and which session serves
        each. The map is bounded, so the listing is bounded too.

        Returns:
            str: The `/status` reply text for multi-user mode.
        """
        sessions = self._user_sessions.snapshot()
        if not sessions:
            return "Multi-user mode is on; no user session has been created yet."
        lines = [f"Multi-user sessions ({len(sessions)}):"]
        for user_id, session_id in sessions.items():
            lines.append(f"- {user_id} -> {session_id}")
        return "\n".join(lines)

    async def _sessions_text(self) -> str:
        """Render the recent sessions this bridge launched.

        The history is the bridge's own record, so `/sessions` never claims a
        session this bridge did not launch. It survives the deletion of
        `agent.target.json`, which is why the operator can still see a session
        after it has stopped.

        Returns:
            str: The `/sessions` reply text.
        """
        records = self._session_history.records()
        if not records:
            return "No agent session has been launched by this bridge yet."
        lines = [f"Recent agent sessions ({len(records)}):"]
        for index, record in enumerate(records, start=1):
            parts = [f"{index}. {record.session_id}"]
            if record.session_name:
                parts.append(f"name={record.session_name}")
            if record.pid is not None:
                parts.append(f"pid={record.pid}")
            if record.recorded_at_ms:
                parts.append(f"at={_format_ms(record.recorded_at_ms)}")
            lines.append(" ".join(parts))
        return "\n".join(lines)

    async def _who_text(self) -> str:
        """Render which machine this bridge runs on and which role it holds.

        The role is read from the failover component's own configuration, so
        this bridge never keeps a second answer to which host serves WeChat.
        A missing or unreadable file is reported as not reported, never as the
        primary role.

        Returns:
            str: The `/who` reply text.
        """
        facts = host_facts(self._config.failover_env_path)
        return render_who(facts)

    async def _load_text(self) -> str:
        """Render the load of the machine this bridge runs on.

        The probe is bounded by the configured budget, so a stalled kernel read
        cannot hold the conversation. A reading the kernel did not report is
        named in the reply, never rendered as zero.

        Returns:
            str: The `/load` reply text.
        """
        facts = collect_load(self._config.load_timeout_s)
        return render_load(facts)

    async def _clear_cache_text(self) -> str:
        """Clear the cached replies that failed to reach the user's WeChat.

        Only the WeChat queue is cleared. The im_web queue is a separate
        delivery direction and the web page reads everything at once, so its
        queue is left untouched.

        Returns:
            str: The `/clearcache` reply text.
        """
        cleared = self._state.clear_failed_replies(DIRECTION_WECHAT)
        noun = "reply" if cleared == 1 else "replies"
        self._log.write(f"operator cleared {cleared} cached WeChat {noun}")
        if not cleared:
            return (
                "No cached WeChat reply to clear. "
                "The im_web queue was not touched."
            )
        return (
            f"Cleared {cleared} cached WeChat {noun}. "
            "The im_web queue was not touched."
        )

    def _report_stage(self, event: str, detail: str = "") -> None:
        """Queue one supervisor stage for the conversation being served.

        The supervisor reports stages synchronously from inside delivery, so
        this only enqueues text; the reporter's own task performs the network
        call. That keeps the poll loop and the delivery worker off the WeChat
        request path.

        Args:
            event (str): The stage name emitted by the supervisor.
            detail (str): Optional reason, pid, or byte count.
        """
        user_id = self._delivering_user
        if not user_id:
            return
        self._progress.notify(user_id, format_stage(event, detail))

    def _supervisor_for(self, user_id: str):
        """Return the agent client that serves one WeChat user.

        In single-user mode every user shares the one supervisor this listener
        was built with, so the behaviour is unchanged. In multi-user mode the
        first contact from a user creates a client whose session id is derived
        from that user id, so the reply hook can name the session that produced
        an answer and the bridge can route it back to that user.

        Args:
            user_id (str): The WeChat user id.

        Returns:
            The supervisor serving this user.
        """
        if not self._config.multi_user or not user_id:
            return self._supervisor
        existing = self._user_supervisors.get(user_id)
        if existing is not None:
            self._user_supervisors.move_to_end(user_id)
            return existing
        supervisor = self._build_user_supervisor(user_id)
        self._user_supervisors[user_id] = supervisor
        while len(self._user_supervisors) > self._config.user_sessions_max:
            self._user_supervisors.popitem(last=False)
        return supervisor

    def _build_user_supervisor(self, user_id: str):
        """Create the agent client for one user in multi-user mode.

        The session id is derived deterministically from the user id, so a
        restart resolves the same user to the same session and adopts the
        session it launched. The target record is per session, because one
        shared record would let two users overwrite each other's process.

        Args:
            user_id (str): The WeChat user id.

        Returns:
            TopsailAICliAgent: The client that owns this user's session.
        """
        session_id = sanitize_session_id(user_id)
        self._user_sessions.register(user_id, session_id)
        self._session_owners[session_id] = user_id
        workspace = (
            user_workspace(self._config.workspace, user_id)
            if self._config.per_user_workspace
            else self._config.workspace
        )
        if self._config.per_user_workspace:
            # The CLI refuses a folder that does not exist, so the folder is
            # created before the first launch. A failure here is logged and the
            # launch reports its own refusal, instead of crashing the listener.
            try:
                os.makedirs(workspace, exist_ok=True)
            except OSError as error:
                self._log.write(
                    f"multi-user: could not create workspace {workspace}: {error}"
                )
        target_path = os.path.join(
            self._config.state_dir, f"agent.target.{session_id}.json"
        )
        supervisor = TopsailAICliAgent(
            CliAgentConfig(
                workspace=workspace,
                target_path=target_path,
                ready_timeout_s=self._config.pipe_wait_s,
                command_timeout_s=self._config.cli_timeout_s,
                restart_backoff_s=self._config.restart_backoff_s,
                graceful_wait_s=self._config.graceful_wait_s,
                session_id=session_id,
            ),
            self._log,
            progress=self._stage_reporter(user_id),
            history=self._session_history,
        )
        self._log.write(
            f"multi-user: user {user_id} mapped to session {session_id} "
            f"workspace={workspace}"
        )
        return supervisor

    def _supervisor_for_session(self, session_id: str):
        """Return the agent client that serves one session id.

        A session worker is started by session id, so it resolves its client
        through the reverse index instead of guessing from delivery state.

        Args:
            session_id (str): The session id whose client is wanted.

        Returns:
            The supervisor serving this session, or the shared one when the
                session id is unknown.
        """
        user_id = self._session_owners.get(session_id, "")
        if not user_id:
            return self._supervisor
        return self._supervisor_for(user_id)

    def _stage_reporter(self, user_id: str):
        """Return a progress callback bound to one user's conversation.

        Two users' workers interleave, so a stage must name its own recipient
        instead of reading the shared delivery state.

        Args:
            user_id (str): The WeChat user id that owns the session.

        Returns:
            Callable: The progress callback for that session.
        """

        def report(event: str, detail: str = "") -> None:
            """Queue one stage for the bound conversation."""
            self._progress.notify(user_id, format_stage(event, detail))

        return report

    def _report_ac_stage(self, sender: str, event: str, detail: str = "") -> None:
        """Queue one `/ac` stage for the conversation that sent the command.

        `/ac` is handled in the poll loop, where `_delivering_user` is empty, so
        the sender is passed explicitly instead of read from delivery state.
        Like every other status line this only enqueues text, keeping the WeChat
        request off the poll loop.

        Args:
            sender (str): The WeChat user id that sent the command.
            event (str): The stage name emitted by the terminal service.
            detail (str): Optional reason or identifier.
        """
        if not sender:
            return
        self._progress.notify(sender, format_stage(event, detail))

    async def run(self) -> None:
        """Take the instance lock, claim the socket, then log in and poll.

        The lock is taken first because the socket file alone cannot prove that
        no listener is running: a socket can be unlinked while its owner keeps
        polling, so a second instance would bind a fresh socket and both would
        compete for the same getupdates cursor.

        The connect marker is read here and only here. A listener that must not
        talk to WeChat still serves the bridge socket, the inbound intake and the
        agent delivery, so the agent-facing half keeps working while the
        WeChat-facing half stays closed.
        """
        lock = InstanceLock(self._config.lock_path)
        lock.acquire()
        self._log.write(f"instance lock held on {lock.path}")

        try:
            await self._bridge.start()
            self._log.write(f"bridge listening on {self._config.socket_path}")
            self._progress.start()
            # The switch is honoured here: a disabled watcher must not poll at
            # all, because a poll that still runs would report transitions the
            # operator asked not to receive.
            if self._config.watcher_enabled:
                self._watcher.start()
            else:
                self._log.write("cluster state watcher disabled by configuration")
            self._worker = asyncio.create_task(self._deliver_forever())
            self._outbound_worker = asyncio.create_task(
                self._drain_outbound_forever()
            )
            try:
                if self.connect_enabled():
                    await self._login()
                    await self._poll_forever()
                else:
                    await self._stay_disconnected()
            finally:
                await self._stop_worker()
                await self._watcher.stop()
                await self._progress.stop()
                await self._bridge.stop()
                self._release_agent()
                store = getattr(self, "_message_store", None)
                if store is not None:
                    store.close()
        finally:
            lock.release()
            self._log.write("listener stopped")

    def connect_enabled(self) -> bool:
        """Report whether this run may talk to external WeChat.

        The marker is a file, not a mode: its presence means "do not connect"
        and its absence means "connect". The switch turns the whole check off,
        so a deployment that never uses the marker keeps its current behaviour.

        A marker that cannot be read is reported and treated as "connect". A
        broken file must not silently disable the bot, and the operator can see
        the reason in the log.

        Returns:
            bool: True when this run may log in and poll WeChat.
        """
        if not self._config.connect_marker_enabled:
            return True
        path = self._config.resolved_connect_marker_path
        try:
            os.stat(path)
        except FileNotFoundError:
            return True
        except OSError as error:
            self._log.write(
                f"could not read connect marker {path}: {error}; connecting anyway"
            )
            return True
        return False

    def wechat_configured(self) -> bool:
        """Report whether WeChat credentials exist for this deployment.

        A deployment with no credentials file has never been configured for
        WeChat, so the bridge must not attempt a WeChat delivery. A file that
        exists but cannot be read is reported and treated as configured: a
        broken file must not silently disable the bot, and the operator can
        see the reason in the log.

        Returns:
            bool: True when a credentials file is present.
        """
        path = self._config.token_path
        try:
            os.stat(path)
        except FileNotFoundError:
            return False
        except OSError as error:
            self._log.write(
                f"could not read credentials file {path}: {error}; treating WeChat as configured"
            )
            return True
        return True

    async def _stay_disconnected(self) -> None:
        """Serve the agent-facing half while the WeChat connection stays closed.

        The bridge socket, the inbound intake and the agent delivery are already
        running, so this only waits for a stop request. Logging in or polling
        here would evict the primary session and start a second poller, which is
        exactly what the marker exists to prevent.
        """
        self._log.write(
            f"connect marker {self._config.resolved_connect_marker_path} is present; "
            "not logging in and not polling WeChat"
        )
        await self._stopped.wait()

    async def _stop_worker(self) -> None:
        """Cancel the delivery workers and wait for them to finish.

        The single-user worker and every per-session worker are cancelled
        together, so a shutdown never leaves a session worker running after the
        listener has stopped.
        """
        workers = []
        if self._worker is not None:
            workers.append(self._worker)
            self._worker = None
        if self._outbound_worker is not None:
            workers.append(self._outbound_worker)
            self._outbound_worker = None
        workers.extend(self._session_workers.values())
        self._session_workers.clear()
        for worker in workers:
            worker.cancel()
        for worker in workers:
            try:
                await worker
            except asyncio.CancelledError:
                pass

    async def _deliver_forever(self) -> None:
        """Deliver the shared queue one message at a time, in arrival order.

        A single worker serialises delivery, so two messages never interleave on
        the same FIFO. A deque is used instead of asyncio.Queue because a
        deferred message must go back to the FRONT: appending it to the end
        would let a newer message overtake it and reorder the conversation.

        Each queued item carries the conversation that sent it, so every stage
        the supervisor reports can be echoed back to the right person.
        """
        await self._deliver_queue(
            self._pending, self._pending_event, self._supervisor, ""
        )

    async def _deliver_session_forever(self, session_id: str) -> None:
        """Deliver one user's queue with that user's own supervisor.

        Multi-user mode gives every session its own worker, so one user's slow
        turn never blocks another user's message. The queue and event are the
        session's own, and the supervisor is resolved from the session id, so
        the worker never touches another user's agent.

        Args:
            session_id (str): The session id whose queue this worker drains.
        """
        queue = self._session_queues.get(session_id)
        event = self._session_events.get(session_id)
        if queue is None or event is None:
            return
        await self._deliver_queue(
            queue, event, self._supervisor_for_session(session_id), session_id
        )

    async def _deliver_queue(
        self, queue: deque, event: asyncio.Event, supervisor, session_id: str
    ) -> None:
        """Deliver one queue one message at a time, in arrival order.

        The single-user path and every per-session path share this loop, so the
        deferral rule, the error reporting and the ordering guarantee exist
        once. The shared delivery state is written only for the single-user
        path, because two session workers interleave and a shared field would
        let one user's stage reach another user's conversation.

        Args:
            queue (deque): The queue to drain.
            event (asyncio.Event): The event set when the queue gains an item.
            supervisor: The agent client that serves this queue.
            session_id (str): The session this queue belongs to, or an empty
                string for the shared single-user queue.
        """
        while not self._stopped.is_set():
            if not queue:
                event.clear()
                try:
                    await asyncio.wait_for(event.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                continue

            user_id, text = queue.popleft()
            if not session_id:
                self._delivering_user = user_id
            delivered = False
            try:
                delivered = await supervisor.deliver(text)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._log.write(
                    f"delivery raised {type(error).__name__}: {error}"
                )
                self._progress.notify(
                    user_id, format_stage("deliver_failed", f"{type(error).__name__}: {error}")
                )
            finally:
                if not session_id:
                    self._delivering_user = ""

            if delivered:
                continue

            self._state.set_error("message queued; agent not ready")
            self._log.write(
                f"delivery deferred; {len(queue)} message(s) still queued"
            )
            await self._sleep(QUEUE_RETRY_S)
            if self._stopped.is_set():
                return
            # Retry the same message before any newer one, so order is kept.
            queue.appendleft((user_id, text))
            event.set()

    async def _drain_outbound_forever(self) -> None:
        """Drain the WeChat outbound queue, retrying a refused send later.

        The bridge and the listener only enqueue; this worker owns the send.
        It wakes when an entry is enqueued and otherwise polls, so an entry
        that could not be sent yet is retried without waiting for a new reply.
        A provably refused send keeps its entry queued and stops the pass when
        the configured retry interval is positive, so the remaining entries
        keep their order and the retry waits that interval before the next
        pass. When the interval is zero, the default, the retry is disabled: a
        refused reply is dropped instead of being kept queued forever, and the
        worker only paces itself at the poll interval.

        When the flush-on-inbound switch is on, the operator's own message is
        the retry signal instead of a timer: a provably refused reply stays
        queued and stops the pass, and the worker then waits for the next wake
        (an inbound message or a new enqueue) rather than polling. The pass is
        still bounded by the queue bound, so one wake can never send more than
        the queue holds.
        """
        cache = self._state.reply_cache(DIRECTION_WECHAT)
        event = self._state.outbound_event()
        retry_s = self._config.outbound_retry_s
        flush_on_inbound = self._config.outbound_flush_on_inbound
        while not self._stopped.is_set():
            event.clear()
            if cache.count() == 0:
                try:
                    await asyncio.wait_for(event.wait(), timeout=OUTBOUND_POLL_S)
                except asyncio.TimeoutError:
                    pass
                continue
            delivered = await flush_pending_replies(
                cache,
                self._drain_send,
                lambda user_id: bool(self._state.context_token_for(user_id)),
                on_error=self._record_outbound_error,
                retry=flush_on_inbound or retry_s > 0,
            )
            if delivered == 0 and cache.count() > 0:
                if flush_on_inbound and retry_s == 0:
                    # The retry is driven by the next inbound message, so the
                    # worker waits for that wake instead of polling on a timer.
                    await event.wait()
                    continue
                await self._sleep(retry_s if retry_s > 0 else OUTBOUND_POLL_S)

    def _record_outbound_error(self, reason: str) -> None:
        """Record a refused outbound send so the stall is visible.

        A provably refused send keeps its entry queued while the configured
        retry interval is positive, so the queue stops draining until the
        platform accepts it again; when the interval is zero the entry is
        dropped instead. Recording the cause on the state and the log keeps
        either outcome diagnosable instead of silent.

        Args:
            reason (str): A short, operator-readable cause.
        """
        self._state.set_error(reason)
        self._log.write(reason)

    def _wake_outbound_flush(self) -> None:
        """Wake the outbound drain worker after an inbound message.

        The operator's own message is the signal that the conversation is
        reachable again, so a reply the platform refused earlier is retried
        then instead of on a timer. Only the wake is issued here: the drain
        worker owns the send, so inbound handling never blocks on a send, and
        the pass is bounded by the queue bound. An empty queue or a disabled
        switch costs nothing.
        """
        if not self._config.outbound_flush_on_inbound:
            return
        cache = self._state.reply_cache(DIRECTION_WECHAT)
        if cache.count() == 0:
            return
        self._state.wake_outbound()

    async def _drain_send(
        self,
        user_id: str,
        text: str,
        source: str = SOURCE_AGENT,
        row_id: int | None = None,
        marker: str = "",
    ) -> None:
        """Send one queued entry through the path that owns its record.

        An entry enqueued by the bridge already has a persisted row, so it is
        sent through the bridge path that reuses that row instead of writing a
        second record. Every other entry records its own outbound message.

        Args:
            user_id (str): The WeChat user the reply is addressed to.
            text (str): The reply text.
            source (str): The provenance the entry was enqueued with.
            row_id (int | None): The bridge row written before delivery, or
                None when the entry has no persisted row.
            marker (str): The business side's own label the entry was enqueued
                with, forwarded so the record keeps it.
        """
        if row_id is None:
            await self._send_text(user_id, text, source=source, marker=marker)
            return
        await self._send_bridge_text(
            user_id, text, source=source, row_id=row_id, marker=marker
        )

    async def _login(self) -> None:
        """Log in by QR scan or a stored token, and record the outcome."""
        try:
            credentials = await self._adapter.login()
        except Exception as error:
            self._state.set_logged_out(f"login failed: {error}")
            self._log.write(f"login failed: {type(error).__name__}: {error}")
            raise

        self._state.set_logged_in(credentials.account_id)
        self._log.write(
            f"logged in as {credentials.account_id} (user {credentials.user_id})"
        )

    async def _poll_forever(self) -> None:
        """Long-poll WeChat, delivering each accepted message to the session."""
        cursor = ""
        delay = RETRY_MIN_S

        while not self._stopped.is_set():
            try:
                result = await self._adapter.poll(cursor)
            except SessionExpired as error:
                await self._handle_session_expired(error)
                cursor = ""
                delay = RETRY_MIN_S
                continue
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._state.set_error(f"poll failed: {type(error).__name__}: {error}")
                self._log.write(f"poll failed: {type(error).__name__}: {error}")
                await self._sleep(delay)
                delay = min(delay * 2, RETRY_MAX_S)
                continue

            cursor = result.cursor
            delay = RETRY_MIN_S

            for message in result.messages:
                try:
                    await self._handle_inbound(message)
                except Exception as error:
                    self._state.set_error(
                        f"inbound handling failed: {type(error).__name__}: {error}"
                    )
                    self._log.write(
                        f"inbound handling failed for {message.user_id}: "
                        f"{type(error).__name__}: {error}"
                    )

    async def _handle_session_expired(self, error: Exception) -> None:
        """Record an expired session and wait for a human to scan a QR code.

        The token cannot be refreshed programmatically, so retrying in a tight
        loop would only burn CPU and hammer the server. The listener clears the
        dead token, reports the condition, and waits for a restart after the
        operator completes a fresh QR login.

        Args:
            error (Exception): The expiry error reported by the adapter.
        """
        self._state.set_logged_out("session expired; a fresh QR login is required")
        self._log.write(f"session expired: {error}")
        try:
            await self._adapter.clear_credentials()
        except Exception as clear_error:
            self._log.write(f"could not clear expired token: {clear_error}")

        self._log.write(
            "waiting for operator action: restart the listener to scan a new QR code"
        )
        await self._sleep(RETRY_MAX_S)

    async def _inject_inbound(
        self, user_id: str, text: str, kind: str, source: str = "", marker: str = ""
    ) -> dict:
        """Feed one synthetic message through the normal inbound intake.

        A local producer such as a scheduled task needs to reach the agent the
        way the operator does, but it has no WeChat conversation to poll. This
        method builds the same `InboundMessage` the adapter would produce and
        hands it to `_handle_inbound`, so the message passes the identical
        allowlist, command dispatch, short-message guard and queue checks. The
        only difference from a real message is the empty context token: a
        synthetic message carries no token of its own, so it never overwrites the
        token cached from the operator's last real message. That is what lets an
        answer still reach WeChat when the operator has messaged the bot recently,
        and it is why an injected message alone cannot create a new conversation.

        Args:
            user_id (str): The WeChat user id the message is attributed to.
            text (str): The message text.
            kind (str): The message kind, for example "text".
            source (str): The endpoint that produced the message. Empty means
                the caller named none, so the record is attributed to the
                delivering endpoint (`hook`).
            marker (str): The business side's own label, carried verbatim onto
                the record and never interpreted here.

        Returns:
            dict: The intake outcome: `accepted`, plus the `reason` and `detail`
                of a refusal.
        """
        message = InboundMessage(
            user_id=user_id,
            text=text,
            kind=kind,
            timestamp_ms=_now_ms(),
            context_token="",
            source=source or SOURCE_HOOK,
            marker=marker,
        )
        self._log.write(f"injecting synthetic inbound message from {user_id}")
        return await self._handle_inbound(message)

    async def _inject_btw(self, text: str, sender_session_id: str | None = None) -> bool:
        """Queue one message into the running agent's injection queue.

        This is the non-launching counterpart of `_inject_inbound`. The inbound
        path feeds the listener's intake, which starts an agent when none is
        running, because an inbound message must reach the operator's agent even
        after it has exited. A side injection has the opposite contract: its
        whole purpose is to feed a process that already exists, so this method
        delegates to the CLI agent's non-launching delivery and reports a
        refusal when no live process is recorded.

        The target resolution, the launch decision and the `runtime btw`
        invocation all stay in the CLI-agent layer that owns them. This method
        only adapts the bridge callback signature to the agent method.

        Args:
            text (str): The message text to inject.
            sender_session_id (str | None): The session id of the agent that
                produced this injection request. Passed to the CLI-agent layer
                so it can compare sender vs target and reject a self-to-self
                injection automatically.

        Returns:
            bool: True only when the CLI confirms the message was queued.
        """
        self._log.write("injecting btw message into the running agent")
        return await self._supervisor.deliver_btw(text, sender_session_id)

    async def _read_cluster_list(self) -> list:
        """Read the Agent Cluster session listing for the watcher.

        The listing is a projection of what the Endpoint last collected, so a
        failed query is reported as an empty list plus a log line rather than an
        exception: the watcher keeps its baseline on an empty listing, so one
        failed poll cannot turn into a burst of false transitions.

        Returns:
            list: The session rows, or an empty list when the query failed.
        """
        result = await asyncio.to_thread(
            run_cluster_command,
            ["list", "--json"],
            self._config.cluster_cli_path,
            self._config.cluster_timeout_s,
            self._config.ac_output_max_chars,
            False,
        )
        if not result.ok:
            self._log.write(f"cluster listing query failed: {result.error}")
            return []
        try:
            document = parse_json_document(result.output)
        except CommandError as error:
            self._log.write(f"cluster listing is not valid JSON: {error}")
            return []
        if not isinstance(document, list):
            self._log.write("cluster listing is not a list of sessions")
            return []
        return [row for row in document if isinstance(row, dict)]

    async def _read_cluster_session(self, session_id: str) -> dict | None:
        """Read one session for the watcher's `waiting_input` confirmation.

        The confirmation asks about one session, so it uses the cluster's
        single-session query instead of re-reading the whole listing: a listing
        costs every endpoint's inventory for a question about one session.

        A session the cluster no longer reports is a confirmed absence, so it
        returns None and the watcher drops the report. Any other failure raises,
        because the watcher must not read a failed query as "the session left
        `waiting_input`".

        Args:
            session_id (str): The session identifier the report is about.

        Returns:
            dict | None: The session row, or None when the cluster confirmed
                that no endpoint reports the session.

        Raises:
            RuntimeError: When the query failed or its answer was not a session.
        """
        result = await asyncio.to_thread(
            run_cluster_command,
            ["info", session_id, "--json"],
            self._config.cluster_cli_path,
            self._config.cluster_timeout_s,
            self._config.ac_output_max_chars,
            False,
        )
        if not result.ok:
            if result.exit_code == 2 and "was not found on any endpoint" in result.error:
                return None
            raise RuntimeError(f"cluster session query failed: {result.error}")
        try:
            document = parse_json_document(result.output)
        except CommandError as error:
            raise RuntimeError(f"cluster session answer is not valid JSON: {error}") from error
        if not isinstance(document, dict):
            raise RuntimeError("cluster session answer is not a session document")
        session = document.get("session")
        if not isinstance(session, dict):
            raise RuntimeError("cluster session answer carries no session record")
        return session

    async def _deliver_cluster_report(self, text: str) -> bool:
        """Deliver one watcher report through the listener's own delivery path.

        The report is injected into the session this listener serves, which is
        the same non-launching `runtime btw` path the bridge uses. The own
        session id is recorded on the watcher so a report about that session is
        skipped before it reaches the delivery path, which would reject it.

        Args:
            text (str): The report text.

        Returns:
            bool: True only when a live process received the report.
        """
        self._watcher.own_session_id = self._supervisor.latest_session_id
        return await self._inject_btw(text)

    async def _handle_inbound(self, message: InboundMessage) -> dict:
        """Filter, record and enqueue one inbound message.

        The message is queued rather than written here, so the poll loop never
        blocks on an agent that is starting or busy, and a message that arrives
        during an agent restart is not lost.

        The conversation is acknowledged immediately, before any agent work
        starts, so the operator knows the message arrived even when the agent
        takes a long time to answer.

        The outcome is returned so a caller that injected the message can tell
        the operator what the intake decided. A gate that drops the message
        would otherwise look like success to the producer, because the message
        never reaches the agent and nothing else reports it.

        Args:
            message (InboundMessage): The normalised inbound message.

        Returns:
            dict: `accepted` plus the `reason` and `detail` of a refusal, or an
                empty reason when the message was queued for the agent.
        """
        if not self._is_allowed(message.user_id):
            self._log.write(f"dropped message from non-allowlisted user {message.user_id}")
            self._progress.notify(message.user_id, format_stage("rejected"))
            return {
                "accepted": False,
                "reason": "not-allowlisted",
                "detail": "the sender is not on the allowlist",
            }

        # A lone punctuation or symbol is an accidental keystroke, not a command.
        # This check must precede dispatch so a stray `、` is silently ignored
        # instead of answered as a malformed command. A lone `/` is excluded by
        # the predicate, because the dispatcher owns the command prefix and
        # answers a bare `/` with its own error. The allowlist still runs first
        # so a stranger cannot use the classification as an account-discovery
        # signal.
        if self._config.short_message_guard and is_single_special_character(
            message.text, message.kind
        ):
            self._log.write(
                f"ignored single special character from {message.user_id}: "
                f"length={len(message.text.strip())} kind={message.kind}"
            )
            return {
                "accepted": False,
                "reason": "single-special-character",
                "detail": "a lone punctuation mark is not a message",
            }

        # The context token is cached before dispatch because a command reply is
        # sent over the same conversation and needs it.
        self._state.remember_context(message.user_id, message.context_token)
        # The operator's own message is the signal that the conversation is
        # reachable again, so a reply the platform refused earlier is retried
        # now instead of on a timer. The wake only sets an event: the drain
        # worker owns the send, so inbound handling never blocks on it, and an
        # empty queue costs nothing.
        self._wake_outbound_flush()

        # Dispatch sits after the allowlist check and before agent delivery. The
        # order is a security property: if it ran first, any stranger who found
        # the bot could run `/stop` against a live session.
        reply = await self._dispatcher.handle(
            message.user_id, message.text, _now_ms()
        )
        if reply is not None:
            await self._answer_command(message, reply)
            return {"accepted": True, "reason": "", "detail": ""}

        # A remaining message that is only one character or one word is almost
        # always an accidental send, and a configured text such as `cd` is a shell
        # command typed into the wrong window. Both are refused here instead of
        # costing a full agent turn. This check follows dispatch so real commands
        # and a pending confirmation code keep their existing behavior. It also
        # follows the allowlist, so a stranger never receives a refusal reply.
        if self._config.short_message_guard:
            reason = rejection_reason(
                message.text, message.kind, self._config.blocked_texts
            )
            if reason is not None:
                await self._reject_message(message, reason)
                return {
                    "accepted": False,
                    "reason": reason,
                    "detail": reply_for_reason(
                        reason,
                        self._config.short_message_reply,
                        self._config.blocked_text_reply,
                    ),
                }

        # In multi-user mode the message carries the session that serves this
        # user, so the queue, the pending-reply slot and the reply hook all
        # address the same conversation. Single-user mode leaves it empty, so
        # the stored record and every existing path stay byte-identical. The
        # session is resolved before the in-memory record is kept, so the
        # session filter can select this message too.
        session_id = self._session_for_user(message.user_id)
        record = self._state.add_recent(
            RecentMessage(
                user_id=message.user_id,
                text=message.text,
                kind=message.kind,
                timestamp_ms=message.timestamp_ms,
                source=message.source or SOURCE_USER_WECHAT,
                session_id=session_id,
                marker=message.marker,
            )
        )

        # The message is handed to the bus rather than appended to the queue
        # here: the bus owns the routing decision, and the agent endpoint owns
        # the queue. A message that names no destination goes to the agent,
        # which is the default and keeps every existing caller working.
        result = await self._bridge_bus.dispatch(
            BridgeMessage(
                source=message.source or SOURCE_USER_WECHAT,
                text=message.text,
                user_id=message.user_id,
                kind=message.kind,
                timestamp_ms=message.timestamp_ms,
                destination=DESTINATION_AGENT,
                direction=DIRECTION_IN,
                session_id=session_id,
                marker=message.marker,
            )
        )
        # The bus persists the message before delivery, so the record kept for
        # the recent read names the same row once the dispatch returns. A bus
        # without a store leaves the record with no id, which is what the read
        # reports as an absent key rather than a zero.
        record.id = result.row_id or 0
        # A refused endpoint, such as a full delivery queue, drops the message
        # after the record was kept. The outcome is reported to the producer so
        # a dropped message never looks accepted, and the record carries the
        # failed delivery the persisted row already has.
        if result.failed:
            record.delivery = DELIVERY_FAILED
            detail = "; ".join(
                f"{name}: {reason}" for name, reason in result.failed.items()
            )
            return {
                "accepted": False,
                "reason": "queue-full" if "QueueFull" in detail else "delivery-failed",
                "detail": detail,
            }
        return {"accepted": True, "reason": "", "detail": ""}

    def _session_for_user(self, user_id: str) -> str:
        """Return the session id that serves one user, or an empty string.

        The session id is resolved before the message is dispatched, so the
        queue, the pending-reply slot and the reply hook all name the same
        session. Single-user mode returns an empty string, which keeps the
        stored record and every existing path unchanged.

        Args:
            user_id (str): The WeChat user id.

        Returns:
            str: The session id, or an empty string in single-user mode.
        """
        if not self._config.multi_user or not user_id:
            return ""
        session_id = self._user_sessions.session_for(user_id)
        if session_id:
            return session_id
        # First contact: create the client now, so the session id is recorded
        # before the message reaches the queue.
        self._supervisor_for(user_id)
        return self._user_sessions.session_for(user_id)

    def _known_session(self, user_id: str) -> str:
        """Return the session already recorded for one user, without creating one.

        An outbound record is written for a conversation that already exists, so
        it must not launch a session of its own. Single-user mode and an unknown
        user both return an empty string, which keeps the record unchanged.

        Args:
            user_id (str): The WeChat user id.

        Returns:
            str: The recorded session id, or an empty string.
        """
        if not self._config.multi_user or not user_id:
            return ""
        return self._user_sessions.session_for(user_id)

    def _enqueue_agent_message(
        self, user_id: str, text: str, session_id: str = ""
    ) -> None:
        """Queue one message for the agent, refusing when the queue is full.

        The agent endpoint calls this, so the queue stays owned by the listener
        while the bus owns the routing decision. In multi-user mode the message
        goes to the queue of the session that serves this user, so one user's
        slow turn never blocks another user's message.

        Args:
            user_id (str): The WeChat user the message is attributed to.
            text (str): The message text.
            session_id (str): The session that serves this user, or an empty
                string for the shared single-user queue.

        Raises:
            QueueFull: When the delivery queue is already at its bound.
        """
        queue, event = self._queue_for(user_id, session_id)
        if len(queue) >= self._queue_max:
            self._state.set_error("delivery queue full; message dropped")
            self._log.write(
                f"delivery queue full ({self._queue_max}); "
                f"message from {user_id} dropped"
            )
            self._progress.notify(user_id, format_stage("queue_full"))
            raise QueueFull(f"delivery queue full ({self._queue_max})")
        queue.append((user_id, text))
        event.set()
        self._state.mark_pending_reply(user_id, session_id)
        self._log.write(
            f"queued message from {user_id}; {len(queue)} pending"
        )
        self._progress.notify(user_id, format_stage("received"))

    def _queue_for(self, user_id: str, session_id: str):
        """Return the queue and event that serve one message.

        The shared queue is used in single-user mode and whenever the message
        names no session, so every existing path keeps its meaning. A session
        queue is created on first use together with its worker, so a session
        that never receives a message costs nothing.

        Args:
            user_id (str): The WeChat user the message is attributed to.
            session_id (str): The session that serves this user.

        Returns:
            tuple: The deque and the asyncio.Event of that queue.
        """
        if not self._config.multi_user or not session_id:
            return self._pending, self._pending_event
        queue = self._session_queues.get(session_id)
        event = self._session_events.get(session_id)
        if queue is None or event is None:
            queue = deque()
            event = asyncio.Event()
            self._session_queues[session_id] = queue
            self._session_events[session_id] = event
        if session_id not in self._session_workers:
            self._session_workers[session_id] = asyncio.create_task(
                self._deliver_session_forever(session_id)
            )
        return queue, event

    async def _answer_command(self, message: InboundMessage, reply: str) -> None:
        """Send a command reply and keep it out of the agent path.

        A handled command has no agent turn, so it must not leave a pending
        reply marker behind: that marker exists to route the agent's final
        answer, and a stale one would misroute the next answer. It also emits no
        progress notice, because the command result is the answer.

        Args:
            message (InboundMessage): The inbound message that carried the command.
            reply (str): The reply text produced by the dispatcher.
        """
        record = self._state.add_recent(
            RecentMessage(
                user_id=message.user_id,
                text=message.text,
                kind=message.kind,
                timestamp_ms=message.timestamp_ms,
                source=message.source or SOURCE_USER_WECHAT,
                session_id=self._known_session(message.user_id),
            )
        )
        # A command never reaches the bus, so the row is written here and the
        # record names it, the same way the dispatched path does.
        record.id = self._record_inbound(message) or 0
        self._log.write(
            f"answered command from {message.user_id}: {message.text.split()[0]}"
        )
        try:
            await deliver_or_cache(
                self._state,
                message.user_id,
                reply,
                DIRECTION_WECHAT,
                source=SOURCE_COMMAND,
            )
        except Exception as error:
            # A failed reply must not abort the poll loop; the operator simply
            # sees nothing, so the failure is recorded for diagnosis.
            self._state.set_error(f"command reply failed: {type(error).__name__}: {error}")
            self._log.write(
                f"command reply failed for {message.user_id}: "
                f"{type(error).__name__}: {error}"
            )

    async def _reject_message(self, message: InboundMessage, reason: str) -> None:
        """Refuse a message the bridge will not deliver.

        The message is never recorded as recent and never enqueued, so it cannot
        reach the agent and cannot leave a pending reply marker behind. The
        rejection reply goes through the same send path as a command reply, so
        it uses the cached context token and the existing error handling.

        The reply names the real reason: a blocked text is not short, so telling
        the operator it was too short would be untrue.

        The log records the user id, the length, and the classification, never
        the text itself: a stray character may still be part of something
        private, and the length is enough to diagnose the rejection.

        Args:
            message (InboundMessage): The inbound message that was refused.
            reason (str): The classification produced by the predicate.
        """
        label = "blocked text" if reason == REASON_BLOCKED_TEXT else "short message"
        self._log.write(
            f"rejected {label} from {message.user_id}: "
            f"reason={reason} length={len(message.text.strip())} "
            f"kind={message.kind}"
        )
        try:
            await deliver_or_cache(
                self._state,
                message.user_id,
                reply_for_reason(
                    reason,
                    self._config.short_message_reply,
                    self._config.blocked_text_reply,
                ),
                DIRECTION_WECHAT,
                source=SOURCE_SYSTEM,
            )
        except Exception as error:
            # A failed rejection reply must not abort the poll loop; the message
            # is already refused, so the failure is recorded for diagnosis.
            self._state.set_error(
                f"rejection reply failed: {type(error).__name__}: {error}"
            )
            self._log.write(
                f"rejection reply failed for {message.user_id}: "
                f"{type(error).__name__}: {error}"
            )

    def _is_allowed(self, user_id: str) -> bool:
        """Report whether a user passes the allowlist.

        Args:
            user_id (str): The WeChat user id.

        Returns:
            bool: True when the allowlist is empty or contains the user.
        """
        allowed = self._config.allowed_users
        return not allowed or user_id in allowed

    async def _send_text(
        self, user_id: str, text: str, source: str = SOURCE_AGENT, marker: str = ""
    ) -> None:
        """Send text to one conversation using its cached context token.

        The message is recorded for the recent-message read before the send is
        attempted and carries the delivery outcome afterwards, so a refused or
        failed WeChat send still appears on the im_web page labelled with the
        channel that failed: sending to the external WeChat user and sending to
        the im_web page are two independent delivery channels. Every outbound
        text path goes through here, including the bridge's own sends, so this
        is the single place that records them.

        Args:
            user_id (str): The WeChat user id.
            text (str): The message text.
            source (str): The provenance of the message. An agent answer keeps
                the default; a progress line or a command reply names its own
                source so the record says what produced it.
            marker (str): The business side's own label on the message, carried
                verbatim onto the record and never interpreted here.

        Raises:
            RuntimeError: When the connect marker closed the WeChat connection,
                or when no context token is cached for the conversation.
        """
        self._require_wechat_connection()
        context_token = self._state.context_token_for(user_id)
        if not context_token:
            raise RuntimeError(
                f"no context token for {user_id}; that user must message the bot first"
            )
        record = self._state.add_outbound(
            RecentMessage(
                user_id=user_id,
                text=text,
                kind="text",
                timestamp_ms=_now_ms(),
                source=source,
                destination=SOURCE_USER_WECHAT,
                delivery=DELIVERY_PENDING,
                session_id=self._known_session(user_id),
                marker=marker,
            )
        )
        # The row is written once, before the attempt, and its id is stamped on
        # the queued entry that produced it. A retry then reuses this row
        # instead of writing a second one, so a message that failed once and was
        # delivered later appears once on the page.
        row_id = self._record_outbound(
            user_id, text, "text", DELIVERY_PENDING, source, marker
        )
        record.id = row_id or 0
        self._note_queued_row_id(user_id, text, row_id)
        try:
            await self._adapter.send_text(user_id, context_token, text)
        except Exception as error:
            if not is_ambiguous_delivery(error):
                self._state.mark_outbound_delivery(record, DELIVERY_FAILED)
                self._mark_outbound_delivery(row_id, DELIVERY_FAILED)
                raise
            # The platform may already have queued this message, so the outcome
            # is unknown rather than refused. Counting it as delivered keeps a
            # message that reached the WeChat queue from being reported lost.
            self._log.write(
                "outbound send outcome unknown, counted as delivered into the "
                f"queue: user={user_id} error={type(error).__name__}: {error}"
            )
        self._state.mark_outbound_delivery(record, DELIVERY_SENT)
        self._mark_outbound_delivery(row_id, DELIVERY_SENT)

    def _note_queued_row_id(
        self, user_id: str, text: str, row_id: int | None
    ) -> None:
        """Stamp a persisted row id onto the queued entry that produced it.

        An entry enqueued without a row id is sent through the path that writes
        its own record. Stamping that record's id back onto the entry makes a
        retry reuse the row instead of writing a second one, so a message that
        failed once and was delivered later appears once.

        Args:
            user_id (str): The WeChat user the reply was addressed to.
            text (str): The reply text.
            row_id (int | None): The persisted row id, or None when the message
                was never persisted.
        """
        if row_id is None:
            return
        self._state.reply_cache(DIRECTION_WECHAT).note_row_id(user_id, text, row_id)

    async def _send_system_text(self, user_id: str, text: str) -> None:
        """Send one listener-generated status line as a system message.

        Progress notices report a stage rather than an answer, so they carry
        the `system` source instead of the agent's. The reporter calls this
        with the two-argument signature it expects.

        Args:
            user_id (str): The WeChat user id.
            text (str): The status text.
        """
        await self._send_text(user_id, text, source=SOURCE_SYSTEM)

    async def _send_bridge_text(
        self,
        user_id: str,
        text: str,
        source: str = SOURCE_AGENT,
        *,
        row_id: int | None = None,
        marker: str = "",
    ) -> None:
        """Send text already persisted by the bridge without writing it twice.

        The row is written by the bridge before the entry is enqueued, so this
        path reuses that row instead of writing a second record. An ambiguous
        outcome is counted as delivered, because the platform may already hold
        the message; a provable refusal is raised so the drain keeps the entry
        queued and retries it.

        Args:
            user_id (str): The WeChat user id.
            text (str): The persisted message text.
            source (str): The provenance of the message, so a bridge-delivered
                reply keeps the source it was dispatched with.
            row_id (int | None): The bridge row written before this delivery.
            marker (str): The business side's own label, carried onto the
                in-memory record so the page can show it. The durable row was
                already written by the bridge with the same marker.

        Raises:
            RuntimeError: When WeChat delivery is unavailable.
        """
        self._require_wechat_connection()
        context_token = self._state.context_token_for(user_id)
        if not context_token:
            raise RuntimeError(
                f"no context token for {user_id}; that user must message the bot first"
            )
        record = self._state.add_outbound(
            RecentMessage(
                user_id=user_id,
                text=text,
                kind="text",
                timestamp_ms=_now_ms(),
                source=source,
                destination=SOURCE_USER_WECHAT,
                delivery=DELIVERY_PENDING,
                session_id=self._known_session(user_id),
                id=row_id or 0,
                marker=marker,
            )
        )
        try:
            await self._adapter.send_text(user_id, context_token, text)
        except Exception as error:
            if not is_ambiguous_delivery(error):
                self._state.mark_outbound_delivery(record, DELIVERY_FAILED)
                self._mark_outbound_delivery(row_id, DELIVERY_FAILED)
                raise
            # The platform may already have queued this message, so the outcome
            # is unknown rather than refused. Counting it as delivered keeps a
            # message that reached the WeChat queue from being retried.
            self._log.write(
                "outbound send outcome unknown, counted as delivered into the "
                f"queue: user={user_id} error={type(error).__name__}: {error}"
            )
        self._state.mark_outbound_delivery(record, DELIVERY_SENT)
        self._mark_outbound_delivery(row_id, DELIVERY_SENT)

    def _require_wechat_connection(self) -> None:
        """Refuse an outbound send while the connect marker is present.

        The refusal names the real cause. Without it the caller would see the
        generic "no context token" error and conclude the conversation was never
        seen, while the actual reason is that this run never connected to WeChat.

        Raises:
            RuntimeError: When this run is not allowed to talk to WeChat.
        """
        if not self.connect_enabled():
            raise RuntimeError(
                "WeChat connection is disabled by the connect marker "
                f"{self._config.resolved_connect_marker_path}"
            )

    async def _send_media(
        self,
        user_id: str,
        media_path: str,
        kind: str,
        fallback_as_file: bool,
        marker: str = "",
    ) -> MediaSendResult:
        """Send one validated local media file with the cached context token.

        The durable im_bridge row is the success boundary: the record is written
        before the send is attempted, so a failed WeChat leg still leaves a
        message the page can show, and the failure is a service-layer diagnostic
        rather than a refused send. The text is the same placeholder an inbound
        media message carries, so the page renders both directions the same way.

        Returns:
            MediaSendResult: The persisted row id and whether the WeChat leg
                delivered the item. A pre-send refusal (connect marker, missing
                context token, unsupported kind) and an expired session still
                raise, because neither is a recorded message.

        Raises:
            RuntimeError: When the connect marker closed the WeChat connection,
                or when no context token is cached for the conversation.
            ValueError: When the kind or the voice fallback policy is refused.
            SessionExpired: When the reply authority expired and a fresh QR
                login is required.
        """
        self._require_wechat_connection()
        context_token = self._state.context_token_for(user_id)
        if not context_token:
            raise RuntimeError(
                f"no context token for {user_id}; that user must message the bot first"
            )
        if kind == "voice":
            if not fallback_as_file:
                raise ValueError("native WeChat bot voice messages are unsupported")
        elif kind not in ("image", "video", "file"):
            raise ValueError(f"unsupported media kind: {kind}")
        record = self._state.add_outbound(
            RecentMessage(
                user_id=user_id,
                text=f"[{kind} message]",
                kind=kind,
                timestamp_ms=_now_ms(),
                source=SOURCE_AGENT,
                destination=SOURCE_USER_WECHAT,
                delivery=DELIVERY_PENDING,
                session_id=self._known_session(user_id),
                marker=marker,
            )
        )
        row_id = self._record_outbound(
            user_id, f"[{kind} message]", kind, DELIVERY_PENDING, marker=marker
        )
        record.id = row_id or 0
        try:
            await self._send_media_item(
                user_id, context_token, media_path, kind, fallback_as_file
            )
        except SessionExpired:
            self._state.mark_outbound_delivery(record, DELIVERY_FAILED)
            self._mark_outbound_delivery(row_id, DELIVERY_FAILED)
            raise
        except Exception as error:
            reason = f"{type(error).__name__}: {error}"
            if is_ambiguous_delivery(error):
                # The platform may already have queued this item, so the
                # outcome is unknown rather than refused. Counting it as
                # delivered keeps a message that reached the WeChat queue from
                # being reported as lost.
                self._log.write(
                    "media send outcome unknown, counted as delivered into the "
                    f"queue: kind={kind} error={reason}"
                )
            else:
                self._state.mark_outbound_delivery(record, DELIVERY_FAILED)
                self._mark_outbound_delivery(row_id, DELIVERY_FAILED)
                self._log.write(f"media send failed: kind={kind} error={reason}")
                return MediaSendResult(row_id=row_id, sent=False, reason=reason)
        self._state.mark_outbound_delivery(record, DELIVERY_SENT)
        self._mark_outbound_delivery(row_id, DELIVERY_SENT)
        return MediaSendResult(row_id=row_id, sent=True)

    def _mark_outbound_delivery(self, row_id: int | None, delivery: str) -> None:
        """Write the delivery outcome of one persisted outbound row.

        A listener built without a bus records nothing, so there is no row to
        update and the call is a no-op.

        Args:
            row_id (int | None): The row id returned by `_record_outbound`.
            delivery (str): The outcome label of the WeChat leg.
        """
        bus = getattr(self, "_bridge_bus", None)
        if bus is None or row_id is None:
            return
        bus.mark_delivery(row_id, delivery)

    async def _send_media_item(
        self,
        user_id: str,
        context_token: str,
        media_path: str,
        kind: str,
        fallback_as_file: bool,
    ) -> None:
        """Send one validated media item exactly once.

        Voice uses MP3 file representation when compatibility input
        `fallback_as_file` is true because native bot voice is unsupported.
        Image, video, and file use only their requested representation; a failed
        attempt is returned to the caller and never triggers a second send.

        Args:
            user_id (str): The WeChat user the file is sent to.
            context_token (str): The cached context token of the conversation.
            media_path (str): The validated local file path.
            kind (str): One of image, video, voice, or file.
            fallback_as_file (bool): For voice, select MP3 file representation.
        """
        if kind == "voice":
            await self._adapter.send_voice_as_file(
                user_id, context_token, media_path
            )
            return
        senders = {
            "image": self._adapter.send_image,
            "video": self._adapter.send_video,
            "file": self._adapter.send_file,
        }
        await senders[kind](user_id, context_token, media_path)

    def _record_inbound(self, message: InboundMessage) -> int | None:
        """Persist one inbound message that never reached the bus.

        A handled command is answered without an agent turn, so it never passes
        through `dispatch`; it is recorded here so the store still answers where
        the message came from. A listener built without a bus records nothing.

        Args:
            message (InboundMessage): The inbound message that was handled.

        Returns:
            int | None: The persisted row id, or None when no store is available.
        """
        bus = getattr(self, "_bridge_bus", None)
        if bus is None:
            return None
        return bus.record(
            BridgeMessage(
                source=message.source or SOURCE_USER_WECHAT,
                text=message.text,
                user_id=message.user_id,
                kind=message.kind,
                timestamp_ms=message.timestamp_ms,
                destination=DESTINATION_AGENT,
                direction=DIRECTION_IN,
                delivery=DELIVERY_SENT,
                marker=message.marker,
            )
        )

    def _record_outbound(
        self,
        user_id: str,
        text: str,
        kind: str,
        delivery: str = DELIVERY_SENT,
        source: str = SOURCE_AGENT,
        marker: str = "",
    ) -> int | None:
        """Persist one outbound message the listener sent to WeChat.

        The bus owns the store, so the listener asks the bus to record the
        message rather than writing the store directly. A listener built without
        a bus records nothing, which keeps the test doubles working.

        Args:
            user_id (str): The WeChat user the message was sent to.
            text (str): The message text.
            kind (str): The message kind.
            delivery (str): The delivery outcome of the WeChat leg.
            source (str): The provenance of the message, so a progress line or
                a command reply is not recorded as an agent answer.
            marker (str): The business side's own label, stored verbatim.

        Returns:
            int | None: The persisted row id, or None when no store is available.
                A media send returns it so a reader can name the record it
                belongs to.
        """
        bus = getattr(self, "_bridge_bus", None)
        if bus is None:
            return None
        return bus.record(
            BridgeMessage(
                source=source,
                text=text,
                user_id=user_id,
                kind=kind,
                timestamp_ms=_now_ms(),
                destination=SOURCE_USER_WECHAT,
                direction=DIRECTION_OUT,
                delivery=delivery,
                marker=marker,
            )
        )

    def _seed_outbound_from_store(self) -> None:
        """Seed the outbound buffer with im_web-only records from the store.

        A message written while the listener was down lives only in the durable
        store, so the in-memory buffer would not show it after a restart. Only
        `agent -> im_web` rows are seeded: those are the records the listener
        itself never saw live. A store that cannot be read seeds nothing, so a
        broken store never stops the listener from starting.

        Returns:
            None: The seeded count is logged, not returned.
        """
        store = getattr(self, "_message_store", None)
        if store is None:
            return
        rows = store.recent(limit=MAX_RECENT_MESSAGES)
        seeded = [
            RecentMessage(
                user_id=row.user_id,
                text=row.text,
                kind=row.kind,
                timestamp_ms=row.timestamp_ms,
                source=row.source,
                destination=row.destination,
                delivery=row.delivery,
                session_id=getattr(row, "session_id", "") or "",
                marker=getattr(row, "marker", "") or "",
            )
            for row in reversed(rows)
            # The family decides, not the concrete value: a row written before the
            # split carries `agent`, and the rows written after it carry
            # `agent_tool` or `agent_hook`. Testing the family keeps every one of
            # them seeded.
            if source_kind_for(row.source) == SOURCE_KIND_AGENT
            and row.destination == SOURCE_IM_WEB
        ]
        if not seeded:
            return
        added = self._state.seed_outbound(seeded)
        if added:
            self._log.write(f"seeded {added} im_web-only outbound record(s) from the store")

    async def _sleep(self, seconds: float) -> None:
        """Sleep, but wake immediately when a stop is requested.

        Args:
            seconds (float): Maximum time to wait.
        """
        try:
            await asyncio.wait_for(self._stopped.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def request_stop(self, stop_agent: bool = False) -> None:
        """Ask the poll loop to finish after the current iteration.

        Args:
            stop_agent (bool): Whether this exit should also stop the agent.
                A restart passes False so the session the operator is talking to
                survives; an explicit stop passes True.
        """
        if stop_agent:
            self._stop_agent = True
        self._stopped.set()

    def _consume_stop_marker(self) -> bool:
        """Report whether this run was explicitly stopped, and consume the marker.

        The marker is removed as soon as it is read, so a leftover file cannot
        silently stop the agent on a later restart. A marker that cannot be
        removed is still honoured: the operator asked for a stop, and leaving
        the agent running would contradict that request.

        A marker older than this process is discarded instead of honoured. That
        case is real: systemd escalates to SIGKILL when the listener misses
        `TimeoutStopSec`, and `scripts/stop.sh` also writes the marker when the
        service is already down. Either way the marker outlives the run that
        should have consumed it, and honouring it later would stop the agent of
        a run the operator never asked to stop.

        Returns:
            bool: True when this run was explicitly stopped.
        """
        path = self._config.stop_marker_path
        try:
            written_at = os.stat(path).st_mtime
        except FileNotFoundError:
            return False
        except OSError as error:
            self._log.write(f"could not read stop marker {path}: {error}")
            return False

        if written_at < self._started_at - STOP_MARKER_TOLERANCE_S:
            self._log.write(
                f"discarding stale stop marker {path}: written "
                f"{self._started_at - written_at:.0f}s before this run started"
            )
            self._discard_marker(path)
            return False

        self._discard_marker(path)
        self._log.write(f"consumed explicit stop marker {path}")
        return True

    def _discard_marker(self, path: str) -> None:
        """Remove a stop marker, reporting a failure instead of raising.

        Args:
            path (str): Absolute path of the marker to remove.
        """
        try:
            os.unlink(path)
        except FileNotFoundError:
            return
        except OSError as error:
            self._log.write(f"could not remove stop marker {path}: {error}")

    def _should_stop_agent(self) -> bool:
        """Decide whether this exit must stop the agent.

        systemd sends the same SIGTERM for `systemctl restart` and
        `systemctl stop`, so the signal cannot answer this question. The default
        is therefore to preserve the agent: a restart is the common case, and
        the agent holds the session the operator is talking to. Only an explicit
        intent stops it, either SIGINT from a human at a terminal or the marker
        written by `scripts/stop.sh`.

        Returns:
            bool: True when the agent must be stopped.
        """
        if self._stop_agent:
            self._log.write("stopping agent: an explicit stop was requested")
            return True
        if self._consume_stop_marker():
            self._log.write("stopping agent: an explicit stop marker was present")
            return True
        self._log.write(
            "preserving agent: this exit is a restart, not an explicit stop"
        )
        return False

    def _release_agent(self) -> None:
        """Stop the agent only when this exit is an explicit stop.

        This is the single place that decides the agent's fate on shutdown, so
        the wiring is testable without running the poll loop. A restart keeps
        the agent, because it holds the session the operator is talking to, and
        the next start adopts that live process from the target record.
        """
        if self._should_stop_agent():
            self._supervisor.stop()
            for supervisor in self._user_supervisors.values():
                supervisor.stop()


def _install_signal_handlers(listener: Listener, loop: asyncio.AbstractEventLoop) -> None:
    """Stop the listener cleanly on SIGINT and SIGTERM.

    The two signals carry different intent. SIGINT is a human at a terminal
    pressing Ctrl-C, which is an explicit stop, so the agent is stopped too.
    SIGTERM is what systemd sends for both `restart` and `stop`, so it cannot
    express intent; it therefore preserves the agent, and an explicit stop
    arrives as the marker written by `scripts/stop.sh`.

    Args:
        listener (Listener): The listener to stop.
        loop (asyncio.AbstractEventLoop): The running loop.
    """
    intents = {"SIGINT": True, "SIGTERM": False}
    for signal_name, stop_agent in intents.items():
        signal_number = getattr(signal, signal_name, None)
        if signal_number is None:
            continue
        try:
            loop.add_signal_handler(
                signal_number,
                listener.request_stop,
                stop_agent,
            )
        except (NotImplementedError, RuntimeError):
            continue


def main() -> int:
    """Run the listener until it is stopped.

    Returns:
        int: Process exit code.
    """
    parser = argparse.ArgumentParser(
        description="Run the WeChat iLink bot listener for TopsailAI."
    )
    parser.add_argument(
        "--login-only",
        action="store_true",
        help="Log in by QR scan, print the bot identity, then exit.",
    )
    parser.add_argument(
        "--force-login",
        action="store_true",
        help="Ignore a stored token and request a fresh QR code.",
    )
    arguments = parser.parse_args()

    config = load_config()
    log = RotatingLog(config.log_path, config.log_max_bytes, config.log_backups)

    if arguments.login_only:
        return asyncio.run(_login_only(config, log, arguments.force_login))

    listener = Listener(config, log)

    async def runner() -> None:
        loop = asyncio.get_running_loop()
        _install_signal_handlers(listener, loop)
        await listener.run()

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        log.write(f"listener crashed: {type(error).__name__}: {error}")
        sys.stderr.write(f"[weixin-listener] crashed: {error}\n")
        return 1
    return 0


async def _login_only(config: ListenerConfig, log: RotatingLog, force: bool) -> int:
    """Perform a QR login and print the resulting bot identity.

    Args:
        config (ListenerConfig): Resolved configuration.
        log (RotatingLog): Bounded log sink.
        force (bool): Ignore a stored token.

    Returns:
        int: Process exit code.
    """
    adapter = WeixinAdapter(
        token_path=config.token_path,
        base_url=config.base_url or None,
    )
    try:
        credentials = await adapter.login(force=force)
    except Exception as error:
        log.write(f"login failed: {type(error).__name__}: {error}")
        sys.stderr.write(f"[weixin-listener] login failed: {error}\n")
        return 1

    log.write(f"logged in as {credentials.account_id}")
    print(f"account_id: {credentials.account_id}")
    print(f"user_id: {credentials.user_id}")
    print(f"token_path: {config.token_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
