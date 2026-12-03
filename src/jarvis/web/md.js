/* A small, safe markdown renderer for replies.
 *
 * Builds DOM nodes directly and never touches innerHTML, so model output can
 * not inject markup. Covers what assistants actually write: headings, lists
 * (nested, ordered, task), fenced code with a copy button, inline code, bold,
 * italic, strikethrough, links, blockquotes, tables and rules. Single newlines
 * inside a paragraph are kept as line breaks, because chat replies use them.
 */

(function () {
  "use strict";

  function node(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function safeUrl(raw) {
    const url = String(raw || "").trim();
    return /^(https?:|mailto:)/i.test(url) ? url : "";
  }

  // -- inline ---------------------------------------------------------

  const INLINE = [
    { kind: "code", re: /`([^`\n]+)`/ },
    { kind: "link", re: /\[([^\]\n]+)\]\(([^)\s]+)\)/ },
    { kind: "bold", re: /\*\*([^*\n](?:[^\n]*?[^*\n])?)\*\*|__([^_\n](?:[^\n]*?[^_\n])?)__/ },
    { kind: "strike", re: /~~([^~\n]+)~~/ },
    { kind: "em", re: /(?:^|(?<=[\s(]))\*([^*\s][^*\n]*?)\*(?=[\s.,;:!?)]|$)|(?:^|(?<=[\s(]))_([^_\s][^_\n]*?)_(?=[\s.,;:!?)]|$)/ },
    { kind: "url", re: /https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"]/ },
  ];

  function inline(text, parent) {
    let rest = text;
    while (rest) {
      let best = null;
      for (const rule of INLINE) {
        const m = rule.re.exec(rest);
        if (m && (best === null || m.index < best.m.index)) best = { rule, m };
      }
      if (!best) {
        parent.appendChild(document.createTextNode(rest));
        return;
      }
      const { rule, m } = best;
      if (m.index) parent.appendChild(document.createTextNode(rest.slice(0, m.index)));
      if (rule.kind === "code") {
        parent.appendChild(node("code", null, m[1]));
      } else if (rule.kind === "link" || rule.kind === "url") {
        const href = safeUrl(rule.kind === "link" ? m[2] : m[0]);
        if (href) {
          const a = node("a");
          a.href = href;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          // A bare URL is its own text; parsing it again would match forever.
          if (rule.kind === "url") a.textContent = m[0];
          else inline(m[1], a);
          parent.appendChild(a);
        } else if (rule.kind === "url") {
          parent.appendChild(document.createTextNode(m[0]));
        } else {
          inline(m[1], parent);
        }
      } else {
        const tag = { bold: "strong", strike: "del", em: "em" }[rule.kind];
        const wrap = node(tag);
        inline(m[1] || m[2] || "", wrap);
        parent.appendChild(wrap);
      }
      rest = rest.slice(m.index + m[0].length);
    }
  }

  function paragraph(lines) {
    const p = node("p");
    lines.forEach((line, i) => {
      if (i) p.appendChild(node("br"));
      inline(line, p);
    });
    return p;
  }

  // -- blocks ---------------------------------------------------------

  const FENCE = /^\s{0,3}(```+|~~~+)\s*([\w+#.-]*)/;
  const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
  const RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
  const ITEM = /^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/;
  const QUOTE = /^\s{0,3}>\s?(.*)$/;
  const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

  function codeBlock(lang, code) {
    const box = node("div", "codeblock");
    const head = node("div", "codehead");
    head.appendChild(node("span", "lang", lang || "text"));
    const copy = node("button", "copy", "copy");
    copy.type = "button";
    copy.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (navigator.clipboard) navigator.clipboard.writeText(code).catch(() => {});
      copy.textContent = "copied";
      setTimeout(() => (copy.textContent = "copy"), 1200);
    });
    head.appendChild(copy);
    const pre = node("pre");
    const c = node("code", lang ? `lang-${lang}` : null, code);
    pre.appendChild(c);
    box.append(head, pre);
    return box;
  }

  function splitRow(line) {
    let row = line.trim();
    if (row.startsWith("|")) row = row.slice(1);
    if (row.endsWith("|")) row = row.slice(0, -1);
    return row.split("|").map((cell) => cell.trim());
  }

  function table(lines) {
    const wrap = node("div", "tablewrap");
    const t = node("table");
    const head = node("thead");
    const hr = node("tr");
    for (const cell of splitRow(lines[0])) {
      const th = node("th");
      inline(cell, th);
      hr.appendChild(th);
    }
    head.appendChild(hr);
    const body = node("tbody");
    for (const line of lines.slice(2)) {
      const tr = node("tr");
      for (const cell of splitRow(line)) {
        const td = node("td");
        inline(cell, td);
        tr.appendChild(td);
      }
      body.appendChild(tr);
    }
    t.append(head, body);
    wrap.appendChild(t);
    return wrap;
  }

  function list(lines, start) {
    // lines[start] is an item; gather the items at this indent and their children.
    const first = ITEM.exec(lines[start]);
    const indent = first[1].length;
    const ordered = /\d/.test(first[2]);
    const el = node(ordered ? "ol" : "ul");
    if (ordered) {
      const n = parseInt(first[2], 10);
      if (n !== 1) el.start = n;
    }
    let i = start;
    let current = null;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) {
        // A blank line ends the list unless the next line continues it.
        const next = lines[i + 1];
        if (next && (ITEM.test(next) || /^\s{2,}\S/.test(next))) {
          i++;
          continue;
        }
        break;
      }
      const m = ITEM.exec(line);
      if (m && m[1].length === indent) {
        current = node("li");
        let text = m[3];
        const task = /^\[([ xX])\]\s+(.*)$/.exec(text);
        if (task) {
          current.className = "task" + (task[1] === " " ? "" : " done");
          current.appendChild(node("span", "box", task[1] === " " ? "□" : "■"));
          text = task[2];
        }
        const span = node("span");
        inline(text, span);
        current.appendChild(span);
        el.appendChild(current);
        i++;
      } else if (m && m[1].length > indent && current) {
        const [child, next] = list(lines, i);
        current.appendChild(child);
        i = next;
      } else if (current && /^\s+\S/.test(line) && !m) {
        current.appendChild(node("br"));
        inline(line.trim(), current);
        i++;
      } else {
        break;
      }
    }
    return [el, i];
  }

  function blocks(lines) {
    const frag = document.createDocumentFragment();
    let i = 0;
    let para = [];
    const flush = () => {
      if (para.length) frag.appendChild(paragraph(para));
      para = [];
    };
    while (i < lines.length) {
      const line = lines[i];
      let m;
      if ((m = FENCE.exec(line))) {
        flush();
        const fence = m[1];
        const body = [];
        i++;
        while (i < lines.length && !lines[i].trim().startsWith(fence)) body.push(lines[i++]);
        i++; // the closing fence (or the end of the text)
        frag.appendChild(codeBlock(m[2], body.join("\n")));
        continue;
      }
      if (!line.trim()) {
        flush();
        i++;
        continue;
      }
      if ((m = HEADING.exec(line))) {
        flush();
        const level = Math.min(6, m[1].length + 2); // h3..h6 inside a chat bubble
        const h = node(`h${level}`);
        inline(m[2], h);
        frag.appendChild(h);
        i++;
        continue;
      }
      if (RULE.test(line)) {
        flush();
        frag.appendChild(node("hr"));
        i++;
        continue;
      }
      if (QUOTE.test(line)) {
        flush();
        const inner = [];
        while (i < lines.length && (m = QUOTE.exec(lines[i]))) {
          inner.push(m[1]);
          i++;
        }
        const q = node("blockquote");
        q.appendChild(blocks(inner));
        frag.appendChild(q);
        continue;
      }
      if (line.includes("|") && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1])) {
        flush();
        const rows = [];
        while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(lines[i++]);
        frag.appendChild(table(rows));
        continue;
      }
      if (ITEM.test(line)) {
        flush();
        const [el, next] = list(lines, i);
        frag.appendChild(el);
        i = next;
        continue;
      }
      para.push(line);
      i++;
    }
    flush();
    return frag;
  }

  function render(text) {
    const root = node("div", "md");
    root.appendChild(blocks(String(text || "").replace(/\r\n?/g, "\n").split("\n")));
    return root;
  }

  window.renderMarkdown = render;
})();
