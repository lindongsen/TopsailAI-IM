'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-26
Purpose: Render the single page the im_web channel serves.

The page is one self-contained document with no external asset: the channel has
no login and no build step, so a page that fetched a script or a stylesheet from
another origin would add a dependency and a leak for nothing.

The page carries no user identity. A message whose source belongs to the user
(`user_wechat` or `im_web`) sits on the right and every other source sits on
the left, and the bubble background colour names the source while the small
labels stay neutral. The page also carries one text box that sends a message
back and one file row that sends an image, video, or file. It never names a
user id, because the channel has no user concept: the recipient is the single
configured operator, resolved by the server.

A new message scrolls the view only when the reader is already at the bottom;
otherwise the scroll position stays where the reader left it and a hint offers
to jump to the newest message.

Text is written with `textContent`, never `innerHTML`, so a message body cannot
inject markup into the page. The Markdown renderer keeps that property: it
parses the message into a node tree and builds DOM nodes from it, so a message
body is always text and never markup. Only http, https and mailto links become
anchors; any other scheme stays literal text.
'''

from __future__ import annotations

PAGE_TITLE = "TopsailAI IM"

PAGE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root { color-scheme: light dark; }
  body {
    margin: 0;
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    display: flex;
    flex-direction: column;
    height: 100vh;
  }
  header {
    padding: 0.6rem 1rem;
    border-bottom: 1px solid #8884;
    display: flex;
    align-items: baseline;
    gap: 0.75rem;
  }
  header h1 { font-size: 1rem; margin: 0; }
  #state { font-size: 0.8rem; opacity: 0.7; }
  #messages {
    flex: 1;
    overflow-y: auto;
    padding: 1rem;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }
  .message {
    max-width: min(100%, 52rem);
    width: fit-content;
    box-sizing: border-box;
    padding: 0.5rem 0.75rem;
    border-radius: 0.6rem;
    background: #8881;
    word-break: break-word;
    align-self: flex-start;
  }
  .message.user-source { align-self: flex-end; }
  .message.source-user-wechat { background: #2563eb26; }
  .message.source-im-web { background: #7c3aed26; }
  .message.source-agent { background: #04785726; }
  .message.source-scheduler { background: #b4530926; }
  .message.source-hook { background: #a21caf26; }
  .message.undelivered {
    border: 1px dashed #b91c1c;
  }
  .message .meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.3rem;
    margin-bottom: 0.3rem;
    font-size: 0.7rem;
  }
  .message .label {
    padding: 0.08rem 0.35rem;
    border-radius: 999px;
    font-weight: 600;
  }
  .message .label-source { color: inherit; background: #8882; }
  .message .label-destination { color: inherit; background: #8882; }
  .message .label-kind { color: inherit; background: #8882; }
  .message .label-id { color: inherit; background: #8882; }
  .message .label-secondary { color: inherit; background: #8882; }
  .message .time { opacity: 0.65; }
  .message .body > :first-child { margin-top: 0; }
  .message .body > :last-child { margin-bottom: 0; }
  .message .body p { margin: 0.4rem 0; }
  .message .body h1, .message .body h2, .message .body h3,
  .message .body h4, .message .body h5, .message .body h6 {
    font-size: 1rem;
    margin: 0.5rem 0 0.3rem;
  }
  .message .body h1 { font-size: 1.2rem; }
  .message .body h2 { font-size: 1.1rem; }
  .message .body code {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 0.9em;
    background: #8882;
    padding: 0.05rem 0.25rem;
    border-radius: 0.25rem;
  }
  .message .body pre {
    margin: 0.4rem 0;
    padding: 0.5rem;
    overflow-x: auto;
    background: #8882;
    border-radius: 0.4rem;
  }
  .message .body pre code { background: none; padding: 0; }
  .message .body blockquote {
    margin: 0.4rem 0;
    padding-left: 0.6rem;
    border-left: 3px solid #8886;
    opacity: 0.85;
  }
  .message .body ul, .message .body ol { margin: 0.4rem 0; padding-left: 1.4rem; }
  .message .body hr { border: none; border-top: 1px solid #8886; margin: 0.6rem 0; }
  .message .body a { color: #2563eb; }
  .empty { opacity: 0.6; font-size: 0.9rem; }
  form {
    display: flex;
    gap: 0.5rem;
    padding: 0.75rem 1rem;
    border-top: 1px solid #8884;
  }
  #media-form { padding-top: 0; border-top: none; }
  textarea {
    flex: 1;
    resize: vertical;
    min-height: 2.5rem;
    font: inherit;
    padding: 0.4rem;
  }
  input[type="file"] { flex: 1; font: inherit; }
  button { font: inherit; padding: 0.4rem 1rem; }
  #notice { font-size: 0.8rem; padding: 0 1rem 0.5rem; min-height: 1.2rem; }
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <span id="state">connecting…</span>
</header>
<div id="messages"><p class="empty">No messages yet.</p></div>
<button type="button" id="scroll-hint" hidden>New messages below</button>
<form id="send-form">
  <textarea id="text" placeholder="Type a message; Enter sends, Shift+Enter adds a newline" rows="2"></textarea>
  <button type="submit">Send</button>
</form>
<form id="media-form">
  <input type="file" id="file" multiple>
  <button type="submit">Send file</button>
</form>
<div id="notice"></div>
<script>
(function () {
  "use strict";

  var messagesBox = document.getElementById("messages");
  var stateBox = document.getElementById("state");
  var noticeBox = document.getElementById("notice");
  var form = document.getElementById("send-form");
  var textBox = document.getElementById("text");
  var mediaForm = document.getElementById("media-form");
  var fileBox = document.getElementById("file");
  var lastKey = "";
  var hintBox = document.getElementById("scroll-hint");
  // A message whose source belongs to the user sits on the right, and the
  // bubble background colour names the source instead of the small label text.
  var USER_SOURCES = { user_wechat: true, im_web: true };
  var SOURCE_CLASSES = {
    user_wechat: "source-user-wechat",
    im_web: "source-im-web",
    agent: "source-agent",
    scheduler: "source-scheduler",
    hook: "source-hook"
  };

  // <markdown-parser>
  // The parser is a pure function: it turns one message body into a node tree
  // and touches no DOM, so it can be exercised on its own. The renderer below
  // builds every node with textContent, so a message body is always text.
  var LINK_SCHEMES = ["http://", "https://", "mailto:"];
  var MAX_QUOTE_DEPTH = 8;

  function isWordChar(character) {
    return !!character && /[0-9A-Za-z]/.test(character);
  }

  function matchDelimited(text, start, delimiter) {
    var open = start + delimiter.length;
    if (open >= text.length) { return null; }
    if (/\\s/.test(text.charAt(open))) { return null; }
    if (delimiter.charAt(0) === "_" && isWordChar(text.charAt(start - 1))) {
      return null;
    }
    var close = text.indexOf(delimiter, open);
    while (close !== -1) {
      if (close > open && !/\\s/.test(text.charAt(close - 1))) {
        if (delimiter.charAt(0) === "_" && isWordChar(text.charAt(close + delimiter.length))) {
          close = text.indexOf(delimiter, close + 1);
          continue;
        }
        return {
          inner: text.slice(open, close),
          next: close + delimiter.length
        };
      }
      close = text.indexOf(delimiter, close + 1);
    }
    return null;
  }

  function matchLink(text, start) {
    var closeLabel = text.indexOf("]", start + 1);
    if (closeLabel === -1) { return null; }
    if (text.charAt(closeLabel + 1) !== "(") { return null; }
    var closeUrl = text.indexOf(")", closeLabel + 2);
    if (closeUrl === -1) { return null; }
    var href = text.slice(closeLabel + 2, closeUrl).trim();
    var lower = href.toLowerCase();
    var allowed = false;
    for (var index = 0; index < LINK_SCHEMES.length; index += 1) {
      if (lower.indexOf(LINK_SCHEMES[index]) === 0) { allowed = true; }
    }
    if (!allowed) { return null; }
    return {
      label: text.slice(start + 1, closeLabel),
      href: href,
      next: closeUrl + 1
    };
  }

  function parseInline(text) {
    var nodes = [];
    var buffer = "";
    var index = 0;

    function flush() {
      if (buffer) {
        nodes.push({ type: "text", text: buffer });
        buffer = "";
      }
    }

    while (index < text.length) {
      var character = text.charAt(index);
      if (character === "`") {
        var endCode = text.indexOf("`", index + 1);
        if (endCode > index + 1) {
          flush();
          nodes.push({ type: "code", text: text.slice(index + 1, endCode) });
          index = endCode + 1;
          continue;
        }
      }
      if (character === "[") {
        var link = matchLink(text, index);
        if (link) {
          flush();
          nodes.push({
            type: "link",
            href: link.href,
            children: parseInline(link.label)
          });
          index = link.next;
          continue;
        }
      }
      if (character === "*" || character === "_") {
        var strong = matchDelimited(text, index, character + character);
        if (strong) {
          flush();
          nodes.push({ type: "strong", children: parseInline(strong.inner) });
          index = strong.next;
          continue;
        }
        var emphasis = matchDelimited(text, index, character);
        if (emphasis) {
          flush();
          nodes.push({ type: "em", children: parseInline(emphasis.inner) });
          index = emphasis.next;
          continue;
        }
      }
      if (character === "\\n") {
        flush();
        nodes.push({ type: "br" });
        index += 1;
        continue;
      }
      buffer += character;
      index += 1;
    }
    flush();
    return nodes;
  }

  function isBlockStart(line) {
    return /^\\s{0,3}(```|~~~)/.test(line) ||
      /^\\s{0,3}#{1,6}\\s+/.test(line) ||
      /^\\s{0,3}>/.test(line) ||
      /^\\s{0,3}([-*+]|\\d+[.)])\\s+/.test(line) ||
      /^\\s{0,3}([-*_])(\\s*\\1){2,}\\s*$/.test(line);
  }

  function parseMarkdown(text, depth) {
    var level = depth || 0;
    var lines = String(text == null ? "" : text).replace(/\\r\\n?/g, "\\n").split("\\n");
    var blocks = [];
    var index = 0;

    while (index < lines.length) {
      var line = lines[index];
      if (!line.trim()) {
        index += 1;
        continue;
      }

      var fence = /^\\s{0,3}(```|~~~)/.exec(line);
      if (fence) {
        var marker = fence[1];
        var code = [];
        index += 1;
        while (index < lines.length && lines[index].trim().indexOf(marker) !== 0) {
          code.push(lines[index]);
          index += 1;
        }
        if (index < lines.length) { index += 1; }
        blocks.push({ type: "code", text: code.join("\\n") });
        continue;
      }

      var heading = /^\\s{0,3}(#{1,6})\\s+(.*)$/.exec(line);
      if (heading) {
        blocks.push({
          type: "heading",
          level: heading[1].length,
          children: parseInline(heading[2].replace(/\\s+#+\\s*$/, ""))
        });
        index += 1;
        continue;
      }

      if (/^\\s{0,3}([-*_])(\\s*\\1){2,}\\s*$/.test(line)) {
        blocks.push({ type: "hr" });
        index += 1;
        continue;
      }

      if (/^\\s{0,3}>/.test(line)) {
        var quoted = [];
        while (index < lines.length && /^\\s{0,3}>/.test(lines[index])) {
          quoted.push(lines[index].replace(/^\\s{0,3}>\\s?/, ""));
          index += 1;
        }
        var inner = quoted.join("\\n");
        if (level < MAX_QUOTE_DEPTH) {
          blocks.push({ type: "quote", children: parseMarkdown(inner, level + 1) });
        } else {
          blocks.push({ type: "paragraph", children: parseInline(inner) });
        }
        continue;
      }

      var listMarker = /^\\s{0,3}([-*+]|\\d+[.)])\\s+/.exec(line);
      if (listMarker) {
        var ordered = /\\d/.test(listMarker[1]);
        var items = [];
        while (index < lines.length) {
          var itemMarker = /^\\s{0,3}([-*+]|\\d+[.)])\\s+(.*)$/.exec(lines[index]);
          if (!itemMarker) { break; }
          var itemText = itemMarker[2];
          index += 1;
          while (index < lines.length && lines[index].trim() &&
                 /^\\s+/.test(lines[index]) && !isBlockStart(lines[index])) {
            itemText += "\\n" + lines[index].trim();
            index += 1;
          }
          items.push(parseInline(itemText));
        }
        blocks.push({ type: "list", ordered: ordered, items: items });
        continue;
      }

      var paragraph = [line];
      index += 1;
      while (index < lines.length && lines[index].trim() &&
             !isBlockStart(lines[index])) {
        paragraph.push(lines[index]);
        index += 1;
      }
      blocks.push({ type: "paragraph", children: parseInline(paragraph.join("\\n")) });
    }
    return blocks;
  }
  // </markdown-parser>

  function renderInline(nodes, parent) {
    nodes.forEach(function (node) {
      if (node.type === "text") {
        parent.appendChild(document.createTextNode(node.text));
        return;
      }
      if (node.type === "br") {
        parent.appendChild(document.createElement("br"));
        return;
      }
      if (node.type === "code") {
        var code = document.createElement("code");
        code.textContent = node.text;
        parent.appendChild(code);
        return;
      }
      if (node.type === "strong" || node.type === "em") {
        var wrapper = document.createElement(node.type);
        renderInline(node.children, wrapper);
        parent.appendChild(wrapper);
        return;
      }
      if (node.type === "link") {
        var anchor = document.createElement("a");
        anchor.href = node.href;
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
        renderInline(node.children, anchor);
        parent.appendChild(anchor);
      }
    });
  }

  function renderBlocks(blocks, parent) {
    blocks.forEach(function (block) {
      if (block.type === "paragraph") {
        var paragraph = document.createElement("p");
        renderInline(block.children, paragraph);
        parent.appendChild(paragraph);
        return;
      }
      if (block.type === "heading") {
        var heading = document.createElement("h" + block.level);
        renderInline(block.children, heading);
        parent.appendChild(heading);
        return;
      }
      if (block.type === "code") {
        var pre = document.createElement("pre");
        var code = document.createElement("code");
        code.textContent = block.text;
        pre.appendChild(code);
        parent.appendChild(pre);
        return;
      }
      if (block.type === "quote") {
        var quote = document.createElement("blockquote");
        renderBlocks(block.children, quote);
        parent.appendChild(quote);
        return;
      }
      if (block.type === "list") {
        var list = document.createElement(block.ordered ? "ol" : "ul");
        block.items.forEach(function (item) {
          var entry = document.createElement("li");
          renderInline(item, entry);
          list.appendChild(entry);
        });
        parent.appendChild(list);
        return;
      }
      if (block.type === "hr") {
        parent.appendChild(document.createElement("hr"));
      }
    });
  }

  function renderMarkdown(text) {
    var fragment = document.createDocumentFragment();
    renderBlocks(parseMarkdown(text, 0), fragment);
    return fragment;
  }

  function formatTime(ms) {
    if (!ms) { return ""; }
    var date = new Date(ms);
    if (isNaN(date.getTime())) { return ""; }
    return date.toLocaleString();
  }

  function isAtBottom() {
    return messagesBox.scrollHeight - messagesBox.scrollTop - messagesBox.clientHeight < 32;
  }

  function scrollToBottom() {
    messagesBox.scrollTop = messagesBox.scrollHeight;
    hintBox.hidden = true;
  }

  function render(messages) {
    var key = JSON.stringify(messages);
    if (key === lastKey) { return; }
    var first = lastKey === "";
    lastKey = key;
    var follow = first || isAtBottom();
    var previousTop = messagesBox.scrollTop;
    messagesBox.textContent = "";
    if (!messages.length) {
      var empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = "No messages yet.";
      messagesBox.appendChild(empty);
      hintBox.hidden = true;
      return;
    }
    messages.forEach(function (message) {
      var failed = message.delivery === "failed";
      var item = document.createElement("div");
      item.className = "message";
      if (failed) { item.className += " undelivered"; }
      var sourceClass = SOURCE_CLASSES[message.source];
      if (sourceClass) { item.className += " " + sourceClass; }
      if (USER_SOURCES[message.source]) { item.className += " user-source"; }
      var meta = document.createElement("span");
      meta.className = "meta";
      function appendLabel(name, value, className) {
        var label = document.createElement("span");
        label.className = "label " + className;
        label.textContent = name + ": " + (value || "unknown");
        meta.appendChild(label);
      }
      appendLabel("source", message.source, "label-source");
      appendLabel("destination", message.destination, "label-destination");
      appendLabel("kind", message.kind, "label-kind");
      if (message.id) {
        appendLabel("id / 编号", "#" + message.id, "label-id");
      }
      if (message.direction) {
        appendLabel("direction", message.direction, "label-secondary");
      }
      if (message.delivery) {
        appendLabel("delivery", message.delivery, "label-secondary");
      }
      var time = document.createElement("span");
      time.className = "time";
      time.textContent = formatTime(message.timestamp_ms);
      meta.appendChild(time);
      var body = document.createElement("div");
      body.className = "body";
      body.appendChild(renderMarkdown(message.text || ""));
      item.appendChild(meta);
      item.appendChild(body);
      messagesBox.appendChild(item);
    });
    if (follow) {
      scrollToBottom();
      return;
    }
    messagesBox.scrollTop = previousTop;
    hintBox.hidden = false;
  }

  function refresh() {
    fetch("api/messages", { cache: "no-store" })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) {
          stateBox.textContent = payload.error || "bridge unavailable";
          return;
        }
        stateBox.textContent = payload.logged_in ? "connected" : "bridge not logged in";
        render(payload.messages || []);
      })
      .catch(function (error) {
        stateBox.textContent = "im_web channel unreachable: " + error;
      });
  }

  textBox.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) { return; }
    event.preventDefault();
    form.requestSubmit();
  });

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    var text = textBox.value;
    if (!text.trim()) { return; }
    noticeBox.textContent = "sending…";
    fetch("api/send", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Requested-With": "topsailai-weixin-im-web"
      },
      body: JSON.stringify({ text: text })
    })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) {
          noticeBox.textContent = payload.error || "send failed";
          return;
        }
        textBox.value = "";
        noticeBox.textContent = "sent";
        refresh();
      })
      .catch(function (error) {
        noticeBox.textContent = "send failed: " + error;
      });
  });

  function sendFile(file) {
    return fetch("api/media?name=" + encodeURIComponent(file.name), {
      method: "POST",
      headers: {
        "Content-Type": "application/octet-stream",
        "X-Requested-With": "topsailai-weixin-im-web"
      },
      body: file
    })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) {
          throw new Error(payload.error || "send failed");
        }
        return payload;
      });
  }

  mediaForm.addEventListener("submit", function (event) {
    event.preventDefault();
    var files = Array.prototype.slice.call(fileBox.files || []);
    if (!files.length) { return; }
    var index = 0;
    function next() {
      if (index >= files.length) {
        fileBox.value = "";
        noticeBox.textContent = "sent " + files.length + " file(s)";
        refresh();
        return;
      }
      var file = files[index];
      index += 1;
      noticeBox.textContent = "sending " + file.name + "…";
      sendFile(file)
        .then(next)
        .catch(function (error) {
          noticeBox.textContent = "send failed: " + error.message;
        });
    }
    next();
  });

  hintBox.addEventListener("click", function () {
    scrollToBottom();
  });

  messagesBox.addEventListener("scroll", function () {
    if (isAtBottom()) { hintBox.hidden = true; }
  });

  refresh();
  setInterval(refresh, 2000);
})();
</script>
</body>
</html>
"""


def render_page() -> str:
    """Return the page document.

    Returns:
        str: The complete HTML page.
    """
    return PAGE_HTML.replace("__TITLE__", PAGE_TITLE)
