/* ==========================================================================
   客户端内核：与本机服务通信、宿主桥接、本地存储、通用控件。
   界面只在桌面外壳里运行（window.__CLP__.shell），没有浏览器入口。
   ========================================================================== */
(function (global) {
  "use strict";

  var React = global.React;
  var html = global.htm.bind(React.createElement);
  var useState = React.useState, useEffect = React.useEffect,
      useRef = React.useRef, useCallback = React.useCallback;

  var BOOT = global.__CLP__ || null;
  var HAS_SHELL = !!(BOOT && BOOT.shell && global.chrome && global.chrome.webview);
  var API = BOOT && BOOT.api ? BOOT.api : "";

  /* ---------------------------------------------------------------- 常量 */
  var SCENARIOS = [
    { v: "", l: "自动识别", d: "由系统判断" },
    { v: "consultation", l: "法律咨询", d: "多轮问答" },
    { v: "risk_assessment", l: "风险研判", d: "合规风险" },
    { v: "document", l: "文书生成", d: "出具文书" },
  ];
  var DOC_TYPES = [
    { v: "defense_points", l: "辩护词要点" },
    { v: "legal_opinion", l: "法律意见书" },
    { v: "compliance_plan", l: "合规整改方案" },
  ];
  var ROLES = [
    { v: "admin", l: "系统管理员" },
    { v: "lawyer", l: "律师" },
    { v: "auditor", l: "合规审计员" },
    { v: "legal_staff", l: "法务专员" },
  ];
  var NODE_LABEL = {
    intake: "解析请求", router: "识别意图", retrieve: "检索法条",
    retrieval_gate: "评估检索质量", adversarial: "控辩对抗推演", analyze: "法律研判分析",
    draft: "起草法律文书", validate: "合规校验", validation_gate: "评估校验结果",
    human_review: "人工复核闸门", fallback: "生成兜底回复", finalize: "汇总输出",
  };
  var INTENT_LABEL = {
    retrieval: "法条检索", analysis: "法律研判", drafting: "文书起草", unknown: "未识别",
  };
  var SCENARIO_LABEL = {
    consultation: "法律咨询", risk_assessment: "合规风险研判", document: "法律文书",
  };
  var RISK_LABEL = { high: "高", medium: "中", low: "低" };

  /* ---------------------------------------------------------------- 存储 */
  var TK = "clp_token", UK = "clp_user";
  // 会话按登录身份隔离：不同账号各用各的桶，匿名调试共用 anon 桶。
  var sessionsKey = function (u) {
    return u && u.username ? "clp_sessions_" + u.username : "clp_sessions_anon";
  };
  function getToken() { return localStorage.getItem(TK) || ""; }
  function setToken(t) { if (t) localStorage.setItem(TK, t); else localStorage.removeItem(TK); }
  function getUser() { try { return JSON.parse(localStorage.getItem(UK) || "null"); } catch (e) { return null; } }
  function setUser(u) { if (u) localStorage.setItem(UK, JSON.stringify(u)); else localStorage.removeItem(UK); }
  function getSessions(u) {
    try { return JSON.parse(localStorage.getItem(sessionsKey(u)) || "[]"); } catch (e) { return []; }
  }
  function setSessions(u, s) { localStorage.setItem(sessionsKey(u), JSON.stringify(s)); }

  function uid() { return Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4); }
  function trunc(s, n) { s = String(s == null ? "" : s); return s.length > n ? s.slice(0, n) + "…" : s; }
  function nowStr() { return new Date().toLocaleString("zh-CN", { hour12: false }); }

  /* 把任意值安全转成可渲染字符串（对象/数组不直接进 DOM，避免渲染崩溃） */
  function safeStr(v) {
    if (v == null) return "";
    if (typeof v === "string" || typeof v === "number") return String(v);
    if (typeof v === "boolean") return v ? "是" : "否";
    if (Array.isArray(v)) {
      var strs = v.filter(function (x) { return typeof x === "string" || typeof x === "number"; });
      if (strs.length === v.length) return strs.map(String).join("、");
      return v.length + " 项";
    }
    try { return JSON.stringify(v).slice(0, 80); } catch (e) { return String(v); }
  }
  function fmtMs(ms) {
    if (ms == null || isNaN(ms)) return "—";
    if (ms < 1000) return Math.round(ms) + " 毫秒";
    if (ms < 60000) return (ms / 1000).toFixed(1) + " 秒";
    return Math.floor(ms / 60000) + " 分 " + Math.round((ms % 60000) / 1000) + " 秒";
  }
  function fmtInt(n) { return (Number(n) || 0).toLocaleString("zh-CN"); }
  function toBase64(bytes) {
    var bin = "", chunk = 0x8000;
    for (var i = 0; i < bytes.length; i += chunk) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(bin);
  }
  function safeFileName(s) {
    var name = String(s || "报告").replace(/[\\/:*?"<>|]/g, "_").trim().replace(/\.+$/, "");
    return name || "报告";
  }
  function roleLabel(u) {
    if (!u) return "未登录";
    return u.role_label || ROLES.reduce(function (a, r) { return r.v === u.role ? r.l : a; }, u.role || "");
  }

  /* ---------------------------------------------------------------- 宿主桥 */
  var seq = 0;
  var pending = {};
  var listeners = [];
  if (HAS_SHELL) {
    global.chrome.webview.addEventListener("message", function (e) {
      var msg = e.data;
      if (typeof msg === "string") { try { msg = JSON.parse(msg); } catch (err) { return; } }
      if (!msg) return;
      if (msg.id && pending[msg.id]) {
        var resolve = pending[msg.id];
        delete pending[msg.id];
        resolve(msg);
        return;
      }
      listeners.forEach(function (fn) { try { fn(msg); } catch (err) { /* 监听器自身出错不影响主流程 */ } });
    });
  }
  function onHost(fn) { listeners.push(fn); return function () { listeners = listeners.filter(function (f) { return f !== fn; }); }; }

  function hostCall(cmd, payload, timeoutMs) {
    return new Promise(function (resolve) {
      if (!HAS_SHELL) { resolve({ ok: false, error: "当前不在桌面客户端中运行" }); return; }
      var id = "c" + (++seq);
      pending[id] = resolve;
      var body = Object.assign({ cmd: cmd, id: id }, payload || {});
      global.chrome.webview.postMessage(JSON.stringify(body));
      setTimeout(function () {
        if (pending[id]) { delete pending[id]; resolve({ ok: false, error: "宿主没有响应" }); }
      }, timeoutMs || 20000);
    });
  }
  // 导出：交给宿主弹系统保存对话框 / 写入指定目录
  function saveFile(filename, bytes) {
    return hostCall("save_file", { filename: filename, data: toBase64(bytes) }, 10 * 60 * 1000);
  }
  function openPath(path) { return hostCall("open_path", { path: path }, 20000); }
  // 复制全文：交给宿主写系统剪贴板（不依赖窗口焦点，不会挂起）
  function copyText(text) { return hostCall("clipboard", { text: text }, 10000); }
  function askStartup() { return hostCall("startup", {}, 20000); }

  /* ---------------------------------------------------------------- 接口 */
  var unauthorizedHandlers = [];
  function onUnauthorized(fn) { unauthorizedHandlers.push(fn); }

  async function request(path, opts) {
    opts = opts || {};
    var headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    var tk = getToken();
    if (tk) headers["Authorization"] = "Bearer " + tk;
    var res;
    try {
      res = await fetch(API + path, Object.assign({}, opts, { headers: headers }));
    } catch (e) {
      throw { status: 0, message: "无法连接本机服务，请确认客户端仍在运行" };
    }
    return res;
  }

  async function api(path, opts) {
    var res = await request(path, opts);
    if (res.status === 401) {
      unauthorizedHandlers.forEach(function (fn) { fn(); });
      throw { status: 401, message: "登录已失效，请重新登录" };
    }
    var ct = res.headers.get("content-type") || "";
    if (ct.indexOf("text/event-stream") >= 0) return res;
    var data = {};
    try { data = await res.json(); } catch (e) { /* 非 JSON 响应按状态码报错 */ }
    if (!res.ok) throw { status: res.status, message: (data && data.message) || ("HTTP " + res.status) };
    return data;
  }

  /* 登录单独走裸请求：401 在这里只表示"用户名或密码错误"，不是登录失效 */
  async function login(username, password) {
    var res = await request("/auth/login", {
      method: "POST", body: JSON.stringify({ username: username, password: password }),
    });
    var data = {};
    try { data = await res.json(); } catch (e) { /* ignore */ }
    if (!res.ok) throw { status: res.status, message: (data && data.message) || "登录失败" };
    return data;
  }

  async function streamEvents(path, body, onEvent) {
    var res = await api(path, { method: "POST", body: JSON.stringify(body) });
    if (!res.body) throw { message: "本机服务没有返回事件流" };
    var reader = res.body.getReader();
    var dec = new TextDecoder();
    var buf = "";
    while (true) {
      var r = await reader.read();
      if (r.done) break;
      buf += dec.decode(r.value, { stream: true });
      var idx;
      while ((idx = buf.indexOf("\n\n")) !== -1) {
        var chunk = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        var line = chunk.split("\n").filter(function (l) { return l.indexOf("data:") === 0; })[0];
        if (!line) continue;
        var payload = line.slice(5).trim();
        if (!payload || payload === "[DONE]") continue;
        try { onEvent(JSON.parse(payload)); } catch (e) { /* 坏帧跳过，不中断整条流 */ }
      }
    }
  }

  async function exportDocx(answer, citations, title) {
    var res = await request("/export/docx", {
      method: "POST",
      body: JSON.stringify({
        answer: answer || "", citations: citations || [],
        title: title || "刑法智能合规平台 · 分析报告",
      }),
    });
    if (!res.ok) {
      var m = "导出失败";
      try { m = (await res.json()).message || m; } catch (e) { /* ignore */ }
      throw new Error(m + "（HTTP " + res.status + "）");
    }
    var bytes = new Uint8Array(await res.arrayBuffer());
    var name = safeFileName(title) + ".docx";
    var r = await saveFile(name, bytes);
    if (!r.ok && !r.cancelled) throw new Error(r.error || "保存失败");
    return r;
  }

  /* ---------------------------------------------------------------- 图标 */
  var ICONS = {
    consult: ["M7 3h7l5 5v13H7z", "M14 3v5h5", "M10 13h6", "M10 17h6"],
    search: ["M4 11a7 7 0 1 0 14 0a7 7 0 0 0-14 0z", "M16.5 16.5L21 21"],
    folder: ["M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"],
    users: ["M9 11a4 4 0 1 0 0-8a4 4 0 0 0 0 8z", "M2 20c0-3.3 3.1-6 7-6s7 2.7 7 6", "M17 11a3 3 0 1 0 0-6", "M22 20c0-2.6-1.9-4.8-4.5-5.6"],
    system: ["M4 6h10", "M18 6h2", "M4 12h4", "M12 12h8", "M4 18h12", "M14 6a2 2 0 1 0 4 0a2 2 0 0 0-4 0z", "M8 12a2 2 0 1 0 4 0a2 2 0 0 0-4 0z", "M16 18a2 2 0 1 0 4 0a2 2 0 0 0-4 0z"],
    plus: ["M12 5v14", "M5 12h14"],
    edit: ["M4 20h4L19 9l-4-4L4 16z", "M13.5 6.5l4 4"],
    trash: ["M4 7h16", "M9 7V4h6v3", "M6 7l1 13h10l1-13", "M10 11v6", "M14 11v6"],
    close: ["M6 6l12 12", "M18 6L6 18"],
    chevron: ["M9 6l6 6l-6 6"],
    download: ["M12 4v12", "M7 12l5 5l5-5", "M5 20h14"],
    copy: ["M9 9h11v11H9z", "M5 15V4h11"],
    save: ["M4 4h16v5H4z", "M5 9v11h14V9", "M10 14h4"],
    check: ["M5 12l5 5l9-10"],
    logout: ["M10 4H5v16h5", "M14 8l4 4l-4 4", "M9 12h9"],
    panel: ["M4 4h16v16H4z", "M15 4v16"],
    menu: ["M4 6h16", "M4 12h16", "M4 18h16"],
    file: ["M7 3h7l5 5v13H7z", "M14 3v5h5"],
    alert: ["M12 4l9 16H3z", "M12 10v5", "M12 18v0"],
    clock: ["M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18z", "M12 7v5l3 2"],
    send: ["M21 3L10 14", "M21 3l-7 18l-4-7l-7-4z"],
    external: ["M14 4h6v6", "M20 4l-9 9", "M18 14v5H5V6h5"],
  };
  function Icon(props) {
    var paths = ICONS[props.name] || [];
    var size = props.size || 18;
    return html`<svg className=${props.className} width=${size} height=${size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"
      aria-hidden="true">${paths.map(function (d, i) { return html`<path d=${d} key=${i} />`; })}</svg>`;
  }

  /* ---------------------------------------------------------------- 通用控件 */
  function RiskTag(props) {
    var r = props.level;
    if (!r) return null;
    return html`<span className=${"risk " + r}><i></i>风险${RISK_LABEL[r] || r}</span>`;
  }

  function Markdown(props) {
    return global.CLPMarkdown.render(props);
  }

  /* 轻提示：成功 / 失败 / 带一个后续动作（如"打开"导出的文件） */
  /* 同屏最多留三条：连续操作时提示会越积越多，把正文和按钮盖住。
     超出时只留最新的，旧的直接撤下（它多半已经完成了"告知"这件事）。 */
  var TOAST_MAX = 3;
  function useToasts() {
    var st = useState([]);
    var toasts = st[0], setToasts = st[1];
    var push = useCallback(function (msg, kind, action) {
      var id = uid();
      setToasts(function (prev) { return prev.concat([{ id: id, msg: msg, kind: kind, action: action }]).slice(-TOAST_MAX); });
      setTimeout(function () {
        setToasts(function (prev) { return prev.filter(function (t) { return t.id !== id; }); });
      }, action ? 8000 : 3600);
    }, []);
    var dismiss = useCallback(function (id) {
      setToasts(function (prev) { return prev.filter(function (t) { return t.id !== id; }); });
    }, []);
    return [toasts, push, dismiss];
  }

  function Toasts(props) {
    if (!props.items.length) return null;
    return html`<div className="toasts" role="status" aria-live="polite">${props.items.map(function (t) {
      return html`<div className=${"toast " + (t.kind || "")} key=${t.id}>
        <span>${t.msg}</span>
        ${t.action ? html`<button onClick=${function () { t.action.run(); props.onDismiss(t.id); }}>${t.action.label}</button>` : null}
      </div>`;
    })}</div>`;
  }

  /* 确认框：宿主里浏览器式弹窗已关闭，所有确认都走这个组件 */
  function Confirm(props) {
    useEffect(function () {
      var onKey = function (e) {
        if (e.key === "Escape") props.onClose();
        if (e.key === "Enter") props.onOk();
      };
      global.addEventListener("keydown", onKey);
      return function () { global.removeEventListener("keydown", onKey); };
    }, [props.onClose, props.onOk]);
    return html`<div className="mask" onClick=${props.onClose}>
      <div className="modal" style=${{ width: "420px" }} role="dialog" aria-modal="true" onClick=${function (e) { e.stopPropagation(); }}>
        <div className="mh"><h3>${props.title}</h3></div>
        <div className="mb">${props.text ? html`<p>${props.text}</p>` : null}${props.children}</div>
        <div className="mf">
          <button className="btn quiet" data-t="confirm-cancel" onClick=${props.onClose}>取消</button>
          <button className=${"btn " + (props.danger ? "danger" : "primary")} data-t="confirm-ok"
            disabled=${!!props.busy} onClick=${props.onOk}>${props.busy ? "处理中…" : (props.okLabel || "确认")}</button>
        </div>
      </div>
    </div>`;
  }

  function Modal(props) {
    useEffect(function () {
      var onKey = function (e) { if (e.key === "Escape") props.onClose(); };
      global.addEventListener("keydown", onKey);
      return function () { global.removeEventListener("keydown", onKey); };
    }, [props.onClose]);
    return html`<div className="mask" onClick=${props.onClose}>
      <div className=${"modal" + (props.wide ? " wide" : "")} role="dialog" aria-modal="true" onClick=${function (e) { e.stopPropagation(); }}>
        <div className="mh"><h3>${props.title}</h3>
          <button className="btn quiet sm" data-t="modal-close" aria-label="关闭" onClick=${props.onClose}><${Icon} name="close" size=${16} /></button></div>
        <div className="mb">${props.children}</div>
        ${props.footer ? html`<div className="mf">${props.footer}</div>` : null}
      </div>
    </div>`;
  }

  global.CLP = {
    React: React, html: html,
    useState: useState, useEffect: useEffect, useRef: useRef, useCallback: useCallback,
    BOOT: BOOT, HAS_SHELL: HAS_SHELL, API: API,
    SCENARIOS: SCENARIOS, DOC_TYPES: DOC_TYPES, ROLES: ROLES, NODE_LABEL: NODE_LABEL,
    INTENT_LABEL: INTENT_LABEL, SCENARIO_LABEL: SCENARIO_LABEL, RISK_LABEL: RISK_LABEL,
    getToken: getToken, setToken: setToken, getUser: getUser, setUser: setUser,
    getSessions: getSessions, setSessions: setSessions,
    uid: uid, trunc: trunc, nowStr: nowStr, safeStr: safeStr, fmtMs: fmtMs, fmtInt: fmtInt,
    toBase64: toBase64, safeFileName: safeFileName, roleLabel: roleLabel,
    hostCall: hostCall, onHost: onHost, saveFile: saveFile, openPath: openPath, copyText: copyText,
    askStartup: askStartup,
    api: api, login: login, request: request, streamEvents: streamEvents, exportDocx: exportDocx,
    onUnauthorized: onUnauthorized,
    Icon: Icon, RiskTag: RiskTag, Markdown: Markdown,
    useToasts: useToasts, Toasts: Toasts, Confirm: Confirm, Modal: Modal,
  };
})(window);
