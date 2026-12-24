// 排版引擎离线渲染检查：确认有序列表正文不再取到序号、缩进子列表自成一层、表格与引用块正常。
// 用法：node tests/_markdown_render_check.js   （在项目根目录执行）
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const dir = path.resolve(__dirname, "..");
const React = require(path.join(dir, "frontend/vendor/react.production.min.js"));
const sandbox = { React: React, console: console, setTimeout: setTimeout, clearTimeout: clearTimeout };
sandbox.window = sandbox;
sandbox.global = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(dir, "frontend/markdown.js"), "utf8"), sandbox);
const render = sandbox.CLPMarkdown.render;

/* 把元素树序列化成带闭合标签的字符串，结构问题一眼可见 */
function ser(node) {
  if (node == null || node === false) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(ser).join("");
  const tag = node.type;
  return "<" + tag + ">" + ser(node.props && node.props.children) + "</" + tag + ">";
}

const md = [
  "## 合规建议",
  "",
  "1. 固定证据",
  "2. 内部自查",
  "   - 先查合同",
  "   - 再查流水",
  "3. 咨询律师",
  "",
  "- 无序项",
  "",
  "> ✅ **已通过执业律师人工复核**，可按本结论使用。",
  ">",
  "> 复核记录：[已复核通过]",
  "",
  "| 构成要件 | 比对情况 |",
  "| --- | --- |",
  "| 主体 | 满足 |",
  "",
  "---",
  "",
  "普通段落第一行",
  "第二行",
].join("\n");

const html = ser(render({ text: md }));
const fails = [];
function ok(cond, name) {
  console.log((cond ? "PASS " : "FAIL ") + name);
  if (!cond) fails.push(name);
}

ok(html.indexOf("1. 固定证据") < 0, "有序列表不把序号当正文");
ok(html.indexOf("<ol><li><div>固定证据</div></li>") >= 0, "有序列表第一项结构正确");
ok(html.indexOf("<li><div>内部自查</div><ul><li><div>先查合同</div></li><li><div>再查流水</div></li></ul></li>") >= 0,
  "缩进子项自成一层 ul 并归入上一条");
ok(html.indexOf("<li><div>咨询律师</div></li></ol>") >= 0, "有序列表第三项紧随其后，编号不被打断");
ok(html.indexOf("<ul><li><div>无序项</div></li></ul>") >= 0, "无序列表正常");
ok(html.indexOf("<blockquote><p>✅ <strong>已通过执业律师人工复核</strong>，可按本结论使用。</p><p>复核记录：[已复核通过]</p></blockquote>") >= 0,
  "引用块含粗体与续行");
ok(html.indexOf("<table><thead><tr><th>构成要件</th><th>比对情况</th></tr></thead><tbody><tr><td>主体</td><td>满足</td></tr></tbody></table>") >= 0,
  "表格正常");
ok(html.indexOf("<hr></hr>") >= 0, "分隔线正常");
ok(html.indexOf("<p>普通段落第一行<br></br>第二行</p>") >= 0, "段落内换行");
ok(html.indexOf("**") < 0 && html.indexOf("| ---") < 0 && html.indexOf("##") < 0, "标记符号不出现在正文里");
ok((html.match(/<li>/g) || []).length === 6, "列表项总数正确（3 + 2 + 1）", "");

if (fails.length) {
  console.log("\n渲染结果：\n" + html);
  console.log("\n存在失败项：" + fails.join("；"));
} else {
  console.log("\n排版引擎检查全部通过");
}
process.exit(fails.length ? 1 : 0);
