/* ==========================================================================
   报告排版引擎 —— 把后端产出的 Markdown 报告解析成 React 节点。

   为什么不用 innerHTML：报告正文来自模型输出，属于不可信内容。解析成 React 元素树
   之后，任何文本都只会成为文本节点，不存在"模型输出一段 HTML 就执行"的路径。

   支持的语法（与 finalize / draft 节点的输出体例一一对应）：
     # ## ### ####   标题          > 引用块（可含列表）
     | a | b |       表格          - / * / 1. 列表（含缩进续行与一层嵌套）
     ---             分隔线        **粗** *楷* `代码` 行内标记
   ========================================================================== */
(function (global) {
  "use strict";

  var h = React.createElement;

  var RE_HR = /^\s*-{3,}\s*$/;
  var RE_HEAD = /^(#{1,4})\s+(.+?)\s*#*\s*$/;
  var RE_QUOTE = /^\s*>\s?/;
  var RE_UL = /^(\s*)[-*+]\s+(.*)$/;
  var RE_OL = /^(\s*)(\d+)[.)]\s+(.*)$/;
  var RE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
  var RE_INLINE = /(\*\*[^*\n]+\*\*|\*[^*\n]+\*|`[^`\n]+`)/g;

  function isList(line) { return RE_UL.test(line) || RE_OL.test(line); }
  function isOrdered(line) { return !RE_UL.test(line) && RE_OL.test(line); }
  function indentOf(line) { var m = line.match(/^\s*/); return m ? m[0].length : 0; }
  function isTableStart(line, next) {
    return line.indexOf("|") >= 0 && next != null && RE_SEP.test(next);
  }
  function startsBlock(line, next) {
    return RE_HR.test(line) || RE_HEAD.test(line) || RE_QUOTE.test(line)
      || isList(line) || isTableStart(line, next);
  }

  /* ---------- 行内：粗体（黑体）/ 斜体（楷体）/ 代码 ---------- */
  function inline(text, base) {
    var out = [];
    var last = 0;
    var m;
    var k = 0;
    RE_INLINE.lastIndex = 0;
    while ((m = RE_INLINE.exec(text)) !== null) {
      if (m.index > last) out.push(text.slice(last, m.index));
      var tok = m[0];
      var key = base + "-" + (k++);
      if (tok.charAt(0) === "*" && tok.charAt(1) === "*") {
        out.push(h("strong", { key: key }, tok.slice(2, -2)));
      } else if (tok.charAt(0) === "`") {
        out.push(h("code", { key: key }, tok.slice(1, -1)));
      } else {
        out.push(h("em", { key: key }, tok.slice(1, -1)));
      }
      last = m.index + tok.length;
    }
    if (last < text.length) out.push(text.slice(last));
    return out;
  }

  /* ---------- 列表：同级项 + 缩进续行 + 一层嵌套 ---------- */
  function parseList(lines, start, ordered) {
    var base = indentOf(lines[start]);
    var items = [];
    var n = start;
    while (n < lines.length) {
      var line = lines[n];
      if (!line.trim()) {
        /* 空行：后面紧跟同级（或更深）列表内容才继续，否则列表到此为止 */
        var peek = lines[n + 1];
        if (peek == null || !peek.trim()) break;
        if (!(isList(peek) && indentOf(peek) >= base) && indentOf(peek) <= base) break;
        n++;
        continue;
      }
      var um = line.match(RE_UL);
      var m = um || line.match(RE_OL);
      if (!m || indentOf(line) !== base || isOrdered(line) !== ordered) break;
      // 有序列表的第 2 个捕获组是序号，正文在第 3 组
      var item = { text: [um ? um[2] : m[3]], subs: [] };
      n++;
      while (n < lines.length) {
        var l2 = lines[n];
        if (!l2.trim()) break;
        var ind = indentOf(l2);
        if (ind <= base) break;
        if (isList(l2)) {
          var nested = parseList(lines, n, isOrdered(l2));
          // 子列表必须自己带一层 ul / ol：直接塞 li 会被浏览器当成父列表的续项，
          // 在有序列表里就会接着往下编号（"3. 先查合同"）
          item.subs.push(h(isOrdered(l2) ? "ol" : "ul", { key: "n" + n }, nested.nodes));
          n = nested.next;
        } else {
          item.subs.push(h("div", { className: "li-sub", key: "s" + item.subs.length },
            inline(l2.trim(), "ls" + n)));
          n++;
        }
      }
      items.push(item);
    }
    var nodes = items.map(function (it, i) {
      return h("li", { key: i },
        h("div", null, inline(it.text[0], "li" + i)),
        it.subs);
    });
    return { nodes: nodes, next: n };
  }

  /* ---------- 表格 ---------- */
  function cells(line) {
    var t = line.trim();
    if (t.charAt(0) === "|") t = t.slice(1);
    if (t.charAt(t.length - 1) === "|") t = t.slice(0, -1);
    return t.split("|").map(function (c) { return c.trim(); });
  }

  function parseTable(lines, start) {
    var head = cells(lines[start]);
    var n = start + 2;
    var rows = [];
    while (n < lines.length && lines[n].trim() && lines[n].indexOf("|") >= 0 && !startsBlock(lines[n], lines[n + 1])) {
      rows.push(cells(lines[n]));
      n++;
    }
    return {
      nodes: h("table", null,
        h("thead", null, h("tr", null, head.map(function (c, i) {
          return h("th", { key: i }, inline(c, "th" + i));
        }))),
        h("tbody", null, rows.map(function (r, ri) {
          return h("tr", { key: ri }, head.map(function (_, ci) {
            return h("td", { key: ci }, inline(r[ci] || "", "td" + ri + "-" + ci));
          }));
        }))),
      next: n,
    };
  }

  /* ---------- 块级 ---------- */
  function parseBlocks(lines, depth) {
    var out = [];
    var i = 0;
    var seq = 0;
    var key = function () { return (depth || 0) + "-" + (seq++); };
    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) { i++; continue; }

      if (RE_HR.test(line)) { out.push(h("hr", { key: key() })); i++; continue; }

      var hm = line.match(RE_HEAD);
      if (hm) {
        out.push(h("h" + hm[1].length, { key: key() }, inline(hm[2], "h" + i)));
        i++;
        continue;
      }

      if (RE_QUOTE.test(line)) {
        var inner = [];
        while (i < lines.length && RE_QUOTE.test(lines[i])) {
          inner.push(lines[i].replace(RE_QUOTE, ""));
          i++;
        }
        out.push(h("blockquote", { key: key() }, parseBlocks(inner, (depth || 0) + 1)));
        continue;
      }

      if (isTableStart(line, lines[i + 1])) {
        var tb = parseTable(lines, i);
        out.push(h("div", { key: key(), className: "tbl" }, tb.nodes));
        i = tb.next;
        continue;
      }

      if (isList(line)) {
        var ls = parseList(lines, i, isOrdered(line));
        out.push(h(isOrdered(line) ? "ol" : "ul", { key: key() }, ls.nodes));
        i = ls.next;
        continue;
      }

      /* 段落：吃到空行或下一个块起点 */
      var para = [];
      while (i < lines.length && lines[i].trim() && !startsBlock(lines[i], lines[i + 1])) {
        para.push(lines[i]);
        i++;
      }
      var k = key();
      var body = [];
      para.forEach(function (t, pi) {
        if (pi) body.push(h("br", { key: "br" + pi }));
        body.push.apply(body, inline(t, k + "-" + pi));
      });
      out.push(h("p", { key: k }, body));
    }
    return out;
  }

  function Markdown(props) {
    var text = props.text == null ? "" : String(props.text);
    return h("div", { className: "doc" + (props.tight ? " tight" : "") },
      parseBlocks(text.split(/\r?\n/), 0));
  }

  global.CLPMarkdown = { render: Markdown };
})(window);
