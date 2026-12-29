'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-29
Purpose: Hold the pure Markdown parser block of the im_web page script.
'''

PAGE_PARSER = r'''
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

  // A list marker carries its own indentation, so a nested list can be told
  // apart from a sibling item. The top-level check stays at three spaces, the
  // CommonMark limit, while a nested marker may be indented further.
  function listMarkerOf(line) {
    var match = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/.exec(line);
    if (!match) { return null; }
    return {
      indent: match[1].length,
      ordered: /\d/.test(match[2]),
      text: match[3]
    };
  }

  // A pipe table row is split on the pipes that are not escaped, and the outer
  // pipes are optional, so `a | b` and `| a | b |` describe the same row.
  function splitTableRow(line) {
    var trimmed = line.trim();
    if (trimmed.charAt(0) === "|") { trimmed = trimmed.slice(1); }
    if (trimmed.charAt(trimmed.length - 1) === "|") {
      trimmed = trimmed.slice(0, -1);
    }
    return trimmed.split("|").map(function (cell) { return cell.trim(); });
  }

  function isTableDelimiter(line) {
    if (line.indexOf("-") === -1) { return false; }
    var cells = splitTableRow(line);
    if (!cells.length) { return false; }
    for (var index = 0; index < cells.length; index += 1) {
      if (!/^:?-+:?$/.test(cells[index])) { return false; }
    }
    return true;
  }

  function isTableStart(lines, index) {
    return lines[index].indexOf("|") !== -1 &&
      index + 1 < lines.length &&
      isTableDelimiter(lines[index + 1]);
  }

  function tableAlignment(cell) {
    var left = cell.charAt(0) === ":";
    var right = cell.charAt(cell.length - 1) === ":";
    if (left && right) { return "center"; }
    if (right) { return "right"; }
    if (left) { return "left"; }
    return "";
  }

  // One list block is read by indentation: a marker at the base indent starts a
  // sibling item, a deeper marker starts a nested list inside the current item,
  // and an indented non-marker line continues the current item's text.
  function parseListBlock(lines, startIndex) {
    var base = listMarkerOf(lines[startIndex]);
    var items = [];
    var current = null;
    var index = startIndex;
    while (index < lines.length) {
      var line = lines[index];
      if (!line.trim()) { break; }
      var marker = listMarkerOf(line);
      // A marker shallower than this block's base indent belongs to an outer
      // list, so the nested block ends here instead of swallowing it.
      if (marker && marker.indent < base.indent) { break; }
      if (marker && marker.indent === base.indent) {
        if (marker.ordered !== base.ordered) { break; }
        current = { children: [], sublists: [] };
        items.push(current);
        current.text = marker.text;
        index += 1;
        continue;
      }
      if (marker && marker.indent > base.indent) {
        var nested = parseListBlock(lines, index);
        current.sublists.push(nested.block);
        index = nested.next;
        continue;
      }
      if (/^\s+/.test(line) && !isBlockStart(line)) {
        current.text += "\n" + line.trim();
        index += 1;
        continue;
      }
      break;
    }
    items.forEach(function (item) {
      item.children = parseInline(item.text);
      delete item.text;
    });
    return {
      block: { type: "list", ordered: base.ordered, items: items },
      next: index
    };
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
        var parsedList = parseListBlock(lines, index);
        blocks.push(parsedList.block);
        index = parsedList.next;
        continue;
      }

      if (isTableStart(lines, index)) {
        var header = splitTableRow(line);
        var alignments = splitTableRow(lines[index + 1]).map(tableAlignment);
        var rows = [];
        index += 2;
        while (index < lines.length && lines[index].trim() &&
               lines[index].indexOf("|") !== -1) {
          rows.push(splitTableRow(lines[index]).map(function (cell) {
            return parseInline(cell);
          }));
          index += 1;
        }
        blocks.push({
          type: "table",
          header: header.map(function (cell) { return parseInline(cell); }),
          alignments: alignments,
          rows: rows
        });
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
'''
