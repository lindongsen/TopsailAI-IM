'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: Hold the self-contained im_web browser application script.
'''

PAGE_SCRIPT = r'''
(function () {
  "use strict";

  var messagesBox = document.getElementById("messages");
  var stateBox = document.getElementById("state");
  var noticeBox = document.getElementById("notice");
  var form = document.getElementById("send-form");
  var textBox = document.getElementById("text");
  var fileBox = document.getElementById("file");
  var attachmentsBox = document.getElementById("attachments");
  var quotePreview = document.getElementById("quote-preview");
  var quoteText = document.getElementById("quote-text");
  var quoteClear = document.getElementById("quote-clear");
  var ledgerTree = document.getElementById("ledger-tree");
  var ledgerRefresh = document.getElementById("ledger-refresh");
  var ledgerModal = document.getElementById("ledger-modal");
  var ledgerModalTitle = document.getElementById("ledger-modal-title");
  var ledgerModalClose = document.getElementById("ledger-modal-close");
  var ledgerDocument = document.getElementById("ledger-document");
  var selectedFiles = [];
  var selectedQuote = null;
  var messages = [];
  var lastKey = "";
  var hintBox = document.getElementById("scroll-hint");
  var sessionFilter = document.getElementById("session-filter");
  // The session filter is a plain text box: an empty value shows every
  // session, and a non-empty value narrows the list to that one session.
  function sessionQuery() {
    var value = sessionFilter && sessionFilter.value ? sessionFilter.value.trim() : "";
    return value ? "session_id=" + encodeURIComponent(value) : "";
  }
  function queryString(parts) {
    var kept = parts.filter(function (part) { return !!part; });
    return kept.length ? "?" + kept.join("&") : "";
  }
  // A message whose source belongs to the user sits on the right, and the
  // bubble background colour names the source instead of the small label text.
  var USER_SOURCES = { user_wechat: true, im_web: true };
  var SOURCE_CLASSES = {
    user_wechat: "source-user-wechat",
    im_web: "source-im-web",
    agent: "source-agent",
    scheduler: "source-scheduler",
    hook: "source-hook",
    system: "source-system",
    command: "source-command"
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
    if (/\s/.test(text.charAt(open))) { return null; }
    if (delimiter.charAt(0) === "_" && isWordChar(text.charAt(start - 1))) {
      return null;
    }
    var close = text.indexOf(delimiter, open);
    while (close !== -1) {
      if (close > open && !/\s/.test(text.charAt(close - 1))) {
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
      if (character === "\n") {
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
    return /^\s{0,3}(```|~~~)/.test(line) ||
      /^\s{0,3}#{1,6}\s+/.test(line) ||
      /^\s{0,3}>/.test(line) ||
      /^\s{0,3}([-*+]|\d+[.)])\s+/.test(line) ||
      /^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line);
  }

  function parseMarkdown(text, depth) {
    var level = depth || 0;
    var lines = String(text == null ? "" : text).replace(/\r\n?/g, "\n").split("\n");
    var blocks = [];
    var index = 0;

    while (index < lines.length) {
      var line = lines[index];
      if (!line.trim()) {
        index += 1;
        continue;
      }

      var fence = /^\s{0,3}(```|~~~)/.exec(line);
      if (fence) {
        var marker = fence[1];
        var code = [];
        index += 1;
        while (index < lines.length && lines[index].trim().indexOf(marker) !== 0) {
          code.push(lines[index]);
          index += 1;
        }
        if (index < lines.length) { index += 1; }
        blocks.push({ type: "code", text: code.join("\n") });
        continue;
      }

      var heading = /^\s{0,3}(#{1,6})\s+(.*)$/.exec(line);
      if (heading) {
        blocks.push({
          type: "heading",
          level: heading[1].length,
          children: parseInline(heading[2].replace(/\s+#+\s*$/, ""))
        });
        index += 1;
        continue;
      }

      if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) {
        blocks.push({ type: "hr" });
        index += 1;
        continue;
      }

      if (/^\s{0,3}>/.test(line)) {
        var quoted = [];
        while (index < lines.length && /^\s{0,3}>/.test(lines[index])) {
          quoted.push(lines[index].replace(/^\s{0,3}>\s?/, ""));
          index += 1;
        }
        var inner = quoted.join("\n");
        if (level < MAX_QUOTE_DEPTH) {
          blocks.push({ type: "quote", children: parseMarkdown(inner, level + 1) });
        } else {
          blocks.push({ type: "paragraph", children: parseInline(inner) });
        }
        continue;
      }

      var listMarker = /^\s{0,3}([-*+]|\d+[.)])\s+/.exec(line);
      if (listMarker) {
        var ordered = /\d/.test(listMarker[1]);
        var items = [];
        while (index < lines.length) {
          var itemMarker = /^\s{0,3}([-*+]|\d+[.)])\s+(.*)$/.exec(lines[index]);
          if (!itemMarker) { break; }
          var itemText = itemMarker[2];
          index += 1;
          while (index < lines.length && lines[index].trim() &&
                 /^\s+/.test(lines[index]) && !isBlockStart(lines[index])) {
            itemText += "\n" + lines[index].trim();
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
      blocks.push({ type: "paragraph", children: parseInline(paragraph.join("\n")) });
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
    return isNaN(date.getTime()) ? "" : date.toLocaleString();
  }

  // The fallback key names one message by its content when no persisted id is
  // available. A read that carries ids and a read that does not describe the
  // same message, so the two keys must be compared against each other: without
  // this, the same message renders twice, once with its id and once without.
  function messageFallbackKey(message) {
    return [message.timestamp_ms, message.source, message.text].join("|");
  }

  function mergeMessages(incoming, prepend) {
    var knownIds = {};
    var knownFallbacks = {};
    var knownIdlessFallbacks = {};
    messages.forEach(function (message) {
      if (message.id) {
        knownIds[message.id] = true;
        knownFallbacks[messageFallbackKey(message)] = true;
      } else {
        knownIdlessFallbacks[messageFallbackKey(message)] = true;
      }
    });
    var fresh = (incoming || []).filter(function (message) {
      var fallback = messageFallbackKey(message);
      if (message.id) {
        if (knownIds[message.id] || knownIdlessFallbacks[fallback]) { return false; }
        knownIds[message.id] = true;
        knownFallbacks[fallback] = true;
        return true;
      }
      if (knownIdlessFallbacks[fallback] || knownFallbacks[fallback]) { return false; }
      knownIdlessFallbacks[fallback] = true;
      return true;
    });
    messages = prepend ? fresh.concat(messages) : messages.concat(fresh);
    messages.sort(function (left, right) {
      if (left.id && right.id) { return left.id - right.id; }
      return (left.timestamp_ms || 0) - (right.timestamp_ms || 0);
    });
  }

  function quoteParts(text) {
    var match = new RegExp("^\\[Quoted message\\]\\n([\\s\\S]*?)\\n\\[End quote\\]\\n\\n([\\s\\S]*)$").exec(text || "");
    return match ? { quoted: match[1], reply: match[2] } : null;
  }

  function summary(text) {
    var compact = String(text || "").replace(/\s+/g, " ").trim();
    return compact.length > 180 ? compact.slice(0, 177) + "…" : compact;
  }

  function isAtBottom() {
    return messagesBox.scrollHeight - messagesBox.scrollTop - messagesBox.clientHeight < 32;
  }

  function scrollToBottom() {
    messagesBox.scrollTop = messagesBox.scrollHeight;
    hintBox.hidden = true;
  }

  function chooseQuote(message) {
    selectedQuote = message;
    quoteText.textContent = summary(message.text);
    quotePreview.hidden = false;
    if (textBox.focus) { textBox.focus(); }
  }

  function render(current) {
    var key = JSON.stringify(current);
    if (key === lastKey) { return; }
    var first = lastKey === "";
    lastKey = key;
    var follow = first || isAtBottom();
    var previousTop = messagesBox.scrollTop;
    messagesBox.textContent = "";
    if (!current.length) {
      var empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = "No messages yet.";
      messagesBox.appendChild(empty);
      return;
    }
    current.forEach(function (message) {
      var item = document.createElement("div");
      item.className = "message";
      if (message.delivery === "failed") { item.className += " undelivered"; }
      if (SOURCE_CLASSES[message.source]) { item.className += " " + SOURCE_CLASSES[message.source]; }
      if (USER_SOURCES[message.source]) { item.className += " user-source"; }
      var meta = document.createElement("span");
      meta.className = "meta";
      function appendLabel(name, value, className) {
        var label = document.createElement("span");
        label.className = "label " + className;
        label.textContent = (name ? name + ": " : "") + (value || "unknown");
        meta.appendChild(label);
      }
      if (message.id) { appendLabel("", "#" + message.id, "label-id"); }
      appendLabel("source", message.source, "label-source");
      appendLabel("destination", message.destination, "label-destination");
      appendLabel("kind", message.kind, "label-kind");
      if (message.direction) { appendLabel("direction", message.direction, "label-secondary"); }
      if (message.delivery) { appendLabel("delivery", message.delivery, "label-secondary"); }
      var time = document.createElement("span");
      time.className = "time";
      time.textContent = formatTime(message.timestamp_ms);
      meta.appendChild(time);
      var quoteButton = document.createElement("button");
      quoteButton.type = "button";
      quoteButton.className = "quote-action";
      quoteButton.textContent = "Quote";
      quoteButton.addEventListener("click", function () { chooseQuote(message); });
      meta.appendChild(quoteButton);
      var body = document.createElement("div");
      body.className = "body";
      var parts = quoteParts(message.text);
      if (parts) {
        var quoted = document.createElement("div");
        quoted.className = "quoted-summary";
        quoted.textContent = summary(parts.quoted);
        body.appendChild(quoted);
        body.appendChild(renderMarkdown(parts.reply));
      } else {
        body.appendChild(renderMarkdown(message.text || ""));
      }
      item.appendChild(meta);
      item.appendChild(body);
      messagesBox.appendChild(item);
    });
    if (follow) { scrollToBottom(); return; }
    messagesBox.scrollTop = previousTop;
    hintBox.hidden = false;
  }

  function cursor(name) {
    if (!messages.length) { return ""; }
    var message = name === "before_id" ? messages[0] : messages[messages.length - 1];
    return message.id ? name + "=" + encodeURIComponent(message.id) : "";
  }

  function refresh(initial) {
    var suffix = queryString([initial ? "" : cursor("after_id"), sessionQuery()]);
    fetch("api/messages" + suffix, { cache: "no-store" })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) { stateBox.textContent = payload.error || "bridge unavailable"; return; }
        if (payload.durable) {
          stateBox.textContent = "listener down — showing stored history";
        } else {
          stateBox.textContent = payload.logged_in === false ? "bridge not logged in" : "connected";
        }
        mergeMessages(payload.messages || [], false);
        render(messages);
      })
      .catch(function (error) { stateBox.textContent = "im_web channel unreachable: " + error; });
  }

  var loadingOlder = false;

  function loadOlder() {
    if (loadingOlder) { return; }
    var suffix = queryString([cursor("before_id"), sessionQuery()]);
    if (!suffix) { return; }
    loadingOlder = true;
    var previousHeight = messagesBox.scrollHeight;
    fetch("api/messages" + suffix, { cache: "no-store" })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) { return; }
        mergeMessages(payload.messages || [], true);
        render(messages);
        messagesBox.scrollTop = messagesBox.scrollHeight - previousHeight;
      })
      .catch(function () {})
      .then(function () { loadingOlder = false; });
  }

  function renderAttachments() {
    attachmentsBox.textContent = "";
    selectedFiles.forEach(function (file, index) {
      var chip = document.createElement("span");
      chip.className = "attachment";
      chip.textContent = file.name + " ";
      var remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "×";
      remove.addEventListener("click", function () {
        selectedFiles.splice(index, 1);
        renderAttachments();
      });
      chip.appendChild(remove);
      attachmentsBox.appendChild(chip);
    });
  }

  function sendFile(file) {
    return fetch("api/media?name=" + encodeURIComponent(file.name), {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream", "X-Requested-With": "topsailai-weixin-im-web" },
      body: file
    }).then(function (response) { return response.json(); }).then(function (payload) {
      if (!payload.ok) { throw new Error(payload.error || "send failed"); }
    });
  }

  function sendText(text) {
    if (!text.trim()) { return Promise.resolve(); }
    return fetch("api/send", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "topsailai-weixin-im-web" },
      body: JSON.stringify({ text: text })
    }).then(function (response) { return response.json(); }).then(function (payload) {
      if (!payload.ok) { throw new Error(payload.error || "send failed"); }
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
    if (selectedQuote && text.trim()) {
      text = "[Quoted message]\n" + selectedQuote.text + "\n[End quote]\n\n" + text;
    }
    if (!text.trim() && !selectedFiles.length) { return; }
    noticeBox.textContent = "sending…";
    var chain = Promise.resolve();
    selectedFiles.slice().forEach(function (file) { chain = chain.then(function () { return sendFile(file); }); });
    chain.then(function () { return sendText(text); }).then(function () {
      textBox.value = "";
      selectedFiles = [];
      selectedQuote = null;
      quotePreview.hidden = true;
      fileBox.value = "";
      renderAttachments();
      noticeBox.textContent = "sent";
      refresh(false);
    }).catch(function (error) { noticeBox.textContent = "send failed: " + error.message; });
  });

  fileBox.addEventListener("change", function () {
    selectedFiles = selectedFiles.concat(Array.prototype.slice.call(fileBox.files || []));
    fileBox.value = "";
    renderAttachments();
  });
  quoteClear.addEventListener("click", function () { selectedQuote = null; quotePreview.hidden = true; });
  hintBox.addEventListener("click", scrollToBottom);
  messagesBox.addEventListener("scroll", function () {
    if (messagesBox.scrollTop <= 0) { loadOlder(); }
    if (isAtBottom()) { hintBox.hidden = true; }
  });

  function closeLedgerModal() {
    ledgerModal.hidden = true;
    ledgerModalTitle.textContent = "";
    ledgerDocument.textContent = "";
  }

  function showLedgerDocument(name, content) {
    ledgerModalTitle.textContent = name;
    ledgerDocument.textContent = "";
    ledgerDocument.appendChild(renderMarkdown(content));
    ledgerModal.hidden = false;
  }

  function showLedgerError(name, message) {
    ledgerModalTitle.textContent = name;
    ledgerDocument.textContent = message;
    ledgerModal.hidden = false;
  }

  function loadLedgerFolder(path, parent) {
    fetch("api/ledger/tree?path=" + encodeURIComponent(path), { cache: "no-store" })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) { parent.textContent = payload.error || "Ledger unavailable"; return; }
        parent.textContent = "";
        (payload.entries || []).forEach(function (entry) {
          var row = document.createElement("div");
          var button = document.createElement("button");
          button.type = "button";
          button.textContent = (entry.folder ? "> " : "") + entry.name;
          var childPath = path === "." ? entry.name : path + "/" + entry.name;
          var children = null;
          button.addEventListener("click", function () {
            if (entry.folder) {
              if (children) {
                children.textContent = "";
                row.removeChild(children);
                children = null;
                return;
              }
              children = document.createElement("div");
              children.className = "ledger-children";
              row.appendChild(children);
              loadLedgerFolder(childPath, children);
            } else {
              fetch("api/ledger/file?path=" + encodeURIComponent(childPath), { cache: "no-store" })
                .then(function (response) { return response.json(); })
                .then(function (documentPayload) {
                  if (!documentPayload.ok) {
                    showLedgerError(entry.name, documentPayload.error || "Ledger unavailable");
                    return;
                  }
                  showLedgerDocument(entry.name, documentPayload.content);
                });
            }
          });
          row.appendChild(button);
          parent.appendChild(row);
        });
      });
  }

  try {
    var savedHeight = localStorage.getItem("topsailai-weixin-im-web-composer-height");
    if (savedHeight && textBox.style) { textBox.style.height = savedHeight; }
    textBox.addEventListener("mouseup", function () {
      if (textBox.style && textBox.style.height) { localStorage.setItem("topsailai-weixin-im-web-composer-height", textBox.style.height); }
    });
  } catch (ignored) {}
  // Changing the session filter starts a fresh list: the cursor belongs to the
  // previous selection, so it is dropped and the first read has no after_id.
  if (sessionFilter) {
    sessionFilter.addEventListener("change", function () {
      messages = [];
      lastKey = "";
      messagesBox.textContent = "";
      refresh(true);
    });
  }
  if (ledgerRefresh) {
    ledgerRefresh.addEventListener("click", function () {
      loadLedgerFolder(".", ledgerTree);
    });
  }
  if (ledgerModalClose) {
    ledgerModalClose.addEventListener("click", closeLedgerModal);
  }
  if (ledgerModal) {
    ledgerModal.addEventListener("click", function (event) {
      if (event.target === ledgerModal) { closeLedgerModal(); }
    });
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && ledgerModal && !ledgerModal.hidden) { closeLedgerModal(); }
  });
  refresh(true);
  loadLedgerFolder(".", ledgerTree);
  setInterval(function () { refresh(false); }, 2000);
})();
'''
