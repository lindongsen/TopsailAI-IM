'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Unit tests for the synthetic inbound injection command line script.

The script is a thin client over the bridge socket, so the properties worth
asserting are the ones that decide whether a message reaches the agent with the
right provenance:

1. The request names the source. A scheduled task is the default, because that
   is why the entry point exists; `--source hook` must be forwarded verbatim so
   the bridge can attribute the message to the caller that produced it.
2. A blank source is refused locally, because the bridge would reject it with a
   protocol error the caller cannot act on.
3. A refusal never looks like a delivery: `ok: false` must exit with the failure
   code, and an empty message must never reach the bridge at all.

A fake bridge replaces the socket, so these tests need no listener and no
WeChat account.
'''

import importlib.util
import os
from types import SimpleNamespace

PROJECT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPT_PATH = os.path.join(PROJECT_DIR, "endpoints", "scheduler", "weixin_inject.py")


def load_injector():
    """Import the injector script from its path, since it is not a package module.

    Returns:
        module: The imported `weixin_inject` module.
    """
    spec = importlib.util.spec_from_file_location("weixin_inject_under_test", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


injector = load_injector()


class FakeBridge:
    """Stand-in for the shared bridge client that records the request."""

    def __init__(self, reply):
        """Store the reply this fake returns and start with no recorded request.

        Args:
            reply (dict): The reply body to return from `call_bridge`.
        """
        self.reply = reply
        self.requests = []

    def load_config(self):
        """Return a placeholder config object.

        Returns:
            SimpleNamespace: A config with a socket path and a timeout.
        """
        return SimpleNamespace(socket_path="/tmp/fake.sock", timeout_s=1.0)

    def call_bridge(self, payload, config):
        """Record the request and return the canned reply.

        Args:
            payload (dict): The request body.
            config (SimpleNamespace): The unused config.

        Returns:
            dict: The canned reply.
        """
        self.requests.append(payload)
        return self.reply

    def describe_failure(self, error, config):
        """Return a stable failure string for the error path.

        Args:
            error (Exception): The raised error.
            config (SimpleNamespace): The unused config.

        Returns:
            str: A single-line description.
        """
        return "error: fake failure"


def inject_args(
    text=None,
    user_id="operator@im.wechat",
    kind="text",
    source=None,
    file=None,
    json_output=False,
):
    """Build the argument namespace `command_inject` expects.

    Args:
        text (list[str] | None): Positional text words.
        user_id (str): The `--user-id` value.
        kind (str): The `--kind` value.
        source (str | None): The `--source` value, or None when it was omitted.
        file (str | None): The `--file` value.
        json_output (bool): Whether `--json` was given.

    Returns:
        SimpleNamespace: The parsed-argument stand-in.
    """
    return SimpleNamespace(
        text=text or [],
        user_id=user_id,
        kind=kind,
        source=source,
        file=file,
        json=json_output,
    )


def test_source_defaults_to_the_scheduler():
    """A message with no `--source` must be attributed to the scheduled task."""
    bridge = FakeBridge({"ok": True, "user_id": "operator@im.wechat"})

    code = injector.command_inject(bridge, inject_args(text=["hello"]))

    assert code == injector.EXIT_OK
    assert bridge.requests == [
        {
            "action": "inject_inbound",
            "user_id": "operator@im.wechat",
            "text": "hello",
            "kind": "text",
            "source": "scheduler",
        }
    ]


def test_named_source_is_forwarded():
    """`--source hook` must reach the bridge unchanged."""
    bridge = FakeBridge({"ok": True, "user_id": "operator@im.wechat"})

    code = injector.command_inject(bridge, inject_args(text=["hello"], source="hook"))

    assert code == injector.EXIT_OK
    assert bridge.requests[0]["source"] == "hook"


def test_blank_source_is_refused_before_the_bridge():
    """A blank source must be a usage error, not a bridge protocol error."""
    bridge = FakeBridge({"ok": True})

    code = injector.command_inject(bridge, inject_args(text=["hello"], source="   "))

    assert code == injector.EXIT_USAGE
    assert bridge.requests == []


def test_empty_text_is_refused_before_the_bridge():
    """An empty message must not reach the bridge at all."""
    bridge = FakeBridge({"ok": True})

    code = injector.command_inject(bridge, inject_args(text=["   "]))

    assert code == injector.EXIT_USAGE
    assert bridge.requests == []


def test_bridge_refusal_exits_failed():
    """A refused injection must exit with the failure code."""
    bridge = FakeBridge({"ok": False, "error": "parameter 'source' is invalid"})

    code = injector.command_inject(bridge, inject_args(text=["hello"]))

    assert code == injector.EXIT_INJECT_FAILED


def test_parser_defaults_the_source_to_the_scheduler():
    """The parser must default `--source` to the scheduler and accept a name."""
    parser = injector.build_parser()

    defaulted = parser.parse_args(["--user-id", "operator@im.wechat", "hello"])
    named = parser.parse_args(
        ["--user-id", "operator@im.wechat", "--source", "hook", "hello"]
    )

    assert defaulted.source == injector.DEFAULT_SOURCE == "scheduler"
    assert named.source == "hook"
