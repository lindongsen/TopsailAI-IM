'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-26
Purpose: Step definitions for provenance-labelled bridge records on im_web.

The scenario drives the real bridge socket and HTTP boundary. The page reads the
merged record list the way the browser does, without becoming a delivery target.
The step wording is distinct so feature suites cannot shadow each other.
'''

import asyncio
import json
import threading
import urllib.request

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

import im_web_config
import im_web_server
from harness import HUMAN, text_message

scenarios("outbound_mirror.feature")


class RecordViewChannel:
    """A running im_web channel bound to the harness bridge socket."""

    def __init__(self, harness) -> None:
        """Start the channel on an ephemeral loopback port.

        Args:
            harness (Harness): The running listener harness.
        """
        self.config = im_web_config.ImWebConfig(
            host="127.0.0.1",
            port=0,
            max_messages=im_web_config.DEFAULT_MAX_MESSAGES,
            bridge_socket=harness.config.socket_path,
            bridge_timeout_s=5.0,
            operator_user=HUMAN,
            allowed_hosts=im_web_config.DEFAULT_ALLOWED_HOSTS,
            upload_dir=str(harness.tmp / "media" / "im-web-uploads"),
        )
        self.server = im_web_server.build_server(self.config)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        """Stop the HTTP server."""
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5)

    def get(self, path: str):
        """Perform one GET request.

        Args:
            path (str): The request path.

        Returns:
            tuple: The status code and the decoded body.
        """
        url = f"http://127.0.0.1:{self.port}{path}"
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, response.read().decode("utf-8")

    def post(self, path: str, payload: dict):
        """Perform one POST request with the send headers.

        Args:
            path (str): The request path.
            payload (dict): The JSON body.

        Returns:
            tuple: The status code and the decoded body.
        """
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=body, method="POST"
        )
        request.add_header("Content-Type", "application/json")
        request.add_header("X-Requested-With", "topsailai-weixin-im-web")
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read().decode("utf-8")


def _channel(harness, context) -> RecordViewChannel:
    """Return the scenario's channel, starting it on first use.

    Args:
        harness (Harness): The running listener harness.
        context (dict): The per-scenario scratch dictionary.

    Returns:
        RecordViewChannel: The running channel.
    """
    channel = context.get("record_view_channel")
    if channel is None:
        channel = RecordViewChannel(harness)
        context["record_view_channel"] = channel
    return channel


@pytest.fixture(autouse=True)
def _close_channel(context):
    """Stop the scenario's channel after the scenario finishes.

    Args:
        context (dict): The per-scenario scratch dictionary.

    Yields:
        None: The scenario runs between yield and teardown.
    """
    yield
    channel = context.get("record_view_channel")
    if channel is not None:
        channel.close()


@given("a bridge running with an allowlist of the operator")
def bridge_running(harness):
    """Start the bridge allowing only the operator."""
    harness.start(allowed=(HUMAN,))


@given("the operator has messaged the bot")
def operator_messaged(harness):
    """Deliver one operator message so a reply target and token exist.

    Args:
        harness (Harness): The running listener harness.
    """
    harness.send_raw(text_message("what is the status?", user=HUMAN))
    harness.wait_until(
        lambda: harness.agent.delivered, "the agent to receive the message"
    )


@given("a im_web channel running against the bridge socket")
def channel_running(harness, context):
    """Start the channel as the configured operator."""
    _channel(harness, context)


@when(parsers.parse('the agent sends the final answer "{text}"'))
def agent_sends_final(harness, text):
    """Call reply_pending, the action the answer hook uses.

    Args:
        harness (Harness): The running listener harness.
        text (str): The answer text.
    """
    harness.bridge({"action": "reply_pending", "text": text})


@when(parsers.parse('the operator types "{text}" on the page'))
def operator_types(harness, context, text):
    """Send one message through the page's send endpoint.

    Args:
        harness (Harness): The running listener harness.
        context (dict): The per-scenario scratch dictionary.
        text (str): The message text.
    """
    channel = _channel(harness, context)
    status, body = harness.run(
        asyncio.to_thread(lambda: channel.post("/api/send", {"text": text}))
    )
    context["send_status"] = status
    context["send_body"] = json.loads(body)


@when("the page reads the recent messages")
def page_reads(harness, context):
    """Read the message list the page would render.

    Args:
        harness (Harness): The running listener harness.
        context (dict): The per-scenario scratch dictionary.
    """
    channel = _channel(harness, context)
    status, body = harness.run(
        asyncio.to_thread(lambda: channel.get("/api/messages"))
    )
    context["messages_status"] = status
    context["messages_body"] = json.loads(body)


@then(parsers.parse('the page shows "{text}" from "{source}" to "{destination}"'))
def page_shows_provenance(harness, context, text, source, destination):
    """Assert the message list carries text with endpoint provenance.

    Args:
        harness (Harness): The running listener harness.
        context (dict): The per-scenario scratch dictionary.
        text (str): The expected message text.
        source (str): The expected source endpoint.
        destination (str): The expected destination endpoint.
    """
    harness.wait_until(
        lambda: any(
            message.get("text") == text
            and message.get("source") == source
            and message.get("destination") == destination
            for message in context["messages_body"].get("messages", [])
        ),
        f"the page showing {text!r} from {source!r} to {destination!r}",
    )


@then("the page shows no user id")
def page_shows_no_user_id(context):
    """Assert the page's message list discloses no user id.

    Args:
        context (dict): The per-scenario scratch dictionary.
    """
    for message in context["messages_body"].get("messages", []):
        assert "user_id" not in message, f"user_id leaked: {message}"
