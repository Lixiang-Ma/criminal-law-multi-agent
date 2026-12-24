/* ==========================================================================
   研判主界面：文书纸张、复核单、依据 / 推演 / 轨迹侧栏、拟稿区。
   ========================================================================== */
(function (global) {
  "use strict";
  var C = global.CLP;
  var html = C.html;
  var useState = C.useState, useEffect = C.useEffect, useRef = C.useRef;
  var Icon = C.Icon, Markdown = C.Markdown, RiskTag = C.RiskTag;

  /* ---------------------------------------------------------------- 小工具 */
  function errText(e) { return (e && e.message) || String(e); }
  function canWrite(u) {
    return !!(u && (u.can_write || (u.permissions || []).indexOf("WRITE") >= 0));
  }
  function canAdmin(u) {
    return !!(u && (u.can_admin || (u.permissions || []).indexOf("ADMIN") >= 0));
  }

  /* 用系统对话框风格的确认框替换 window.confirm */
  function useConfirm() {
    var st = useState(null);
    var ask = st[0], setAsk = st[1];
    var open = function (title, text, okLabel, danger, onOk) {
      setAsk({ title: title, text: text, okLabel: okLabel, danger: danger, onOk: onOk });
    };
    var close = function () { setAsk(null); };
    var node = ask ? html`<${C.Confirm} title=${ask.title} text=${ask.text} okLabel=${ask.okLabel}
      danger=${ask.danger} onClose=${close} onOk=${function () { var f = ask.onOk; close(); f(); }} />` : null;
    return [node, open];
  }

  function Clock(props) {
    var st = useState(0);
    var s = st[0], setS = st[1];
    useEffect(function () {
      var tick = function () { setS(Math.max(0, Math.floor((Date.now() - props.since) / 1000))); };
      tick();
      var t = setInterval(tick, 1000);
      return function () { clearInterval(t); };
    }, [props.since]);
    return html`<span className="clock">${s} 秒</span>`;
  }

  /* ---------------------------------------------------------------- 印章 */
  var REVIEW_LABEL = { approve: "认可出具", revise: "要求修改", reject: "退回" };

  /* 印章只在文书定稿后盖上：复核通过后报告重推期间不提前显示结论 */
  function stampFor(m) {
    if (m.status !== "completed" && m.status !== "interrupted") return null;
    if (!m.answer) return null;
    if (m.interruptSubmitted) {
      var a = m.interruptSubmitted.action;
      if (a === "approve") return ["准予出具", "seal"];
      if (a === "reject") return ["不予出具", "seal"];
      if (a === "revise") return ["退回修改", "seal"];
    }
    if (m.status === "completed") {
      if (m.answer.indexOf("已通过执业律师人工复核") >= 0) return ["准予出具", "seal"];
      if (m.answer.indexOf("复核退回") >= 0) return ["不予出具", "seal"];
      if (m.answer.indexOf("人工复核意见：需修改后使用") >= 0) return ["退回修改", "seal"];
      return null;
    }
    if (m.interrupt && !m.interruptSubmitted) return ["待复核", "void"];
    return null;
  }

  function Stamp(props) {
    if (props.mode === "void") {
      return html`<div className="stamp void" role="img" aria-label="待人工复核">${props.text}</div>`;
    }
    return html`<div className="stamp fresh" role="img" aria-label=${"复核结论：" + props.text} data-t="stamp">
      ${props.text.split("").map(function (ch, i) { return html`<span key=${i}>${ch}</span>`; })}
    </div>`;
  }

  /* ---------------------------------------------------------------- 复核单 */
  var REVISES = 3;

  function ReviewCard(props) {
    var m = props.m;
    var p = (m.interrupt && m.interrupt.payload) || {};
    var st = useState("approve"); var action = st[0], setAction = st[1];
    var st2 = useState(""); var comment = st2[0], setComment = st2[1];
    var st3 = useState(false); var bad = st3[0], setBad = st3[1];
    var st4 = useState(false); var busy = st4[0], setBusy = st4[1];

    var submitted = m.interruptSubmitted;
    var regenerating = !submitted && m.status === "streaming";
    var round = m.reviewRound || 1;
    var reasons = p.reasons || [];
    var basis = p.preview || "";
    var needComment = action !== "approve";
    var score = p.validation && p.validation.score;

    var submit = function () {
      if (busy) return;
      if (needComment && !comment.trim()) { setBad(true); return; }
      setBusy(true);
      Promise.resolve(props.onReview(action, comment.trim()))
        .catch(function () { /* 错误已由会话消息呈现 */ })
        .then(function () { setBusy(false); });
    };

    return html`<section className="review" data-t="review-card" data-round=${round} aria-label="人工复核单">
      <div className="hd">
        <span className="ttl">人工复核单</span>
        <span className="st">${submitted ? "已提交" : regenerating ? "重新生成中" : "待执业律师签批"}</span>
        ${round > 1 && !submitted && !regenerating ? html`<span className="st">第 ${round} 轮</span>` : null}
        <span className="grow"></span>
        ${score != null ? html`<span className="st">合规校验 ${score}/100</span>` : null}
      </div>
      ${reasons.length ? html`<ul className="reasons">${reasons.map(function (r, i) {
        return html`<li key=${i}>${C.safeStr(r)}</li>`;
      })}</ul>` : null}
      ${basis ? html`<details>
        <summary>复核依据（研判摘要 / 文书正文）</summary>
        <div className="basis selectable">${C.safeStr(basis)}</div>
      </details>` : null}
      ${submitted ? html`<div className="record" data-t="review-submitted">
        已提交：${REVIEW_LABEL[submitted.action] || submitted.action}
        ${submitted.comment ? html` — ${submitted.comment}` : null}
        ${m.answer ? null : html`<div className="who">正在处理复核结论…</div>`}
      </div>`
      : regenerating ? html`<div className="record">已按复核意见重新生成，完成后将再次呈请复核。</div>`
      : !props.canReview ? html`<div className="notice">当前身份（${C.roleLabel(props.user)}）没有复核审批权限。
        复核需要 WRITE 或 AUDIT 权限，请由执业律师或合规审计员处理。</div>`
      : html`<div>
        <div className="decision" role="radiogroup" aria-label="复核结论">
          ${["approve", "revise", "reject"].map(function (a) {
            return html`<button key=${a} role="radio" aria-checked=${action === a} data-a=${a}
              data-t=${"review-" + a} className=${action === a ? "on" : ""}
              onClick=${function () { setAction(a); setBad(false); }}>${REVIEW_LABEL[a]}</button>`;
          })}
        </div>
        <div className="field">
          <textarea data-t="review-comment" className=${bad ? "bad" : ""} value=${comment}
            placeholder=${needComment ? "请填写复核意见（必填）" : "可附复核意见（选填）"}
            onInput=${function (e) { setComment(e.target.value); if (e.target.value.trim()) setBad(false); }}></textarea>
          <div className=${"tip" + (bad ? " bad" : "")}>
            ${bad ? "要求修改或退回必须写明理由，请补充后再提交。"
              : needComment ? "意见将原样写入复核留痕，并作为重新生成的依据。" : "认可后结论即可按原样出具。"}
          </div>
        </div>
        <div className="submit">
          <span className="grow">提交后链路从复核闸门继续；要求修改最多回流 ${REVISES} 轮。</span>
          <button className="btn primary" data-t="review-submit" disabled=${busy} onClick=${submit}>
            ${busy ? html`<span className="spin"></span> 提交中…` : "提交复核意见"}
          </button>
        </div>
      </div>`}
    </section>`;
  }

  /* ---------------------------------------------------------------- 文书纸张 */
  function docKind(m) {
    var intent = m.meta && m.meta.intent;
    var scenario = m.meta && m.meta.scenario;
    if (intent === "retrieval") return "法条检索结果";
    if (intent === "drafting") return "法律文书";
    if (scenario === "risk_assessment") return "合规风险研判意见";
    return "法律研判意见";
  }

  function Sheet(props) {
    var m = props.m;
    var s = m.summary || {};
    var stamp = stampFor(m);
    var risk = (m.interrupt && m.interrupt.payload && m.interrupt.payload.risk_level) || s.risk_level;
    var cites = m.citations || [];
    var n = m.progress ? m.progress.length : 0;
    var last = n ? m.progress[n - 1] : null;
    var settled = m.status === "completed" || m.status === "interrupted";
    var trace = (s.trace_id || (m.interrupt && m.interrupt.payload && m.interrupt.payload.trace_id) || "").slice(0, 12);
    var v = s.validation || {};
    var open = props.onOpenSide;

    return html`<article className="sheet" data-t="sheet" data-status=${m.status}>
      <div className="folio">
        <span className="kind">${docKind(m)}</span>
        ${trace ? html`<span className="no">编号 ${trace}</span>` : null}
      </div>
      ${stamp ? html`<${Stamp} text=${stamp[0]} mode=${stamp[1]} />` : null}
      ${settled ? html`<div className="metrics">
        ${risk ? html`<${RiskTag} level=${risk} />` : null}
        <button className="metric" data-t="metric-cites" onClick=${function () { open("cites"); }}>
          依据 <b>${cites.length}</b> 条
        </button>
        ${m.adversarial ? html`<button className="metric" data-t="metric-adv" onClick=${function () { open("adv"); }}>
          控辩对抗
        </button>` : null}
        ${v.score != null ? html`<button className="metric" onClick=${function () { open("trace"); }}>
          校验 <b>${v.score}</b> 分
          <span className="bar"><i style=${{ width: Math.max(0, Math.min(100, v.score)) + "%" }}></i></span>
        </button>` : null}
        ${s.latency_ms != null ? html`<button className="metric" onClick=${function () { open("trace"); }}>
          耗时 <b>${C.fmtMs(s.latency_ms)}</b>
        </button>` : null}
        ${s.cost && s.cost.total_tokens ? html`<button className="metric" onClick=${function () { open("trace"); }}>
          用量 <b>${C.fmtInt(s.cost.total_tokens)}</b> tokens
        </button>` : null}
      </div>` : null}
      ${m.status === "streaming" && last ? html`<div className="live" data-t="live">
        <span className="dot"></span>
        <span className="grow">${nodeName(last)}${last.message ? "：" + last.message : ""}</span>
        <${Clock} since=${m.startedAt || Date.now()} />
      </div>` : null}
      ${m.answer ? html`<div className="body" data-t="answer"><${Markdown} text=${m.answer} /></div>` : null}
      ${m.status === "error" ? html`<div className="err">${C.safeStr(m.error) || "执行出错"}</div>` : null}
      ${m.status === "interrupted" && !m.interrupt ? html`<div className="err">链路已暂停，等待人工复核。</div>` : null}
      ${m.interrupt ? html`<${ReviewCard} key=${m.reviewRound || 0} m=${m} user=${props.user} canReview=${!!(props.user && props.user.can_review)}
        onReview=${function (a, c) { return props.onReview(m.sessionId, a, c); }} />` : null}
      ${settled && m.answer ? html`<div className="foot">
        <span className="grow"></span>
        ${props.canWrite ? html`<button className="btn sm" data-t="save-case" onClick=${function () { props.onSave(m); }}>
          <${Icon} name="save" size=${15} /> 保存到案件</button>` : null}
        ${props.canWrite ? html`<button className="btn sm" data-t="export" onClick=${function () { props.onExport(m); }}>
          <${Icon} name="download" size=${15} /> 导出 Word
        </button>` : null}
        <button className="btn sm quiet" data-t="copy" onClick=${function () { props.onCopy(m); }}>
          <${Icon} name="copy" size=${15} /> 复制全文
        </button>
      </div>` : null}
    </article>`;
  }

  /* ---------------------------------------------------------------- 来文（提问） */
  function Ask(props) {
    return html`<div className="ask">
      <div>
        <div className="body">${props.text}</div>
        ${props.at ? html`<div className="meta">${props.at}</div>` : null}
      </div>
    </div>`;
  }

  /* ---------------------------------------------------------------- 空白卷宗 */
  var MATTERS = [
    { k: "法条检索", d: "刑法第二百三十四条的具体内容是什么？", q: "刑法第二百三十四条的具体内容是什么？" },
    { k: "风险研判", d: "我们业务员私刻公章签合同会有什么刑事风险", q: "我们业务员私刻公章签合同会有什么刑事风险", scenario: "risk_assessment" },
    { k: "文书生成", d: "就销售部门虚开增值税发票的行为出具一份法律意见书", q: "请就我公司销售部门虚开增值税发票的行为，出具一份法律意见书。", scenario: "document", docType: "legal_opinion" },
    { k: "法律咨询", d: "员工在业务中收受供应商回扣 30 万元，是否构成犯罪？", q: "我公司员工在业务中收受供应商回扣30万元，是否构成犯罪？公司要承担责任吗？" },
  ];

  function Blank(props) {
    return html`<div className="sheet blank" data-t="blank">
      <h2>新建研判卷宗</h2>
      <p>在下方写明案件事实或法律问题。系统先检索《刑法》条文，再做多智能体研判与控辩对抗推演；
        触及高风险或校验未通过的结论，会停下来呈请执业律师复核。</p>
      <div className="matters">
        ${MATTERS.map(function (it, i) {
          return html`<button className="matter" key=${i} data-t=${"matter-" + i} onClick=${function () { props.onPick(it); }}>
            <span className="k">${it.k}</span>
            <span className="d">${it.d}</span>
            <${Icon} name="chevron" size=${16} />
          </button>`;
        })}
      </div>
    </div>`;
  }

  /* ---------------------------------------------------------------- 侧栏 */
  function CiteList(props) {
    var cites = props.citations || [];
    if (!cites.length) {
      return html`<div className="empty">本次结论没有援引法条。<br />结论中若出现条号，请在「轨迹」里核对校验结果。</div>`;
    }
    return html`<div>
      ${cites.map(function (c, i) {
        return html`<div className="cite" key=${i} data-t="cite">
          <div className="ref">${C.safeStr(c.article_ref) || C.safeStr(c.article_id) || "法条"}</div>
          ${c.hierarchy_path ? html`<div className="path">${C.safeStr(c.hierarchy_path)}</div>` : null}
          ${c.point ? html`<div className="pt">${C.safeStr(c.point)}</div>` : null}
          ${c.snippet ? html`<details>
            <summary>条文原文</summary>
            <div className="snip">${C.safeStr(c.snippet)}</div>
          </details>` : null}
        </div>`;
      })}
    </div>`;
  }

  function divTone(d) { return d == null ? "#74858A" : d <= 0.3 ? "#2B6A4E" : d <= 0.6 ? "#94650F" : "#B23A2E"; }
  function divLabel(d) { return d == null ? "未知" : d <= 0.3 ? "已收敛" : d <= 0.6 ? "部分分歧" : "严重分歧"; }
  function sevLabel(s) { return { high: "强", medium: "中", low: "弱" }[s] || C.safeStr(s); }

  function AdversarialView(props) {
    var adv = props.adv;
    if (!adv) {
      return html`<div className="empty">本次没有控辩对抗推演。<br />法条检索类请求直接给出条文原文，不经研判。</div>`;
    }
    var pros = adv.prosecution || {}, def = adv.defense || {}, sum = adv.summary || {};
    var d = adv.divergence != null ? adv.divergence : (sum.divergence_score != null ? sum.divergence_score : null);
    var charges = pros.charges || [], challenges = def.challenges || [];
    var mit = def.mitigation || [], rx = def.prescription_issues || [];
    return html`<div className="adv" data-t="adv">
      <div className="meter">
        <span className="lbl">分歧度</span>
        <span className="track"><i style=${{ width: (d == null ? 0 : Math.round(d * 100)) + "%", background: divTone(d) }}></i></span>
        <span className="val" style=${{ color: divTone(d) }}>${d == null ? "—" : Math.round(d * 100) + "%"}</span>
      </div>
      <div className="rounds">${divLabel(d)}${adv.rounds != null ? " · 辩论 " + adv.rounds + " 回合" : ""}</div>

      <div className="col pros">
        <h4>控方视角 · 入罪 / 罪重</h4>
        ${charges.length ? charges.map(function (c, i) {
          return html`<div className="item" key=${i}>
            <div><span className="cn">${C.safeStr(c.charge) || "罪名"}</span>
              ${c.article_ref ? html`<span className="ar">${C.safeStr(c.article_ref)}</span>` : null}</div>
            ${c.key_facts && c.key_facts.length ? html`<ul>${c.key_facts.map(function (k, j) {
              return html`<li key=${j}>${C.safeStr(k)}</li>`;
            })}</ul>` : null}
            ${c.sentencing_tendency ? html`<div className="kv"><b>量刑倾向　</b>${C.safeStr(c.sentencing_tendency)}</div>` : null}
            ${c.confidence != null ? html`<div className="kv"><b>确信度　</b>${Math.round((Number(c.confidence) || 0) * 100)}%</div>` : null}
          </div>`;
        }) : html`<div className="warn">控方视角生成失败，对抗推演降级为单方视角。</div>`}
      </div>

      <div className="col def">
        <h4>辩方视角 · 出罪 / 罪轻</h4>
        ${challenges.length ? challenges.map(function (c, i) {
          return html`<div className="item" key=${i}>
            <div><span className="cn">${C.safeStr(c.type) || "争议"}</span>
              ${c.severity ? html`<span className=${"sev " + c.severity}>${sevLabel(c.severity)}</span>` : null}</div>
            <div className="kv">${C.safeStr(c.description)}</div>
            ${c.related_article ? html`<div className="kv">关联 ${C.safeStr(c.related_article)}</div>` : null}
          </div>`;
        }) : html`<div className="warn">辩方视角生成失败：模型返回格式异常或调用超时。控方推演仍可参考，但缺少对抗制衡。</div>`}
        ${mit.length ? html`<div className="kv"><b>罪轻理由</b></div><ul>${mit.map(function (x, j) {
          return html`<li key=${j}>${C.safeStr(x)}</li>`;
        })}</ul>` : null}
        ${rx.length ? html`<div className="kv"><b>程序辩护</b></div><ul>${rx.map(function (x, j) {
          return html`<li key=${j}>${C.safeStr(x)}</li>`;
        })}</ul>` : null}
        ${def.recommended_focus ? html`<div className="kv"><b>建议主研判回应　</b>${C.safeStr(def.recommended_focus)}</div>` : null}
        ${def.confidence != null ? html`<div className="kv"><b>确信度　</b>${Math.round((Number(def.confidence) || 0) * 100)}%</div>` : null}
      </div>

      ${(sum.consensus || sum.divergences || sum.focus_for_analysis) ? html`<div className="sum">
        ${sum.consensus && sum.consensus.length ? html`<div className="blk"><h5>共识点</h5><ul>${sum.consensus.map(function (x, i) {
          return html`<li key=${i}>${C.safeStr(x)}</li>`;
        })}</ul></div>` : null}
        ${sum.divergences && sum.divergences.length ? html`<div className="blk"><h5>核心分歧</h5><ul>${sum.divergences.map(function (x, i) {
          return html`<li key=${i}>${C.safeStr(x)}</li>`;
        })}</ul></div>` : null}
        ${sum.focus_for_analysis && sum.focus_for_analysis.length ? html`<div className="blk"><h5>建议主研判回应</h5><ul>${sum.focus_for_analysis.map(function (x, i) {
          return html`<li key=${i}>${C.safeStr(x)}</li>`;
        })}</ul></div>` : null}
      </div>` : null}
      ${adv.transcript && adv.transcript.length ? html`<details>
        <summary>辩论过程（${adv.transcript.length} 条）</summary>
        ${adv.transcript.map(function (t, i) {
          var body = typeof t.view === "string" ? t.view : (function () {
            try { return JSON.stringify(t.view); } catch (e) { return ""; }
          })();
          return html`<div className="trow" key=${i}><b>第 ${t.round || i + 1} 轮 · ${C.safeStr(t.role)}</b><br />${C.trunc(body, 160)}</div>`;
        })}
      </details>` : null}
    </div>`;
  }

  function Fact(props) {
    return html`<div className="row"><span className="k">${props.k}</span><span className="v">${props.v}</span></div>`;
  }

  function nodeName(p) { return C.NODE_LABEL[p.node] || p.label || p.node; }
  /* 链路路径按节点中文名展示（服务端的 path 是英文节点 id 串） */
  function pathText(path) {
    return String(path || "").split(" → ").map(function (n) { return C.NODE_LABEL[n] || n; }).join(" → ");
  }

  function TraceView(props) {
    var m = props.m;
    var prog = m.progress || [];
    var s = m.summary || {};
    var v = s.validation || {};
    var c = s.cost || {};
    var r = s.retries || {};
    if (!prog.length && !s.trace_id) {
      return html`<div className="empty">还没有执行轨迹。</div>`;
    }
    return html`<div>
      ${prog.length ? html`<div className="tl">
        ${prog.map(function (p, i) {
          return html`<div className="step" key=${i}>
            <div className="n">${nodeName(p)}</div>
            ${p.message ? html`<div className="d">${p.message}</div>` : null}
            ${p.latency_ms ? html`<div className="ms">${C.fmtMs(p.latency_ms)}</div>` : null}
          </div>`;
        })}
      </div>` : null}
      ${s.trace_id ? html`<div className="facts">
        <h5>本次研判</h5>
        <${Fact} k="意图" v=${C.INTENT_LABEL[s.intent] || s.intent || "—"} />
        <${Fact} k="场景" v=${C.SCENARIO_LABEL[s.scenario] || s.scenario || "—"} />
        ${s.doc_type ? html`<${Fact} k="文书类型" v=${s.doc_type} />` : null}
        <${Fact} k="召回法条" v=${s.articles != null ? s.articles + " 条" : "—"} />
        <${Fact} k="检索置信度" v=${s.retrieval_confidence != null ? Number(s.retrieval_confidence).toFixed(3) : "—"} />
        <${Fact} k="风险等级" v=${C.RISK_LABEL[s.risk_level] || "—"} />
        <${Fact} k="合规校验" v=${v.score == null ? "未执行" : (v.passed ? "通过" : "未通过") + " · " + v.score + " 分 · " + (v.issues || 0) + " 处问题"} />
        <${Fact} k="重试" v=${"检索 " + (r.retrieval || 0) + " / 校验 " + (r.validation || 0)} />
        <${Fact} k="模型调用" v=${(c.llm_calls || 0) + " 次 · " + C.fmtInt(c.total_tokens) + " tokens"} />
        <${Fact} k="工具调用" v=${(c.tool_calls || 0) + " 次"} />
        <${Fact} k="全链路耗时" v=${C.fmtMs(s.latency_ms)} />
        <${Fact} k="降级" v=${s.degraded ? "是" : "否"} />
        <${Fact} k="告警 / 错误" v=${(s.warnings || 0) + " / " + (s.errors || 0)} />
        <${Fact} k="追踪号" v=${s.trace_id} />
        ${s.path ? html`<h5>链路路径</h5><div className="path">${pathText(s.path)}</div>` : null}
      </div>` : null}
    </div>`;
  }

  function Side(props) {
    var m = props.m;
    var cites = (m && m.citations) || [];
    var tabs = [
      { k: "cites", l: "依据", n: cites.length },
      { k: "adv", l: "推演" },
      { k: "trace", l: "轨迹" },
    ];
    return html`<aside className=${"side" + (props.open ? " open" : "")}
      aria-label="依据、推演与轨迹">
      <div className="tabs" role="tablist">
        ${tabs.map(function (t) {
          return html`<button key=${t.k} role="tab" aria-selected=${props.tab === t.k} data-t=${"side-" + t.k}
            className=${props.tab === t.k ? "on" : ""} onClick=${function () { props.setTab(t.k); }}>
            ${t.l}${t.n != null ? html`<span className="n">${t.n}</span>` : null}
          </button>`;
        })}
        <button className="btn quiet sm close" data-t="side-close" aria-label="收起侧栏" onClick=${props.onClose}><${Icon} name="close" size=${16} /></button>
      </div>
      <div className="body" role="tabpanel">
        ${!m ? html`<div className="empty">发起一次研判后，这里会列出援引法条、控辩推演与执行轨迹。</div>`
          : props.tab === "cites" ? html`<${CiteList} citations=${cites} />`
          : props.tab === "adv" ? html`<${AdversarialView} adv=${m.adversarial} />`
          : html`<${TraceView} m=${m} />`}
      </div>
    </aside>`;
  }

  /* ---------------------------------------------------------------- 拟稿区 */
  function Composer(props) {
    var ref = useRef(null);
    var grow = function (el) { if (!el) return; el.style.height = "auto"; el.style.height = Math.min(168, el.scrollHeight) + "px"; };
    useEffect(function () { grow(ref.current); }, [props.input]);
    var onKey = function (e) {
      if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); props.onSend(); }
    };
    return html`<div className="composer">
      ${props.showFacts ? html`<div className="facts">
        <textarea data-t="facts" value=${props.facts} onInput=${function (e) { props.setFacts(e.target.value); }}
          placeholder="补充案情材料：人物、行为方式、后果、主体身份、已有证据等。写得越具体，研判越有针对性。"></textarea>
      </div>` : null}
      <div className="box">
        <textarea ref=${ref} data-t="composer" rows="1" value=${props.input}
          placeholder="描述案件事实或法律问题，回车发送（Shift+Enter 换行）"
          onInput=${function (e) { props.setInput(e.target.value); }}
          onKeyDown=${onKey}></textarea>
        <div className="bar">
          <div className="seg" role="radiogroup" aria-label="业务场景">
            ${C.SCENARIOS.map(function (s) {
              return html`<button key=${s.v} role="radio" aria-checked=${props.scenario === s.v}
                data-t=${"scenario-" + (s.v || "auto")} className=${props.scenario === s.v ? "on" : ""} title=${s.d}
                onClick=${function () { props.setScenario(s.v); }}>${s.l}</button>`;
            })}
          </div>
          ${props.scenario === "document" ? html`<select className="select" data-t="doc-type" value=${props.docType}
            aria-label="文书类型" onChange=${function (e) { props.setDocType(e.target.value); }}>
            ${C.DOC_TYPES.map(function (d) { return html`<option key=${d.v} value=${d.v}>${d.l}</option>`; })}
          </select>` : null}
          <button className=${"btn sm" + (props.showFacts || props.facts ? "" : " quiet")} data-t="facts-toggle"
            onClick=${function () { props.setShowFacts(!props.showFacts); }}>
            ${props.showFacts ? "收起案情" : (props.facts ? "已填案情" : "补充案情")}
          </button>
          <span className="grow"></span>
          <button className="btn primary" data-t="send" disabled=${props.sending || !props.input.trim()} onClick=${props.onSend}>
            ${props.sending ? html`<span className="spin"></span> 处理中…` : html`<${Icon} name="send" size=${15} /> 发送`}
          </button>
        </div>
      </div>
      <div className="hint">
        <span>高风险结论会停下来呈请执业律师复核</span>
        ${props.canDraft ? html`<span>可请求出具文书</span>`
          : html`<span>当前身份仅可咨询研判，出具文书需要 WRITE 权限</span>`}
      </div>
    </div>`;
  }

  global.CLPConsult = {
    errText: errText, canWrite: canWrite, canAdmin: canAdmin, useConfirm: useConfirm,
    Sheet: Sheet, Ask: Ask, Blank: Blank, Side: Side, Composer: Composer,
    stampFor: stampFor, REVIEW_LABEL: REVIEW_LABEL,
  };
})(window);
