/* ==========================================================================
   桌面客户端 · 端到端验收驱动（仅在 main.py --app --automation <dir> 时由外壳注入）

   外壳把本脚本注入到界面文档里，由它像用户一样点按钮、填输入框、等待结果，
   把每一步的断言写成 result.json，截图交给宿主保存，最后请求宿主关闭窗口。
   它不调用任何业务接口 —— 只通过界面操作，凡是界面走不通的流程都会被它撞出来。

   运行方式见 tests/verify_client_e2e.py。
   ========================================================================== */
(function () {
  "use strict";

  var MODE = window.__E2E_MODE__ || "full";
  var results = [];
  var pageErrors = [];
  var t0 = Date.now();
  var finished = false;

  /* ---------------- 页面错误收集（在应用脚本之前注册） ---------------- */
  window.addEventListener("error", function (e) {
    pageErrors.push("error: " + (e.message || "") + " @ " + String(e.filename || "").split("/").pop() + ":" + e.lineno);
  });
  window.addEventListener("unhandledrejection", function (e) {
    var r = e.reason;
    pageErrors.push("unhandledrejection: " + ((r && (r.stack || r.message)) || String(r)));
  });
  var origError = console.error;
  console.error = function () {
    pageErrors.push("console.error: " + Array.prototype.map.call(arguments, function (a) {
      return a && a.stack ? a.stack : String(a);
    }).join(" "));
    origError.apply(console, arguments);
  };

  /* ---------------- 宿主桥 ---------------- */
  var host = window.chrome && window.chrome.webview;
  var waiters = {};
  if (host) {
    host.addEventListener("message", function (e) {
      var m = e.data;
      if (typeof m === "string") { try { m = JSON.parse(m); } catch (x) { return; } }
      if (!m || m.type !== "auto") return;
      var key = m.event === "shot" ? m.name : m.event;
      if (waiters[key]) { var f = waiters[key]; delete waiters[key]; f(m); }
    });
  }
  function post(o) { host.postMessage(JSON.stringify(o)); }
  function log(m) { post({ cmd: "auto", event: "log", message: m }); }
  function waitHost(event, name, ms) {
    return new Promise(function (res) {
      var key = name || event;
      waiters[key] = res;
      post(Object.assign({ cmd: "auto", event: event }, name ? { name: name } : {}));
      setTimeout(function () { if (waiters[key]) { delete waiters[key]; res({ ok: false, error: "宿主没有响应" }); } }, ms || 20000);
    });
  }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  async function shot(name) {
    await sleep(260);
    var r = await waitHost("shot", name);
    if (!r.ok) log("截图失败 " + name + "：" + (r.error || ""));
    return r;
  }
  /* 等提示条散尽再截图：截图是给人看的，被提示条盖住正文的图没法用来判断界面 */
  async function quiet() {
    await sleep(150);
    try {
      await waitFor(function () { return document.querySelectorAll(".toast").length ? null : true; }, "提示条散尽", 10000);
    } catch (e) { /* 提示条带操作按钮时停留较久，等不到就算了 */ }
  }
  function resize(w, h) {
    return new Promise(function (res) {
      waiters.size = res;
      post({ cmd: "auto", event: "size", w: w, h: h });
      setTimeout(function () { if (waiters.size) { delete waiters.size; res({ ok: false, error: "宿主没有响应" }); } }, 20000);
    });
  }
  /* 目标尺寸按 CSS 像素给；宿主按屏幕缩放换算，若有偏差按实测比例修正一次 */
  async function resizeTo(w, h) {
    await resize(w, h);
    await sleep(450);
    if (Math.abs(innerWidth - w) > 30) {
      var k = w / innerWidth;
      await resize(Math.round(w * k), Math.round(h * k));
      await sleep(450);
    }
  }
  /* 布局是否与当前视口宽度相符：>1280 侧栏停靠、≤1280 侧栏浮层；>1100 卷宗列常驻、≤1100 抽屉。
     断点与 app.css / app.js 保持一致。浮层收起后会被平移到工作区边缘之外并设为不可见，
     所以判断"是否在屏幕上"时要看可见性（vis），不能只看几何位置。 */
  var SIDE_BP = 1280, DOCKETS_BP = 1100;
  function onScreen(el) {
    if (!el) return false;
    var r = el.getBoundingClientRect();
    return r.width > 0 && r.right > 0 && r.left < innerWidth && r.bottom > 0 && r.top < innerHeight;
  }
  function layoutIssues() {
    var w = innerWidth, out = [];
    var side = document.querySelector(".side"), dk = q("dockets");
    var menu = document.querySelector(".stage-head .menu");
    var sideOpen = !!side && /open/.test(side.className);
    if (side) {
      var sp = getComputedStyle(side).position;
      if (w > SIDE_BP && sp !== "static") out.push("侧栏应停靠却为 " + sp);
      if (w <= SIDE_BP && sp !== "absolute") out.push("侧栏应浮层却为 " + sp);
      if (w <= SIDE_BP && !sideOpen && getComputedStyle(side).visibility !== "hidden") out.push("收起的侧栏浮层应当不可见");
    }
    if (dk) {
      var dp = getComputedStyle(dk).position;
      if (w > DOCKETS_BP && dp !== "static") out.push("卷宗列应常驻却为 " + dp);
      if (w <= DOCKETS_BP && dp !== "absolute") out.push("卷宗列应抽屉却为 " + dp);
    }
    var closeBtn = q("side-close");
    if (closeBtn) {
      if (w > SIDE_BP && vis(closeBtn)) out.push("侧栏停靠时不应显示关闭按钮");
      if (w <= SIDE_BP && sideOpen && !vis(closeBtn)) out.push("侧栏浮层缺少关闭按钮");
    }
    if (w <= SIDE_BP && !vis(q("side-toggle"))) out.push("缺少侧栏开关");
    if (w > SIDE_BP && vis(q("side-toggle"))) out.push("宽窗口不应显示侧栏开关");
    if (w <= DOCKETS_BP && !vis(menu)) out.push("缺少卷宗开关");
    if (w > DOCKETS_BP && vis(menu)) out.push("宽窗口不应显示卷宗开关");
    if (document.documentElement.scrollWidth > w + 1) out.push("出现横向溢出 " + document.documentElement.scrollWidth);
    return out;
  }
  async function checkLayout(label) {
    var issues = layoutIssues();
    check(label + "布局符合断点规则", issues.length === 0,
      innerWidth + "x" + innerHeight + (issues.length ? "；" + issues.join("；") : ""));
  }

  /* ---------------- DOM 小工具 ---------------- */
  function q(t, root) { return (root || document).querySelector('[data-t="' + t + '"]'); }
  function all(t, root) { return Array.prototype.slice.call((root || document).querySelectorAll('[data-t="' + t + '"]')); }
  function txt(el) { return el ? String(el.textContent || "").replace(/\s+/g, " ").trim() : ""; }
  function vis(el) {
    if (!el) return false;
    var r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none";
  }
  function show(el) { if (el && el.scrollIntoView) el.scrollIntoView({ block: "center" }); }
  function top(el) { if (el) el.scrollIntoView({ block: "start" }); }
  async function waitFor(fn, label, timeout) {
    var end = Date.now() + (timeout || 20000);
    while (Date.now() < end) {
      var v = null;
      try { v = fn(); } catch (e) { v = null; }
      if (v) return v;
      await sleep(120);
    }
    throw new Error("等待超时：" + label);
  }
  /* 受控输入框：走原生 setter 再派发事件，React 才认这次输入 */
  function setValue(el, v) {
    var proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype
      : el.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, v);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    if (el.tagName === "SELECT") el.dispatchEvent(new Event("change", { bubbles: true }));
  }
  async function type(t, v, root) {
    var el = q(t, root);
    if (!el) throw new Error("找不到输入框 " + t);
    setValue(el, v);
    await sleep(40);
    return el;
  }
  async function click(t, root) {
    var el = typeof t === "string" ? q(t, root) : t;
    if (!el) throw new Error("找不到按钮 " + t);
    if (el.disabled) throw new Error("按钮不可用 " + t);
    el.click();
    await sleep(80);
    return el;
  }
  function lastSheet() { var s = all("sheet"); return s[s.length - 1] || null; }
  function statusOf(s) { return s ? s.getAttribute("data-status") : ""; }
  /* 文书抬头上的"耗时 X 分 Y 秒 / X 秒 / X 毫秒"→ 毫秒数；没有显示时返回 0 */
  function msOf(sheet) {
    var m = txt(sheet).match(/耗时 (?:(\d+) 分 )?([0-9.]+) (秒|毫秒)/);
    if (!m) return 0;
    return (m[1] ? Number(m[1]) * 60000 : 0) + (m[3] === "秒" ? Number(m[2]) * 1000 : Number(m[2]));
  }
  function fmtMs(ms) { return ms >= 1000 ? (ms / 1000).toFixed(1) + " 秒" : Math.round(ms) + " 毫秒"; }
  function toastText() { return txt(document.querySelector(".toasts")); }
  async function waitToast(re, label, timeout) {
    return waitFor(function () { return re.test(toastText()) ? true : null; }, label, timeout || 30000);
  }
  function check(name, ok, detail) {
    results.push({ name: name, ok: !!ok, detail: detail == null ? "" : String(detail) });
    log((ok ? "PASS " : "FAIL ") + name + (detail != null && detail !== "" ? " — " + detail : ""));
    return !!ok;
  }
  function upload(name, content) {
    var input = q("doc-upload");
    if (!input) throw new Error("找不到文件上传控件");
    var dt = new DataTransfer();
    dt.items.add(new File([content], name, { type: "text/plain" }));
    input.files = dt.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }
  /* 起步示例的钩子是 matter-0..3 这类带序号的名字，按前缀计数 */
  function countBy(prefix) {
    return Array.prototype.slice.call(document.querySelectorAll('[data-t^="' + prefix + '"]')).length;
  }
  function rowsFor(name) { return all("user-row").filter(function (r) { return txt(r).indexOf(name) >= 0; }); }

  /* ---------------- 公共步骤 ---------------- */
  async function login(user, pass) {
    /* 令牌还在时客户端会直接进工作台，不会再停在登录页 */
    await waitFor(function () { return q("login") || q("app"); }, "登录页或工作台", 300000);
    if (q("app")) return;
    await type("login-user", user);
    await type("login-pass", pass);
    await click("login-go");
    await waitFor(function () { return q("app"); }, "工作台", 30000);
  }
  /* 发问并等这一轮收口。before 用来确认等到的是新一份文书，而不是上一份已完成的 */
  async function sendQuery(text, scenario) {
    if (scenario) await click("scenario-" + scenario);
    await type("composer", text);
    var before = all("sheet").length;
    await click("send");
    return waitFor(function () {
      var s = lastSheet();
      return s && all("sheet").length > before && statusOf(s) !== "streaming" ? s : null;
    }, "研判完成", 300000);
  }
  async function waitCompleted(label) {
    return waitFor(function () { var s = lastSheet(); return s && statusOf(s) === "completed" ? s : null; }, label, 300000);
  }
  /* 停在复核上就认可出具，拿到最终文书 */
  async function settle(label, s) {
    if (statusOf(s) === "interrupted") {
      await click("review-approve", s);
      await click("review-submit", s);
      s = await waitCompleted(label + "（认可后）");
    }
    return s;
  }

  /* ---------------- 全流程 ---------------- */
  async function full() {
    await waitFor(function () { return q("login"); }, "登录页", 300000);
    await shot("01-login");

    /* 登录：先试错密码 */
    await type("login-user", "admin");
    await type("login-pass", "wrong-password");
    await click("login-go");
    var err = await waitFor(function () {
      var e = document.querySelector(".login .box .err");
      return e && txt(e) ? e : null;
    }, "密码错误提示", 15000);
    check("密码错误被拒绝并给出提示", /密码|错误|失败/.test(txt(err)), txt(err));
    await shot("01b-login-error");
    await type("login-pass", "Admin@123456");
    await click("login-go");
    await waitFor(function () { return q("app"); }, "工作台", 30000);
    check("管理员登录进入工作台", /系统管理员/.test(txt(document.querySelector(".rail .role"))),
      txt(document.querySelector(".rail .role")));
    check("空白卷宗给出四个起步示例", countBy("matter-") === 4, countBy("matter-") + " 个");
    await shot("02-blank");

    /* 法条检索：直出条文，不经复核 */
    await click("matter-0");
    check("点示例后拟稿区填入问题", (q("composer").value || "").length > 5, q("composer").value);
    await click("send");
    var s1 = await waitCompleted("法条检索完成");
    var a1 = txt(q("answer", s1));
    check("法条检索直接给出条文", a1.length > 60, a1.length + " 字");
    check("法条检索不出现复核单", !q("review-card", s1));
    check("法条检索不盖复核章", !s1.querySelector(".stamp"));
    top(s1); await shot("03-retrieval");

    /* 多轮：同一卷宗里追问，历史会随请求一并送回 */
    var s1b = await sendQuery("那它的量刑幅度呢？");
    check("同一卷宗可继续追问", all("sheet").length === 2 && all("docket").length === 1,
      all("sheet").length + " 份文书，" + all("docket").length + " 个卷宗");
    await settle("追问", s1b);

    /* 文书生成 */
    await click("new-session");
    await click("scenario-document");
    var d1 = await settle("文书生成", await sendQuery("请就我公司销售部门虚开增值税发票的行为，出具一份法律意见书。"));
    check("文书生成给出法律文书", /法律文书/.test(txt(d1.querySelector(".folio .kind"))), txt(d1.querySelector(".folio .kind")));
    check("文书正文非空", txt(q("answer", d1)).length > 100, txt(q("answer", d1)).length + " 字");
    top(d1); await shot("03b-draft");

    /* 风险研判：高风险停在复核闸门 */
    await click("new-session");
    await click("scenario-risk_assessment");
    await click("facts-toggle");
    await type("facts", "业务员张某，2025 年 3 月私刻公司公章，与乙方签订购销合同，收取货款 80 万元后失联。");
    var s2 = await sendQuery("我们公司业务员私刻公章对外签订合同，骗取对方货款 80 万元，公司是否承担刑事责任？");
    check("高风险结论停在人工复核", statusOf(s2) === "interrupted" && !!q("review-card", s2), statusOf(s2));
    check("复核前盖待复核章", txt(s2.querySelector(".stamp.void")) === "待复核");
    check("复核单列出复核理由", s2.querySelectorAll(".review .reasons li").length > 0,
      txt(s2.querySelector(".review .reasons")));
    check("复核前报告已完整呈现", txt(q("answer", s2)).length > 100, txt(q("answer", s2)).length + " 字");
    check("卷宗列表标记待复核", /待复核/.test(txt(all("docket")[0])));
    top(s2); await shot("04a-pending-top");
    show(q("review-card", s2)); await shot("04b-review-card");

    /* 侧栏：依据 / 推演 / 轨迹 */
    await click("metric-cites", s2);
    await waitFor(function () { return document.querySelector(".side.open"); }, "侧栏打开", 10000);
    check("依据栏列出法条", all("cite").length > 0, all("cite").length + " 条");
    await shot("05a-side-cites");
    if (q("metric-adv", s2)) {
      await click("side-adv");
      check("推演栏给出控辩双方", !!q("adv") && /控方/.test(txt(q("adv"))) && /辩方/.test(txt(q("adv"))));
      await shot("05b-side-adv");
    } else {
      check("推演栏给出控辩双方", false, "研判没有产出对抗推演");
    }
    await click("side-trace");
    check("轨迹栏列出执行步骤", document.querySelectorAll(".side .tl .step").length > 2,
      document.querySelectorAll(".side .tl .step").length + " 步");
    await shot("05c-side-trace");

    /* 复核：要求修改必须填意见 */
    await click("review-revise", s2);
    await click("review-submit", s2);
    check("要求修改未填意见时被拦下",
      !!s2.querySelector(".review .tip.bad") && !q("review-submitted", s2), txt(s2.querySelector(".review .tip.bad")));
    await type("review-comment", "请补充单位犯罪中公司意志的认定依据，并说明退赔对量刑的影响。", s2);
    await click("review-submit", s2);
    /* 提交后链路重跑研判并再次呈请复核。mock 下这一轮只要一两秒，"已提交 / 生成中"一闪而过，
       所以不追中间态，只认"第 2 轮复核单已就位"这个稳定状态 */
    var card2 = await waitFor(function () {
      var x = lastSheet();
      var c = x && q("review-card", x);
      return c && c.getAttribute("data-round") === "2" && statusOf(x) === "interrupted" ? c : null;
    }, "修改后再次呈请复核", 300000);
    var s3 = lastSheet();
    check("修改意见触发重新生成并再次呈请复核",
      txt(q("answer", s3)).length > 100 && !q("review-submitted", s3), txt(q("answer", s3)).length + " 字");
    check("新一轮复核单不沿用上一轮的意见",
      (q("review-comment", s3).value || "") === "" && /第 2 轮/.test(txt(card2)));
    check("修改后仍是同一份文书而不是追加一份", all("sheet").length === 1, all("sheet").length + " 份");
    show(card2); await shot("06-revised");

    /* 复核：认可出具 */
    await click("review-approve", lastSheet());
    await click("review-submit", lastSheet());
    var s4 = await waitCompleted("认可后收口");
    check("认可后报告盖准予出具章", txt(q("stamp", s4)) === "准予出具", txt(q("stamp", s4)));
    check("认可留痕写入报告", /已通过执业律师人工复核/.test(txt(q("answer", s4))));
    /* 认可后显示的耗时仍要覆盖整条链路，而不只是复核之后那一小段 */
    check("认可后耗时覆盖整条链路", msOf(s4) > 0 && msOf(s4) >= msOf(s2) * 0.6,
      "复核前 " + fmtMs(msOf(s2)) + "，认可后 " + fmtMs(msOf(s4)));
    check("复核单已撤下", !q("review-card", s4));
    check("卷宗列表不再标记待复核", !/待复核/.test(txt(all("docket")[0])));
    top(s4); await shot("07-approved");

    /* 复核：退回 */
    await click("new-session");
    var r1 = await sendQuery("公司高管指使财务人员做假账，偷逃税款 500 万元，公司与个人分别承担什么刑事责任？", "risk_assessment");
    check("第二次研判同样停在复核", statusOf(r1) === "interrupted");
    await click("review-reject", r1);
    await type("review-comment", "事实材料不足，先补充税务稽查结论后再研判。", r1);
    await click("review-submit", r1);
    var r2 = await waitCompleted("退回后收口");
    check("退回后正文替换为不予出具说明", /不予出具/.test(txt(q("answer", r2))) && txt(q("stamp", r2)) === "不予出具",
      txt(q("stamp", r2)));
    top(r2); await shot("08-rejected");

    /* 导出 / 复制 / 保存到案件 */
    await click("export", r2);
    await waitToast(/已导出/, "导出完成", 60000);
    check("导出 Word 由宿主保存", true, toastText());
    show(q("export", r2)); await shot("09-exported");
    await click("copy", r2);
    await waitToast(/已复制/, "复制完成", 15000);
    var clip = await waitHost("clip", null, 10000);
    /* 剪贴板里应当是这一份文书的正文原文（带 Markdown 标记），不是渲染后的文字。
       原文从本机保存的会话记录里取，逐字比对。 */
    var stored = [];
    try {
      Object.keys(localStorage).forEach(function (k) {
        if (k.indexOf("clp_sessions_") !== 0) return;
        JSON.parse(localStorage.getItem(k) || "[]").forEach(function (s) {
          (s.messages || []).forEach(function (m) { if (m.answer) stored.push(m.answer); });
        });
      });
    } catch (e) { /* 读不到就按空处理，下面的比对自然会失败 */ }
    var same = clip.ok && clip.text.length > 0 && stored.indexOf(clip.text) >= 0;
    check("复制全文写入剪贴板", same,
      !clip.ok ? "回读剪贴板失败" : clip.text.length ? "剪贴板 " + clip.text.length + " 字" + (same ? "，与正文原文逐字一致" : "，与正文原文不一致") : "剪贴板为空");
    await click("save-case", r2);
    await waitFor(function () { return q("save-report"); }, "保存到案件弹窗", 15000);
    await type("save-new-title", "私刻公章合同诈骗合规研判");
    await click("save-report");
    await waitFor(function () { return !q("save-report") && /已保存到案件/.test(toastText()) ? true : null; }, "保存到案件完成", 30000);
    check("研判结论可保存到案件", true);

    /* 类案检索 */
    await click("nav-search");
    await type("search-q", "公司业务员伪造公章对外签订合同，骗取对方货款");
    await click("search-go");
    await waitFor(function () {
      var b = q("search-go");
      return b && !b.disabled && (all("hit").length > 0 || /没有检索到/.test(txt(q("page-search")))) ? true : null;
    }, "类案检索完成", 300000);
    check("类案检索返回判例", all("hit").length > 0, all("hit").length + " 例");
    var searchPage = txt(q("page-search"));
    check("降级提示不暴露内部标识", !/_(recall_failed|degraded|fallback)/.test(searchPage),
      (searchPage.match(/本次检索有环节没跑成（[^）]*）/) || [""])[0]);
    /* 向量召回必须真的参与了：界面按命中结果说走了哪条路（"向量 + BM25 混合"）。
       只查"返回了判例"的话，判例向量索引坏掉、退化成纯关键词时这里照样通过。 */
    var routeTxt = (searchPage.match(/命中\s*\d+\s*例\s*·\s*([^·\n]*)/) || ["", ""])[1].trim();
    check("类案检索走了向量召回", /向量/.test(routeTxt), "路线：" + (routeTxt || "（未显示）"));
    check("界面不再提示向量召回失败", !/向量召回失败/.test(searchPage));
    var sim = document.querySelector(".hit .sim"), sheet = document.querySelector(".hit");
    if (sim) {
      var sr = sim.getBoundingClientRect(), hr = sheet.getBoundingClientRect();
      check("相似度在卡片内边距之内", sr.right <= hr.right - 12 && sr.left >= hr.left + 12,
        "相似度右边距 " + Math.round(hr.right - sr.right) + "px，卡片内边距 " + parseFloat(getComputedStyle(sheet).paddingRight) + "px");
    }
    await quiet(); await shot("10-search");

    /* 案件库 */
    await click("nav-cases");
    await waitFor(function () { return all("case-item").length >= 1; }, "案件列表", 20000);
    await click(all("case-item")[0]);
    await waitFor(function () { return q("case-title"); }, "案件详情", 20000);
    check("研判报告已归入案件", all("report").length === 1, all("report").length + " 份");
    await type("report-new", "# 补充说明\n\n本报告为验收测试手工录入的补充说明。\n\n1. 第一项\n2. 第二项");
    await click("report-add");
    await waitFor(function () { return all("report").length === 2 ? true : null; }, "新增报告", 30000);
    await click("case-edit");
    await type("case-edit-desc", "业务员张某私刻公章签订购销合同，涉案金额 80 万元。");
    await click("case-save");
    await waitFor(function () { return !q("case-edit-desc") && /业务员张某/.test(txt(document.querySelector(".case-detail .desc"))) ? true : null; },
      "保存案件修改", 30000);
    check("案件可编辑并保存", true);
    upload("案件材料.txt", "张某与乙方签订的购销合同（文字版）。\n金额：80 万元。");
    await waitFor(function () { return document.querySelectorAll(".filerow").length === 1 ? true : null; }, "导入文书", 30000);
    check("案件材料可导入", true, txt(document.querySelector(".filerow")));
    check("案件列表的份数与详情一致", /^2 份报告 · 1 份材料$/.test(txt(q("case-count", all("case-item")[0]))),
      txt(q("case-count", all("case-item")[0])));
    check("提示条同屏不超过三条", document.querySelectorAll(".toast").length <= 3, document.querySelectorAll(".toast").length + " 条");
    await quiet();
    top(document.querySelector(".case-detail")); await shot("11a-cases");
    await click("doc-view");
    await waitFor(function () { return q("modal-close"); }, "文书查看", 10000);
    check("导入文书可查看全文", /购销合同/.test(txt(document.querySelector(".modal .plain"))));
    await shot("11b-doc-view");
    await click("modal-close");
    await click(all("report-export")[0]);
    await waitToast(/已导出/, "案件报告导出", 60000);
    check("案件报告可导出 Word", true, toastText());
    await click("doc-delete");
    await waitFor(function () { return q("confirm-ok"); }, "删除确认框", 10000);
    await click("confirm-ok");
    await waitFor(function () { return document.querySelectorAll(".filerow").length === 0 ? true : null; }, "删除文书", 30000);
    await click("case-archive");
    await waitFor(function () { return /已归档/.test(txt(document.querySelector(".case-detail .meta"))) ? true : null; }, "归档", 30000);
    check("案件可归档", true);
    await click("case-new");
    await type("case-new-title", "待删除的测试案件");
    await click("case-create");
    await waitFor(function () { return all("case-item").length === 2 ? true : null; }, "新建案件", 30000);
    await click("case-delete");
    await waitFor(function () { return q("confirm-ok"); }, "删除确认框", 10000);
    await click("confirm-ok");
    await waitFor(function () { return all("case-item").length === 1 ? true : null; }, "删除案件", 30000);
    check("案件可新建与删除", true);

    /* 用户管理 */
    await click("nav-users");
    await waitFor(function () { return all("user-row").length >= 1 ? true : null; }, "用户列表", 20000);
    check("管理员可见用户管理", all("user-row").length >= 1, all("user-row").length + " 个账号");
    await type("new-username", "lvshi1");
    await type("new-password", "Lawyer@123");
    await type("new-display", "李律师");
    setValue(q("new-role"), "lawyer");
    await click("user-create");
    await waitFor(function () { return rowsFor("lvshi1").length === 1 ? true : null; }, "创建用户", 30000);
    check("可创建用户", true);
    check("用户表不重复显示角色", rowsFor("lvshi1")[0].querySelectorAll(".role").length === 0
      && q("user-role", rowsFor("lvshi1")[0]).options.length === 4);
    setValue(q("user-role", rowsFor("lvshi1")[0]), "auditor");
    await waitToast(/已将 lvshi1 的角色改为 合规审计员/, "修改角色", 30000);
    await waitFor(function () { return q("user-role", rowsFor("lvshi1")[0]).value === "auditor" ? true : null; }, "角色列表刷新", 30000);
    check("可修改用户角色", true);
    await click("user-toggle", rowsFor("lvshi1")[0]);
    await waitFor(function () { var r = rowsFor("lvshi1")[0]; return r && r.querySelector(".state.off") ? true : null; }, "禁用用户", 30000);
    await click("user-toggle", rowsFor("lvshi1")[0]);
    await waitFor(function () { var r = rowsFor("lvshi1")[0]; return r && r.querySelector(".state.on") ? true : null; }, "启用用户", 30000);
    check("可禁用与启用用户", true);
    await type("new-username", "fz1");
    await type("new-password", "Staff@12345");
    await type("new-display", "王专员");
    setValue(q("new-role"), "legal_staff");
    await click("user-create");
    await waitFor(function () { return rowsFor("fz1").length === 1 ? true : null; }, "创建法务专员", 30000);
    check("连续操作后提示条同屏不超过三条", document.querySelectorAll(".toast").length <= 3,
      document.querySelectorAll(".toast").length + " 条");
    await quiet(); await shot("12-users");
    await click("user-delete", rowsFor("lvshi1")[0]);
    await waitFor(function () { return q("confirm-ok"); }, "删除确认框", 10000);
    await click("confirm-ok");
    await waitFor(function () { return rowsFor("lvshi1").length === 0 ? true : null; }, "删除用户", 30000);
    check("可删除用户", true);

    /* 系统信息 */
    await click("nav-system");
    await waitFor(function () { return q("health"); }, "运行状态", 20000);
    check("运行状态显示本机服务信息", /编排图就绪/.test(txt(q("health"))), txt(q("health")).slice(0, 80));
    var sys = txt(q("page-system"));
    check("说明运行方式为桌面客户端且无浏览器入口", /桌面客户端/.test(sys) && /浏览器入口/.test(sys) && /无（/.test(sys));
    await quiet(); await shot("13-system");
    await click("sys-mermaid");
    var graph = await waitFor(function () { return q("mermaid-graph"); }, "编排图", 20000);
    check("编排图默认给出连线图", !!graph.querySelector("svg") && graph.querySelectorAll("rect").length >= 10,
      graph.querySelectorAll("rect").length + " 个节点框");
    check("连线图画出主链路与分支", graph.querySelectorAll("path.gl.main").length >= 8
      && graph.querySelectorAll("path.gl.br").length >= 5 && graph.querySelectorAll("path.gl.bk").length >= 2,
      graph.querySelectorAll("path.gl").length + " 条连线");
    await quiet(); await shot("14-mermaid");
    await click("mermaid-toggle");
    await waitFor(function () { var e = q("mermaid-src"); return e && txt(e).length > 50 ? true : null; }, "编排源码", 20000);
    check("编排图可切到源码", /graph/.test(txt(q("mermaid-src"))));
    await click("mermaid-toggle");

    /* 窗口尺寸适配：期望值按实际视口宽度推导，窗口被最小尺寸夹住时也不会误判 */
    await click("nav-consult");
    await sleep(300);
    await checkLayout("默认窗口");
    await shot("15-default-size");
    await resizeTo(1240, 800);
    await checkLayout("1240 宽");
    check("窗口收窄后浮层自动收起，正文不被遮住", !document.querySelector(".side.open") && !document.querySelector(".scrim"));
    await shot("16-1240");
    await resizeTo(1000, 700);
    await checkLayout("最窄窗口");
    await shot("17-narrow");
    /* 抽屉：先确认它是收起来、看不见的浮层，再点开关，确认它滑进屏幕且盖住正文。
       收起的抽屉被平移到工作区左缘之外，落在导航栏的位置上，所以用「是否可见」判断，不能只看几何位置 */
    var dk = q("dockets"), menu = document.querySelector(".stage-head .menu");
    check("窄窗口卷宗列收成抽屉", getComputedStyle(dk).position === "absolute" && !vis(dk) && vis(menu),
      "position=" + getComputedStyle(dk).position + " visibility=" + getComputedStyle(dk).visibility
      + " left=" + Math.round(dk.getBoundingClientRect().left));
    await click(menu);
    await sleep(450);
    check("窄窗口可展开卷宗抽屉", /open/.test(dk.className) && vis(dk) && onScreen(dk) && dk.getBoundingClientRect().left >= 0,
      "left=" + Math.round(dk.getBoundingClientRect().left));
    await shot("18-narrow-dockets");
    await click(q("docket"));
    await sleep(450);
    check("点选卷宗后抽屉收起", !/open/.test(dk.className) && !vis(dk),
      "visibility=" + getComputedStyle(dk).visibility);
    await resizeTo(1400, 860);
    await sleep(300);
    check("窗口放宽后卷宗列恢复常驻", getComputedStyle(dk).position === "static" && vis(dk) && onScreen(dk));

    /* 权限：法务专员只能看、不能批 */
    await click("logout");
    await waitFor(function () { return q("login"); }, "退出登录", 15000);
    await login("fz1", "Staff@12345");
    check("法务专员登录进入工作台", /法务专员/.test(txt(document.querySelector(".rail .role"))));
    check("非管理员看不到用户管理", !q("nav-users"));
    await click("nav-cases");
    await waitFor(function () { return q("page-cases"); }, "案件库页", 15000);
    check("无 WRITE 权限时案件库给出说明", /没有 WRITE 权限/.test(txt(q("page-cases"))));
    await shot("19-rbac-cases");
    await click("nav-consult");
    var p1 = await sendQuery("公司员工收受供应商回扣 30 万元，是否构成犯罪？", "risk_assessment");
    check("无复核权限时复核单只读", /没有复核审批权限/.test(txt(q("review-card", p1))) && !q("review-submit", p1));
    check("无 WRITE 权限时不显示导出按钮", !q("export", p1) && !q("save-case", p1));
    show(q("review-card", p1)); await shot("20-rbac-review");

    /* 为「重启后恢复待复核」留一个现场：管理员发起研判并停在复核上，
       再把本地记录里的这条回复抹掉，模拟客户端在保存记录前被关闭。 */
    await click("logout");
    await waitFor(function () { return q("login"); }, "退出登录", 15000);
    await login("admin", "Admin@123456");
    await click("new-session");
    var z = await sendQuery("公司负责人决定并指使员工向环保部门提交虚假监测报告，公司和负责人各负什么刑事责任？", "risk_assessment");
    check("留下一个待复核现场", statusOf(z) === "interrupted");
    var key = "clp_sessions_admin";
    var saved = JSON.parse(localStorage.getItem(key) || "[]");
    var sid = null;
    saved.forEach(function (s) {
      if (s.messages && s.messages.length && s.messages[s.messages.length - 1].interrupt) {
        s.messages.pop();
        sid = s.id;
      }
    });
    localStorage.setItem(key, JSON.stringify(saved));
    check("已抹掉本地记录中的待复核回复", !!sid, "session " + sid);
    await click("logout");
    await waitFor(function () { return q("login"); }, "退出登录", 15000);
  }

  /* ---------------- 重启后恢复待复核 ---------------- */
  async function recovery() {
    await waitFor(function () { return q("login"); }, "登录页", 300000);
    await login("admin", "Admin@123456");
    var card = await waitFor(function () { return q("review-card"); }, "恢复待复核任务", 30000);
    var sheet = card.closest('[data-t="sheet"]');
    check("重启后待复核任务自动恢复", !!sheet && statusOf(sheet) === "interrupted");
    check("恢复的任务带完整报告", txt(q("answer", sheet)).length > 100, txt(q("answer", sheet)).length + " 字");
    /* 耗时不能把"等人复核 / 客户端重启"的时间算进去：按各节点耗时累计，应当在几分钟以内 */
    check("恢复的任务耗时不含等待时间", msOf(sheet) > 0 && msOf(sheet) < 200000,
      msOf(sheet) ? fmtMs(msOf(sheet)) : "未显示耗时");
    check("恢复的任务盖待复核章", txt(sheet.querySelector(".stamp.void")) === "待复核");
    check("卷宗列表标记待复核", /待复核/.test(txt(all("docket")[0])));
    top(sheet); await shot("21-recovered");
    await click("review-approve", sheet);
    await click("review-submit", sheet);
    var done = await waitCompleted("恢复的任务认可后收口");
    check("恢复的任务可以继续复核并出具", txt(q("stamp", done)) === "准予出具" && /已通过执业律师人工复核/.test(txt(q("answer", done))));
    top(done); await shot("22-recovered-approved");
  }

  /* ---------------- 收尾 ---------------- */
  function finish(ok, err) {
    if (finished) return;
    finished = true;
    var out = {
      ok: ok, mode: MODE, error: err || "", results: results, pageErrors: pageErrors,
      seconds: Math.round((Date.now() - t0) / 1000), viewport: [innerWidth, innerHeight],
    };
    log("DONE ok=" + ok + (err ? " " + err : ""));
    post({ cmd: "auto", event: "done", result: JSON.stringify(out) });
  }

  async function main() {
    try {
      if (MODE === "recovery") await recovery(); else await full();
      finish(true, "");
    } catch (e) {
      var msg = (e && (e.stack || e.message)) || String(e);
      log("FAILED " + msg);
      try { await shot("zz-failure"); } catch (x) { /* 截图失败不影响收尾 */ }
      finish(false, msg);
    }
  }

  /* 兜底：驱动脚本自身卡住时也要把结果交出去，窗口不能一直开着 */
  setTimeout(function () { finish(false, "驱动脚本超时"); }, 18 * 60 * 1000);

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", main);
  else main();
})();
