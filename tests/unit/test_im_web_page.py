'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Unit tests for the page's Markdown parser and its safety properties.

The page is one self-contained document with no build step, so the parser is
plain JavaScript inside the page. It is delimited by two comment markers and is
a pure function, so a test can extract it and run it under node without a DOM.
The properties worth pinning are the ones that decide whether a message body can
inject markup and whether the common Markdown shapes render:

1. The parser turns the supported subset into the expected node tree.
2. Only http, https and mailto links become anchors; any other scheme stays text.
3. The page never writes markup: no `innerHTML`, and every text node is built
   with `textContent`.
'''

import json
import os
import re
import shutil
import subprocess

import pytest

import im_web_page

PARSER_START = "// <markdown-parser>"
PARSER_END = "// </markdown-parser>"


def _parser_source() -> str:
    """Return the parser block of the page script.

    Returns:
        str: The JavaScript between the two parser markers.
    """
    document = im_web_page.render_page()
    start = document.index(PARSER_START) + len(PARSER_START)
    end = document.index(PARSER_END)
    return document[start:end]


def _run_node(script: str) -> str:
    """Run one JavaScript snippet under node and return its stdout.

    Args:
        script (str): The script to run.

    Returns:
        str: The standard output.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _parse(text: str):
    """Parse one message body with the page's own parser.

    Args:
        text (str): The message body.

    Returns:
        list: The node tree the parser produced.
    """
    script = (
        _parser_source()
        + "\nprocess.stdout.write(JSON.stringify(parseMarkdown("
        + json.dumps(text)
        + ", 0)));"
    )
    return json.loads(_run_node(script))


def test_heading_and_paragraph_blocks():
    """A heading and a paragraph become their own blocks."""
    blocks = _parse("# Title\n\nbody text")

    assert blocks[0]["type"] == "heading"
    assert blocks[0]["level"] == 1
    assert blocks[0]["children"] == [{"type": "text", "text": "Title"}]
    assert blocks[1]["type"] == "paragraph"
    assert blocks[1]["children"] == [{"type": "text", "text": "body text"}]


def test_inline_code_bold_and_italic():
    """Inline markers become their own nodes."""
    blocks = _parse("a `code` **bold** *em*")

    children = blocks[0]["children"]
    assert {"type": "code", "text": "code"} in children
    assert {"type": "strong", "children": [{"type": "text", "text": "bold"}]} in children
    assert {"type": "em", "children": [{"type": "text", "text": "em"}]} in children


def test_fenced_code_keeps_its_lines_verbatim():
    """A fenced block is one code block, not parsed inline."""
    blocks = _parse("```\n# not a heading\n**not bold**\n```")

    assert blocks == [
        {"type": "code", "text": "# not a heading\n**not bold**"}
    ]


def test_lists_and_blockquote():
    """A bullet list and a quote become their own blocks."""
    blocks = _parse("- one\n- two\n\n> quoted")

    assert blocks[0]["type"] == "list"
    assert blocks[0]["ordered"] is False
    assert len(blocks[0]["items"]) == 2
    assert blocks[1]["type"] == "quote"
    assert blocks[1]["children"][0]["type"] == "paragraph"


def test_only_safe_link_schemes_become_anchors():
    """A javascript: link must stay literal text, not an anchor."""
    safe = _parse("[docs](https://example.com)")
    unsafe = _parse("[click](javascript:alert(1))")

    assert safe[0]["children"][0]["type"] == "link"
    assert safe[0]["children"][0]["href"] == "https://example.com"
    assert all(node["type"] != "link" for node in unsafe[0]["children"])


def test_underscore_inside_a_word_is_not_emphasis():
    """A snake_case identifier must not turn into italic text."""
    blocks = _parse("a_b_c")

    assert blocks[0]["children"] == [{"type": "text", "text": "a_b_c"}]


def test_html_in_a_message_stays_text():
    """A message body is text, so a tag must not become a node."""
    blocks = _parse("<script>alert(1)</script>")

    assert blocks[0]["children"] == [
        {"type": "text", "text": "<script>alert(1)</script>"}
    ]


def test_page_never_writes_markup():
    """The page must build nodes with textContent and never innerHTML."""
    document = im_web_page.render_page()

    assert "innerHTML" not in document
    assert "textContent" in document
    assert "createTextNode" in document
    assert re.search(r"document\.createElement\(\"a\"\)", document)


def test_page_offers_the_upload_row():
    """The page must carry the file input and the upload call."""
    document = im_web_page.render_page()

    assert 'id="media-form"' in document
    assert 'type="file"' in document
    assert "api/media?name=" in document
    assert "application/octet-stream" in document


def test_page_marks_a_failed_delivery():
    """A failed delivery remains visible as text and a border cue."""
    document = im_web_page.render_page()

    assert 'message.delivery === "failed"' in document
    assert 'appendLabel("delivery", message.delivery' in document
    assert "undelivered" in document


def test_page_uses_one_flow_with_coloured_endpoint_labels():
    """Every message uses one flow and labels source, destination, and kind."""
    document = im_web_page.render_page()

    assert ".message.inbound" not in document
    assert ".message.outbound" not in document
    assert "align-self: flex-end" not in document
    assert "align-self: flex-start" not in document
    assert 'item.className = "message"' in document
    assert 'appendLabel("source", message.source, "label-source")' in document
    assert 'appendLabel("destination", message.destination, "label-destination")' in document
    assert 'appendLabel("kind", message.kind, "label-kind")' in document
    assert ".label-source" in document
    assert ".label-destination" in document
    assert ".label-kind" in document


def test_enter_sends_and_shift_enter_keeps_a_newline():
    """Plain Enter submits while Shift+Enter retains textarea behaviour."""
    document = im_web_page.render_page()

    assert 'textBox.addEventListener("keydown"' in document
    assert 'event.key !== "Enter" || event.shiftKey || event.isComposing' in document
    assert "event.preventDefault();" in document
    assert "form.requestSubmit();" in document
