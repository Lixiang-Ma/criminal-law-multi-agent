/* ==========================================================================
   主应用：启动页 → 登录 → 工作台。
   ========================================================================== */
(function (global) {
  "use strict";
  var C = global.CLP;
  var K = global.CLPConsult;
  var P = global.CLPPages;
  var html = C.html;
  var useState = C.useState, useEffect = C.useEffect, useRef = C.useRef, useCallback = C.useCallback;
  var Icon = C.Icon;

  function errText(e) { return (e && e.message) || String(e); }

  /* ---------------------------------------------------------------- 启动页 */
  var BOOT_STEPS = [
    [0, "正在连接本机服务…"],
    [3, "正在加载检索模型与法条索引…"],
    [15, "模型加载较慢，仍在准备中…"],
    [40, "这台机器没有显卡加速，模型加载需要一分钟左右…"],
  ];

  function Boot(props) {
    var err = props.err;
    return html`<div className="boot"><div className="card">
      <div className="brand">
        <div className="mark">刑</div>
        <div><h1>刑事法律智能合规平台</h1><div className="sub">桌面客户端</div></div>
      </div>
      ${err ? html`<div>
        <div className="msg">本机服务没有启动成功，研判功能暂不可用。</div>
        <pre style=${{ background: "var(--paper-2)", padding: "12px 14px", font: "12px/1.7 var(--mono)", whiteSpace: "pre-wrap", wordBreak: "break-all", color: "#7C241B", margin: "12px 0 0" }}>${err}</pre>
        <div className="actions"><button className="btn" onClick=${function () { location.reload(); }}>重新连接</button></div>
      </div>` : html`<div>
        <div className="msg">${props.msg}</div>
        <div className="line"><i></i></div>
        <div className="foot"><span>首次启动要加载检索模型，之后会快很多</span><span>${props.sec} 秒</span></div>
      </div>`}
    </div></div>`;
  }

  /* ---------------------------------------------------------------- 登录 */
  function Login(props) {
    var st = useState(""); var u = st[0], setU = st[1];
    var st1 = useState(""); var p = st1[0], setP = st1[1];
    var st2 = useState(""); var e = st2[0], setE = st2[1];
    var st3 = useState(false); var busy = st3[0], setBusy = st3[1];

    var go = function (ev) {
      if (ev && ev.preventDefault) ev.preventDefault();
      if (busy) return;
      setBusy(true); setE("");
      props.onLogin(u.trim(), p).catch(function (err) {
        setE(errText(err) || "登录失败");
      }).then(function () { setBusy(false); });
    };

    return html`<div className="login" data-t="login">
      <div className="cover">
        <div className="mark">刑</div>
        <h1>刑事法律智能合规</h1>
        <p>把案件事实交给多智能体研判：先检索《刑法》条文，再做控辩对抗推演，
          触及高风险的结论停下来等执业律师签批。</p>
        <ul>
          <li><b>法条检索</b><span>直接给出条文原文，不做模型解读</span></li>
          <li><b>风险研判</b><span>罪名、构成要件、量刑与合规建议</span></li>
          <li><b>文书生成</b><span>法律意见书、辩护词要点、整改方案</span></li>
          <li><b>人工复核</b><span>认可出具、要求修改、退回，全程留痕</span></li>
        </ul>
        <span className="grow"></span>
        <div className="ver">桌面客户端 · 本机运行</div>
      </div>
      <div className="form">
        <form className="box" onSubmit=${go}>
          <h2>登录</h2>
          <div className="tip">${props.anon ? "当前部署未开启登录校验，可直接进入。" : "请使用管理员分配的账号登录。"}</div>
          ${props.anon ? null : html`<div>
            <div className="field"><label for="lg-u">用户名</label>
              <input id="lg-u" className="input" data-t="login-user" value=${u} autoFocus autoComplete="username"
                onInput=${function (ev) { setU(ev.target.value); }} /></div>
            <div className="field"><label for="lg-p">密码</label>
              <input id="lg-p" className="input" type="password" data-t="login-pass" value=${p} autoComplete="current-password"
                onInput=${function (ev) { setP(ev.target.value); }} /></div>
          </div>`}
          <button className="btn primary lg" type="submit" data-t="login-go" style=${{ width: "100%", justifyContent: "center" }}
            disabled=${busy || (!props.anon && (!u.trim() || !p))}>
            ${busy ? html`<span className="spin"></span> 登录中…` : (props.anon ? "进入工作台" : "登录")}
          </button>
          <div className="err" role="alert">${e}</div>
          ${props.anon ? null : html`<div className="def">默认引导账号：admin / Admin@123456<br />首次登录后请在「用户管理」里改为自己的密码并创建日常账号。</div>`}
        </form>
      </div>
    </div>`;
  }

  /* ---------------------------------------------------------------- 卷宗条目 */
  function Docket(props) {
    var s = props.s;
    var st = useState(false); var editing = st[0], setEditing = st[1];
    var st1 = useState(s.title || "新对话"); var val = st1[0], setVal = st1[1];
    var commit = function () {
      setEditing(false);
      var v = val.trim();
      if (v && v !== s.title) props.onRename(v);
    };
    if (editing) {
      return html`<div className=${"docket" + (props.active ? " on" : "")}>
        <input className="rename" data-t="docket-rename" value=${val} autoFocus
          onInput=${function (e) { setVal(e.target.value); }}
          onBlur=${commit}
          onKeyDown=${function (e) {
            if (e.key === "Enter") commit();
            if (e.key === "Escape") setEditing(false);
          }} />
      </div>`;
    }
    var pending = s.messages.some(function (m) { return m.interrupt && !m.interruptSubmitted; });
    return html`<div className=${"docket" + (props.active ? " on" : "")} data-t="docket" onClick=${props.onClick}>
      <div className="t">${s.title || "新对话"}</div>
      <div className="m">${s.messages.length ? s.messages.length + " 条记录" : "空白"}
        ${pending ? html`<span className="pend"> · 待复核</span>` : null}</div>
      <div className="acts">
        <button title="重命名" aria-label="重命名" data-t="docket-edit" onClick=${function (e) { e.stopPropagation(); setVal(s.title || "新对话"); setEditing(true); }}>
          <${Icon} name="edit" size=${14} /></button>
        <button title="删除" aria-label="删除" data-t="docket-delete" onClick=${function (e) { e.stopPropagation(); props.onDelete(); }}>
          <${Icon} name="trash" size=${14} /></button>
      </div>
    </div>`;
  }

  /* ---------------------------------------------------------------- 保存到案件 */
  function SaveToCase(props) {
    var st = useState([]); var cases = st[0], setCases = st[1];
    var st1 = useState(true); var loading = st1[0], setLoading = st1[1];
    var st2 = useState(null); var sel = st2[0], setSel = st2[1];
    var st3 = useState(""); var title = st3[0], setTitle = st3[1];
    var st4 = useState(false); var busy = st4[0], setBusy = st4[1];
    var st5 = useState(""); var err = st5[0], setErr = st5[1];

    useEffect(function () {
      C.api("/cases").then(function (r) {
        if (r.code === 0 && r.data) setCases(r.data.cases || []);
        else setErr((r && r.message) || "加载案件列表失败");
      }).catch(function (e) { setErr(errText(e)); })
        .then(function () { setLoading(false); });
    }, []);

    var save = function () {
      var t = title.trim();
      if (!t) { setErr("请填写新案件的标题"); return; }
      setBusy(true); setErr("");
      C.api("/cases", { method: "POST", body: JSON.stringify({ title: t, description: "" }) })
        .then(function (r) {
          if (r.code !== 0 || !r.data) throw new Error((r && r.message) || "创建案件失败");
          return r.data.id;
        })
        .then(function (cid) {
          return C.api("/cases/" + cid + "/report", {
            method: "POST",
            body: JSON.stringify({ report_text: props.answer, citations: props.citations || [] }),
          });
        })
        .then(function (r) {
          if (r.code !== 0) throw new Error((r && r.message) || "保存失败");
          props.onSaved();
        }).catch(function (e) { setErr(errText(e)); setBusy(false); });
    };

    var saveTo = function (cid) {
      setBusy(true); setErr("");
      C.api("/cases/" + cid + "/report", {
        method: "POST",
        body: JSON.stringify({ report_text: props.answer, citations: props.citations || [] }),
      }).then(function (r) {
        if (r.code !== 0) throw new Error((r && r.message) || "保存失败");
        props.onSaved();
      }).catch(function (e) { setErr(errText(e)); setBusy(false); });
    };

    return html`<${C.Modal} title="保存到案件" onClose=${props.onClose} footer=${html`<${React.Fragment}>
        <button className="btn quiet" onClick=${props.onClose}>取消</button>
        <button className="btn primary" data-t="save-report" disabled=${busy || (!sel && !title.trim())}
          onClick=${function () { if (sel) saveTo(sel); else save(); }}>${busy ? "保存中…" : "保存报告"}</button>
      <//>`}>
      ${err ? html`<div className="notice err">${err}</div>` : null}
      ${loading ? html`<p className="muted">正在读取案件列表…</p>` : null}
      ${!loading && cases.length ? html`<div>
        <p className="muted" style=${{ marginBottom: "8px" }}>选择要归入的案件：</p>
        ${cases.map(function (c) {
          return html`<div key=${c.id} data-t="save-pick" className=${"docket case" + (sel === c.id ? " on" : "")}
            onClick=${function () { setSel(c.id); setTitle(""); }}>
            <div className="t">${c.title}</div>
            <div className="m">${c.status === "archived" ? "已归档" : "在办"} · 更新于 ${c.updated_at || ""}</div>
          </div>`;
        })}
      </div>` : null}
      ${!loading && !cases.length ? html`<p className="muted">案件库里还没有案件，填写标题新建一个：</p>` : null}
      <div className="field" style=${{ marginTop: cases.length ? "14px" : "0" }}>
        <label>${cases.length ? "或新建案件" : "案件标题"}</label>
        <input className="input" data-t="save-new-title" value=${title} placeholder="如：XX 公司合同诈骗合规研判"
          onInput=${function (e) { setTitle(e.target.value); setSel(null); }} />
      </div>
    <//>`;
  }

  /* ================================================================ 应用 */
  function App() {
    var st = useState("boot"); var phase = st[0], setPhase = st[1];
    var st1 = useState(null); var bootErr = st1[0], setBootErr = st1[1];
    var st2 = useState("正在连接本机服务…"); var bootMsg = st2[0], setBootMsg = st2[1];
    var st3 = useState(0); var bootSec = st3[0], setBootSec = st3[1];
    var st4 = useState(false); var anon = st4[0], setAnon = st4[1];
    var st5 = useState(null); var user = st5[0], setUserState = st5[1];
    var st6 = useState(""); var banner = st6[0], setBanner = st6[1];
    var st7 = useState(C.getUser()); var u0 = st7[0];

    var st8 = useState(function () { return C.getSessions(u0); }); var sessions = st8[0], setSessions = st8[1];
    var st9 = useState(null); var activeId = st9[0], setActiveId = st9[1];
    var st10 = useState("consult"); var tab = st10[0], setTab = st10[1];
    var st11 = useState(""); var input = st11[0], setInput = st11[1];
    var st12 = useState(false); var sending = st12[0], setSending = st12[1];
    var st13 = useState(""); var scenario = st13[0], setScenario = st13[1];
    var st14 = useState("legal_opinion"); var docType = st14[0], setDocType = st14[1];
    var st15 = useState(""); var facts = st15[0], setFacts = st15[1];
    var st16 = useState(false); var showFacts = st16[0], setShowFacts = st16[1];
    var st17 = useState(null); var saveModal = st17[0], setSaveModal = st17[1];
    var st18 = useState(false); var sideOpen = st18[0], setSideOpen = st18[1];
    var st19 = useState("cites"); var sideTab = st19[0], setSideTab = st19[1];
    var st20 = useState(false); var docketsOpen = st20[0], setDocketsOpen = st20[1];
    var st21 = useState(null); var confirmDelete = st21[0], setConfirmDelete = st21[1];
    var tst = C.useToasts();
    var toasts = tst[0], toast = tst[1], dismissToast = tst[2];

    var threadRef = useRef(null);
    var userRef = useRef(user);
    userRef.current = user;
    var sendingRef = useRef(false);
    sendingRef.current = sending;

    /* ---------------- 启动：等服务就绪 ---------------- */
    useEffect(function () {
      if (phase !== "boot") return;
      var t0 = Date.now();
      var alive = true;
      var failures = 0;
      var step = -1;
      var tick = function () {
        if (!alive) return;
        var sec = Math.floor((Date.now() - t0) / 1000);
        setBootSec(sec);
        for (var i = BOOT_STEPS.length - 1; i >= 0; i--) {
          if (sec >= BOOT_STEPS[i][0]) {
            if (step !== i) { step = i; setBootMsg(BOOT_STEPS[i][1]); }
            break;
          }
        }
      };
      tick();
      var timer = setInterval(tick, 1000);
      var poll = async function () {
        while (alive) {
          try {
            var res = await fetch(C.API + "/health");
            var j = await res.json();
            // /health 是裸对象（没有 data 信封），兼容两种写法
            var d = (j && j.data) || j || {};
            if (res.ok && d.graph_ok) {
              alive = false;
              clearInterval(timer);
              if (C.getToken()) {
                try {
                  var me = await C.api("/auth/me");
                  if (me.code === 0 && me.data) {
                    C.setUser(me.data); setUserState(me.data); setPhase("app");
                    return;
                  }
                } catch (e) { C.setToken(""); C.setUser(null); }
              }
              setAnon(d.auth === "off");
              setPhase("login");
              return;
            }
            failures = 0;
          } catch (e) {
            failures++;
            if (failures === 3) {
              var s = await C.askStartup();
              if (s && s.error) { alive = false; clearInterval(timer); setBootErr(s.error.trim()); return; }
            }
          }
          await new Promise(function (r) { setTimeout(r, 1200); });
        }
      };
      poll();
      return function () { alive = false; clearInterval(timer); };
    }, []);

    /* ---------------- 令牌失效 ---------------- */
    useEffect(function () {
      C.onUnauthorized(function () {
        C.setToken(""); C.setUser(null);
        setUserState(null); setPhase("login"); setBanner("登录已失效，请重新登录。");
      });
    }, []);

    /* ---------------- 会话持久化 ---------------- */
    /* 记录写进"哪个身份的桶"：退出登录时 user 变空，但会话仍属于刚才那个账号，
       不能顺手写进匿名桶（否则会串号，下一个免登录使用者会读到别人的卷宗）。 */
    var bucketRef = useRef(u0);
    useEffect(function () {
      if (phase === "app") C.setSessions(bucketRef.current, sessions);
    }, [sessions, phase]);

    /* 没有选中卷宗时默认打开最近一份 */
    useEffect(function () {
      if (phase === "app" && !activeId && sessions.length) setActiveId(sessions[0].id);
    }, [sessions, activeId, phase]);

    /* ---------------- 窗口跨过断点时收起浮层 ---------------- */
    /* 宽窗口里侧栏与卷宗列是常驻的；窗口收窄后它们变成盖在正文上的浮层。
       如果不收，用户正在看的正文会被遮住，却不知道发生了什么。 */
    useEffect(function () {
      var SIDE_BP = 1280, DOCKETS_BP = 1100;   // 与 app.css 的两个断点一致
      var w = global.innerWidth;
      var onResize = function () {
        var n = global.innerWidth;
        if (w > SIDE_BP && n <= SIDE_BP) setSideOpen(false);
        if (w > DOCKETS_BP && n <= DOCKETS_BP) setDocketsOpen(false);
        w = n;
      };
      global.addEventListener("resize", onResize);
      return function () { global.removeEventListener("resize", onResize); };
    }, []);

    /* ---------------- 登录 / 退出 ---------------- */
    var enterApp = function (u) {
      bucketRef.current = u;
      setUserState(u);
      setSessions(C.getSessions(u));
      setActiveId(null);
      setPhase("app");
    };
    var doLogin = function (name, pwd) {
      if (anon) { C.setToken(""); C.setUser(null); enterApp(null); return Promise.resolve(); }
      return C.login(name, pwd).then(function (r) {
        if (!r.data || !r.data.access_token) throw new Error((r && r.message) || "登录失败");
        C.setToken(r.data.access_token);
        C.setUser(r.data.user);
        enterApp(r.data.user);
      });
    };
    var logout = function () {
      C.setToken(""); C.setUser(null);
      setUserState(null); setBanner(null); setActiveId(null);
      setPhase("login");
    };

    var active = sessions.filter(function (s) { return s.id === activeId; })[0] || null;
    var lastAssistant = active ? active.messages.filter(function (m) { return m.role === "assistant"; }).slice(-1)[0] : null;

    /* ---------------- 自动滚到最新 ---------------- */
    var lastAnswerLen = lastAssistant ? (lastAssistant.answer || "").length : -1;
    useEffect(function () {
      var el = threadRef.current;
      if (!el) return;
      if (lastAssistant && lastAssistant.status === "streaming") el.scrollTop = el.scrollHeight;
      else if (el.scrollTop > el.scrollHeight - el.clientHeight - 160) el.scrollTop = el.scrollHeight;
    }, [activeId, active ? active.messages.length : 0, lastAnswerLen, lastAssistant ? lastAssistant.status : ""]);

    /* ---------------- 会话操作 ---------------- */
    var patchSession = useCallback(function (sid, fn) {
      setSessions(function (prev) {
        return prev.map(function (s) { return s.id === sid ? fn(s) : s; });
      });
    }, []);

    var newSession = function () {
      var s = { id: C.uid(), title: "新对话", messages: [], createdAt: Date.now() };
      setSessions(function (prev) { return [s].concat(prev); });
      setActiveId(s.id); setInput(""); setDocketsOpen(false);
    };
    var askDeleteSession = function (s) {
      setConfirmDelete({ title: "删除对话", text: "「" + (s.title || "新对话") + "」的本地记录会被清除，无法恢复。", onOk: function () {
        setSessions(function (prev) { return prev.filter(function (x) { return x.id !== s.id; }); });
        if (activeId === s.id) setActiveId(null);
        setConfirmDelete(null);
        toast("对话已删除", "ok");
      } });
    };
    var renameSession = function (sid, title) {
      patchSession(sid, function (s) { return Object.assign({}, s, { title: title }); });
    };

    /* ---------------- 流事件 → 消息状态 ---------------- */
    var applyPatch = function (m, p) {
      switch (p.type) {
        case "progress":
          return Object.assign({}, m, { progress: (m.progress || []).concat([{ node: p.node, label: p.label, message: p.message, latency_ms: p.latency_ms }]) });
        case "adversarial": return Object.assign({}, m, { adversarial: p });
        case "meta": return Object.assign({}, m, { meta: p });
        case "answer": return Object.assign({}, m, { answer: (m.answer || "") + (p.delta || "") });
        case "citations": return Object.assign({}, m, { citations: p.citations || [] });
        case "interrupt":
          return Object.assign({}, m, { interrupt: p, interruptSubmitted: undefined, status: "interrupted" });
        case "done":
          return Object.assign({}, m, {
            status: p.status || "completed",
            summary: p.summary || m.summary,
            // interrupted：链路仍在等人，复核单必须留着
            interrupt: p.status === "interrupted" ? m.interrupt : undefined,
          });
        case "reset_review": {
          var itr = m.interrupt
            ? Object.assign({}, m.interrupt, { payload: Object.assign({}, m.interrupt.payload, { submitted: undefined }) })
            : m.interrupt;
          // 链路从复核闸门继续：正文重推期间一律显示"进行中"，结论等收口后再盖章。
          // 要求修改会再来一轮复核：轮次 +1，复核单据此清空上一轮的选项与意见。
          return Object.assign({}, m, {
            interruptSubmitted: p.action === "revise" ? undefined : m.interruptSubmitted,
            reviewRound: p.action === "revise" ? (m.reviewRound || 1) + 1 : m.reviewRound,
            answer: "",
            status: "streaming",
            startedAt: Date.now(),
            interrupt: itr,
          });
        }
        case "review_failed":
          // 复核请求没有送达（权限不足 / 服务未响应）：退回表单，让复核人重填重提
          return Object.assign({}, m, { interruptSubmitted: undefined });
        case "error": return Object.assign({}, m, { status: "error", error: p.message });
        default: return m;
      }
    };
    var patchAssistant = function (sid, mid, patch) {
      patchSession(sid, function (s) {
        return Object.assign({}, s, {
          messages: s.messages.map(function (m) { return m.id === mid ? applyPatch(m, patch) : m; }),
        });
      });
    };

    var buildHistory = function (messages) {
      var out = [];
      messages.forEach(function (m) {
        if (m.role === "user") out.push({ role: "user", content: m.text });
        else if (m.role === "assistant" && m.answer) out.push({ role: "assistant", content: m.answer });
      });
      return out;
    };

    /* ---------------- 发送 ---------------- */
    var send = function () {
      var text = input.trim();
      if (!text || sendingRef.current) return;
      var sid = active ? active.id : null;
      if (!sid) {
        sid = C.uid();
        setSessions(function (prev) {
          return [{ id: sid, title: C.trunc(text, 20), messages: [], createdAt: Date.now() }].concat(prev);
        });
        setActiveId(sid);
      }
      var mid = C.uid();
      var sess = sessions.filter(function (s) { return s.id === sid; })[0] || { messages: [] };
      var history = buildHistory(sess.messages);
      setSessions(function (prev) {
        return prev.map(function (s) {
          if (s.id !== sid) return s;
          var title = s.title === "新对话" || !s.messages.length ? C.trunc(text, 20) : s.title;
          return Object.assign({}, s, {
            title: title,
            messages: s.messages.concat([
              { id: C.uid(), role: "user", text: text, at: C.nowStr() },
              { id: mid, role: "assistant", status: "streaming", startedAt: Date.now(), progress: [],
                adversarial: null, meta: null, answer: "", citations: [], interrupt: null, sessionId: sid, summary: null },
            ]),
          });
        });
      });
      setInput(""); setSending(true); setBanner(null); setDocketsOpen(false);
      var body = { query: text, session_id: sid, stream: true, typewriter: false, chat_history: history };
      if (scenario) body.scenario = scenario;
      if (scenario === "document") body.doc_type = docType;
      if (facts.trim()) body.case_facts = facts.trim();
      C.streamEvents("/query", body, function (ev) { patchAssistant(sid, mid, ev); })
        .catch(function (e) { patchAssistant(sid, mid, { type: "error", message: errText(e) }); })
        .then(function () { setSending(false); });
    };

    /* ---------------- 复核 ---------------- */
    var review = function (sid, action, comment) {
      if (sendingRef.current) return Promise.resolve();
      var target = active && active.messages.filter(function (m) { return m.interrupt && m.sessionId === sid; }).slice(-1)[0];
      var mid = target ? target.id : null;
      if (!mid) return Promise.resolve();
      setSessions(function (prev) {
        return prev.map(function (s) {
          if (s.id !== sid) return s;
          return Object.assign({}, s, {
            messages: s.messages.map(function (m) {
              return m.id === mid ? Object.assign({}, m, { interruptSubmitted: { action: action, comment: comment } }) : m;
            }),
          });
        });
      });
      setSending(true); setBanner(null);
      var reviewed = false;
      return C.streamEvents("/query/resume", { session_id: sid, action: action, comment: comment, stream: true, typewriter: false },
        function (ev) {
          if (!reviewed && ev && ev.type && ev.type !== "keepalive") {
            reviewed = true;
            patchAssistant(sid, mid, { type: "reset_review", action: action });
          }
          patchAssistant(sid, mid, ev);
        })
        .catch(function (e) {
          if (reviewed) patchAssistant(sid, mid, { type: "error", message: errText(e) });
          else {
            // 复核请求没有送达：复核单退回可填状态，并说清楚为什么没提交上
            patchAssistant(sid, mid, { type: "review_failed" });
            toast(errText(e), "err");
          }
        })
        .then(function () { setSending(false); });
    };

    /* ---------------- 待复核任务：切换会话时核对一次 ---------------- */
    useEffect(function () {
      if (phase !== "app" || tab !== "consult" || !activeId) return;
      var sid = activeId;
      C.api("/query/pending?session_id=" + encodeURIComponent(sid)).then(function (r) {
        if (r.code !== 0 || !r.data || !r.data.pending || !r.data.interrupt) return;
        var d = r.data;
        patchSession(sid, function (s) {
          // 本地已经有这一轮的复核单（无论是否已提交）就不再补：复核在途时服务端仍可能报"待复核"，
          // 按"未提交"判断会把同一轮报告补出第二份。
          var has = s.messages.some(function (m) { return m.interrupt; });
          if (has) return s;
          var msg = {
            id: C.uid(), role: "assistant", status: "interrupted", progress: (d.timeline || []).map(function (t) {
              return { node: t.node, label: C.NODE_LABEL[t.node] || t.node, message: "", latency_ms: t.latency_ms };
            }),
            adversarial: d.adversarial || null, meta: d.meta || null, answer: d.answer || "", citations: d.citations || [],
            interrupt: { payload: d.interrupt }, sessionId: sid, summary: d.summary || null,
          };
          return Object.assign({}, s, { messages: s.messages.concat([msg]) });
        });
      }).catch(function () { /* 核对失败不影响已有记录 */ });
    }, [activeId, tab, phase]);

    /* ---------------- 导出 / 复制 / 保存到案件 ---------------- */
    var doExport = function (answer, citations, title) {
      return C.exportDocx(answer, citations, title).then(function (r) {
        if (r.cancelled) return;
        var p = r.path;
        toast("已导出 " + (p ? p.split(/[\\/]/).pop() : "Word 文档"), "ok",
          p ? { label: "打开", run: function () { C.openPath(p); } } : null);
      }).catch(function (e) { toast(errText(e), "err"); });
    };
    var onExport = function (m) {
      if (!m.answer) return;
      doExport(m.answer, m.citations || [], (active && active.title) || "咨询报告");
    };
    var onCopy = function (m) {
      var text = m.answer || "";
      if (!text) { toast("没有可复制的内容", "err"); return; }
      var done = function () { toast("已复制到剪贴板", "ok"); };
      var fail = function () { toast("复制失败，请手动选中复制", "err"); };
      // 桌面客户端里交给宿主写系统剪贴板：页面的 navigator.clipboard 在窗口没有前台焦点时
      // 会一直挂起，用户点了复制却等不到任何结果，所以不拿它当主路径。
      if (C.HAS_SHELL) {
        C.copyText(text).then(function (r) { if (r && r.ok) done(); else pageCopy(text, done, fail); });
      } else pageCopy(text, done, fail);
    };
    // 退路：选中正文后执行复制命令。命令返回 false 就是没复制成功，不能照样报成功。
    function pageCopy(text, done, fail) {
      var ta = document.createElement("textarea");
      ta.value = text; ta.setAttribute("readonly", "");
      ta.style.position = "fixed"; ta.style.left = "0"; ta.style.top = "0"; ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.focus(); ta.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      ta.remove();
      if (ok) done(); else fail();
    }
    var onSaved = function () { setSaveModal(null); toast("已保存到案件", "ok"); };

    /* ---------------- 渲染 ---------------- */
    if (phase === "boot") return html`<${Boot} msg=${bootMsg} sec=${bootSec} err=${bootErr} />`;
    if (phase === "login") {
      return html`<div>
        <${Login} onLogin=${doLogin} anon=${anon} />
        ${banner ? html`<div className="toasts"><div className="toast">${banner}</div></div>` : null}
      </div>`;
    }

    var isAdmin = K.canAdmin(user);
    var write = K.canWrite(user);
    var nav = [
      { k: "consult", l: "咨询研判", icon: "consult" },
      { k: "search", l: "类案检索", icon: "search" },
      { k: "cases", l: "案件库", icon: "folder" },
    ];
    if (isAdmin) nav.push({ k: "users", l: "用户管理", icon: "users" });
    nav.push({ k: "system", l: "系统信息", icon: "system" });

    var titleText = { consult: "咨询研判", search: "类案检索", cases: "案件库", users: "用户管理", system: "系统信息" }[tab];
    var stageTitle = tab === "consult" ? (active ? active.title : "咨询研判") : titleText;
    var showSide = tab === "consult" && sideOpen;

    return html`<div className="app" data-t="app">
      <nav className="rail" aria-label="主导航">
        <div className="mark" title="刑事法律智能合规平台">刑</div>
        ${nav.map(function (n) {
          return html`<button key=${n.k} className=${"navbtn" + (tab === n.k ? " on" : "")} data-t=${"nav-" + n.k}
            aria-current=${tab === n.k ? "page" : undefined} onClick=${function () { setTab(n.k); }}>
            <${Icon} name=${n.icon} size=${20} /><span>${n.l}</span>
          </button>`;
        })}
        <span className="spacer"></span>
        <div className="me" title=${user ? (user.display_name || user.username) : "匿名"}>${user ? (user.display_name || user.username).slice(0, 1) : "匿"}</div>
        <div className="role">${user ? C.roleLabel(user) : "免登录"}</div>
        <button className="out" title=${user ? "退出登录" : "返回登录页"} aria-label=${user ? "退出登录" : "返回登录页"}
          data-t="logout" onClick=${logout}><${Icon} name="logout" size=${18} /></button>
      </nav>

      <div className="work">
        ${tab === "consult" ? html`<div className=${"dockets" + (docketsOpen ? " open" : "")} data-t="dockets">
          <div className="hd">
            <h2>研判卷宗</h2>
            <button className="btn sm primary" data-t="new-session" onClick=${newSession}><${Icon} name="plus" size=${14} /> 新建</button>
          </div>
          <div className="list">
            ${sessions.length ? sessions.map(function (s) {
              return html`<${Docket} key=${s.id} s=${s} active=${s.id === activeId}
                onClick=${function () { setActiveId(s.id); setDocketsOpen(false); }}
                onDelete=${function () { askDeleteSession(s); }}
                onRename=${function (t) { renameSession(s.id, t); }} />`;
            }) : html`<div className="none">还没有卷宗。<br />在右侧写明案情即可开始第一份研判。</div>`}
          </div>
          <div className="ft">${user ? "会话记录保存在本机，按账号隔离" : "免登录模式：记录保存在本机"}</div>
        </div>` : null}

        <main className="stage">
          <header className="stage-head">
            ${tab === "consult" ? html`<button className="btn quiet sm menu" aria-label="卷宗列表" onClick=${function () { setDocketsOpen(!docketsOpen); }}>
              <${Icon} name="menu" size=${18} /></button>` : null}
            <h1>${stageTitle}</h1>
            ${tab === "consult" && active ? html`<span className="sub">${active.messages.length} 条记录</span>` : null}
            <span className="grow"></span>
            ${tab === "consult" ? html`<button className="btn sm quiet toggle" data-t="side-toggle"
              onClick=${function () { setSideOpen(!sideOpen); }}>
              <${Icon} name="panel" size=${16} /> 依据 · 推演 · 轨迹</button>` : null}
          </header>
          ${banner ? html`<div style=${{ padding: "14px 28px 0" }}><div className="banner" style=${{ margin: 0 }}><span className="grow">${banner}</span>
            <button className="btn sm quiet" onClick=${function () { setBanner(null); }}>知道了</button></div></div>` : null}

          ${tab === "consult" ? html`<div className="thread" ref=${threadRef} data-t="thread">
            <div className="inner">
              ${!active || !active.messages.length ? html`<${K.Blank} onPick=${function (it) {
                setScenario(it.scenario || ""); if (it.docType) setDocType(it.docType); setInput(it.q);
              }} />` : null}
              ${active ? active.messages.map(function (m) {
                if (m.role === "user") return html`<${K.Ask} key=${m.id} text=${m.text} at=${m.at} />`;
                return html`<${K.Sheet} key=${m.id} m=${m} user=${user} canWrite=${write}
                  onOpenSide=${function (t) { setSideTab(t); setSideOpen(true); }}
                  onReview=${review} onSave=${function (mm) { setSaveModal({ answer: mm.answer, citations: mm.citations || [] }); }}
                  onExport=${onExport} onCopy=${onCopy} />`;
              }) : null}
            </div>
          </div>
          <${K.Composer} input=${input} setInput=${setInput} sending=${sending} onSend=${send}
            scenario=${scenario} setScenario=${setScenario} docType=${docType} setDocType=${setDocType}
            facts=${facts} setFacts=${setFacts} showFacts=${showFacts} setShowFacts=${setShowFacts}
            canDraft=${!!(user && user.can_draft)} />` : null}

          ${tab === "search" ? html`<${P.CaseSearch} />` : null}
          ${tab === "cases" ? html`<${P.CaseManage} user=${user} toast=${toast}
            exportDocx=${function (a, c, t) { doExport(a, c, t); }} />` : null}
          ${tab === "users" && isAdmin ? html`<${P.UserManage} user=${user} toast=${toast} />` : null}
          ${tab === "system" ? html`<${P.SystemInfo} />` : null}
        </main>

        ${tab === "consult" && (sideOpen || lastAssistant) ? html`<${K.Side} m=${lastAssistant} tab=${sideTab} setTab=${setSideTab}
          open=${sideOpen} onClose=${function () { setSideOpen(false); }} />` : null}
        ${tab === "consult" && sideOpen ? html`<div className="scrim" onClick=${function () { setSideOpen(false); }}></div>` : null}
        ${tab === "consult" && docketsOpen ? html`<div className="scrim" onClick=${function () { setDocketsOpen(false); }}></div>` : null}
      </div>

      ${saveModal ? html`<${SaveToCase} answer=${saveModal.answer} citations=${saveModal.citations}
        onClose=${function () { setSaveModal(null); }} onSaved=${onSaved} />` : null}
      ${confirmDelete ? html`<${C.Confirm} title=${confirmDelete.title} text=${confirmDelete.text} okLabel="删除" danger=${true}
        onClose=${function () { setConfirmDelete(null); }} onOk=${confirmDelete.onOk} />` : null}
      <${C.Toasts} items=${toasts} onDismiss=${dismissToast} />
    </div>`;
  }

  /* ---------------------------------------------------------------- 兜底 */
  class Boundary extends React.Component {
    constructor(p) { super(p); this.state = { err: null }; }
    static getDerivedStateFromError(e) { return { err: e }; }
    render() {
      if (this.state.err) {
        return html`<div className="fatal"><div className="card">
          <h2>界面出现错误</h2>
          <p>界面渲染时发生了未预期的错误，研判记录没有受影响。请重启客户端后再试；
            如果反复出现，把下面这段发给维护人员。</p>
          <pre>${String((this.state.err && this.state.err.stack) || this.state.err)}</pre>
          <div style=${{ marginTop: "14px" }}><button className="btn" onClick=${function () { location.reload(); }}>重新加载界面</button></div>
        </div></div>`;
      }
      return this.props.children;
    }
  }

  ReactDOM.createRoot(document.getElementById("root")).render(html`<${Boundary}><${App} /><//>`);
})(window);
