/* ==========================================================================
   功能页：类案检索 / 案件库 / 用户管理 / 系统信息。
   每个页面各自管自己的请求与错误；出错时在页面内说清楚发生了什么、怎么接着做。
   ========================================================================== */
(function (global) {
  "use strict";
  var C = global.CLP;
  var html = C.html;
  var useState = C.useState, useEffect = C.useEffect;
  var Icon = C.Icon, Markdown = C.Markdown;
  var K = global.CLPConsult;

  function errText(e) { return (e && e.message) || String(e); }
  function Loading(props) {
    return html`<div className="muted" style=${{ padding: "10px 0" }}><span className="spin" style=${{ verticalAlign: "-2px", marginRight: "8px" }}></span>${props.text || "加载中…"}</div>`;
  }
  function Notice(props) {
    return html`<div className=${"notice" + (props.err ? " err" : "")} role=${props.err ? "alert" : undefined}>${props.children}</div>`;
  }

  /* 把一次查询的发起 / 结束时间记到 sessionStorage：恢复页面时沿用同一个时间戳 */
  function usePending(key) {
    var st = useState(function () { return sessionStorage.getItem(key) || ""; });
    var pending = st[0], setPending = st[1];
    var mark = function (v) {
      if (v) sessionStorage.setItem(key, v); else sessionStorage.removeItem(key);
      setPending(v);
    };
    return [pending, mark];
  }

  /* ================================================================== 类案检索 */
  var CASE_EXAMPLES = [
    "公司业务员伪造公章对外签订合同，骗取对方货款",
    "利用职务便利侵吞公司货款，数额较大",
    "醉酒后驾驶机动车在道路上行驶",
  ];

  /* 降级标记是服务端的内部标识，界面上一律换成看得懂的说法 */
  var DEGRADED_LABEL = {
    vector_recall_failed: "向量召回失败",
    bm25_recall_failed: "关键词召回失败",
    all_recall_failed: "两路召回都没有结果",
    hybrid_degraded_to_single_channel: "混合检索只剩一路",
    rerank_unavailable_fallback_rrf: "重排不可用，改用融合排序",
    fallback_global_vector_recall: "改用全库向量召回",
    case_index_empty: "判例库为空",
  };

  /* 实际走了哪条路，按命中结果说，而不是按配置说：
     配置了混合检索但向量召回失败时，界面上再说"混合"就是在误导。
     是否重排看 score 的量纲来源（rerank = 交叉编码器确实给出了排序）。 */
  function searchRoute(result) {
    var items = result.items || [], strat = result.strategy || {};
    var scale = strat.score_scale || (items[0] && items[0].score_scale) || "";
    var v = false, b = false;
    items.forEach(function (it) {
      if (it.match_source === "vector" || it.match_source === "hybrid") v = true;
      if (it.match_source === "bm25" || it.match_source === "hybrid") b = true;
    });
    var parts = [];
    if (v && b) parts.push("向量 + BM25 混合");
    else if (v) parts.push("向量检索");
    else if (b) parts.push("关键词检索（BM25）");
    if (scale === "rerank") parts.push("重排");
    return parts.join(" · ");
  }

  function CaseSearch() {
    var st = useState(""); var q = st[0], setQ = st[1];
    var st1 = useState(""); var crime = st1[0], setCrime = st1[1];
    var st2 = useState(5); var topk = st2[0], setTopk = st2[1];
    var st3 = useState(false); var busy = st3[0], setBusy = st3[1];
    var st4 = useState(null); var result = st4[0], setResult = st4[1];
    var st5 = useState(""); var err = st5[0], setErr = st5[1];
    var pend = usePending("clp_search_pending");
    var pending = pend[0], setPending = pend[1];
    var pendCrime = usePending("clp_search_pending_crime");
    var pendingCrime = pendCrime[0], setPendingCrime = pendCrime[1];

    /* 界面被重建（切走再切回）时，如果上一次检索还没回来，接着等它 */
    useEffect(function () {
      if (!pending) return;
      setBusy(true);
      var alive = true;
      C.api("/cases/search", {
        method: "POST",
        body: JSON.stringify({
          query: pending, top_k: Number(topk) || 5, include_scores: true,
          crime_type: (pendingCrime || "").trim() || undefined,
        }),
      }).then(function (r) {
        if (r.code === 0 && r.data) setResult(r.data);
        else setErr((r && r.message) || "检索失败");
      }).catch(function (e) {
        if (e && e.status === 401) return;
        setErr(errText(e));
      }).then(function () { if (alive) { setBusy(false); setPending(""); } });
      /* 切走时把这一轮交给下一次挂载：记录留在 sessionStorage 里，由重建后的页面接着等 */
      return function () { alive = false; };
    }, [pending]);

    var run = function (ev) {
      if (ev && ev.preventDefault) ev.preventDefault();
      var query = q.trim();
      if (!query || busy) return;
      setBusy(true); setErr(""); setResult(null); setPendingCrime(crime); setPending(query);
    };

    var items = (result && result.items) || [];
    var route = result ? searchRoute(result) : "";

    return html`<div className="page" data-t="page-search"><div className="inner">
      <div className="sheet">
        <h3>类案检索</h3>
        <p className="lead">用案情描述检索历史判例，帮你判断同类事实在实务中怎么认定、怎么量刑。
          判例只作参考，不能替代对现行法条的核对。</p>
        <form onSubmit=${run}>
          <div className="row">
            <div className="field grow"><label>案情描述或法律问题</label>
              <input className="input" data-t="search-q" value=${q} onInput=${function (e) { setQ(e.target.value); }}
                placeholder="例如：公司业务员伪造公章对外签订合同骗取财物" /></div>
            <div className="field w"><label>罪名筛选（可选）</label>
              <input className="input" data-t="search-crime" value=${crime} onInput=${function (e) { setCrime(e.target.value); }} placeholder="如：合同诈骗" /></div>
            <div className="field" style=${{ width: "84px" }}><label>返回条数</label>
              <input className="input" type="number" min="1" max="20" value=${topk}
                onInput=${function (e) { setTopk(e.target.value); }} /></div>
            <button className="btn primary" type="submit" data-t="search-go" disabled=${busy || !q.trim()}>
              ${busy ? html`<span className="spin"></span> 检索中…` : "检索"}
            </button>
          </div>
        </form>
        <div style=${{ display: "flex", gap: "8px", flexWrap: "wrap", marginTop: "12px", alignItems: "center" }}>
          <span className="muted">试试：</span>
          ${CASE_EXAMPLES.map(function (t, i) {
            return html`<button className="btn sm quiet" key=${i} onClick=${function () { setQ(t); }}>${t}</button>`;
          })}
        </div>
      </div>
      ${err ? html`<${Notice} err>${err}</${Notice}>` : null}
      ${busy ? html`<${Loading} text="正在检索判例库…" />` : null}
      ${!busy && result && !items.length ? html`<div className="sheet"><p className="muted">没有检索到相似判例。换一种说法，把行为方式、后果或主体身份写得更具体一些再试。</p></div>` : null}
      ${items.length ? html`<p className="muted" style=${{ margin: "0 0 12px" }}>
          命中 ${items.length} 例${route ? " · " + route : ""}
        </p>` : null}
      ${result && (result.degraded || []).length ? html`<${Notice}>本次检索有环节没跑成（${result.degraded.map(function (d) {
          return DEGRADED_LABEL[d] || "其他环节";
        }).join("、")}），结果可能不全，重要判断请另行核对。</${Notice}>` : null}
      ${items.map(function (it, i) {
        var arts = it.law_articles || [];
        var score = Number(it.score);
        return html`<div className="sheet hit" key=${i} data-t="hit">
          <div className="top">
            <span className="crime">${C.safeStr(it.crime_type) || "未标注罪名"}</span>
            ${it.case_id ? html`<span className="cid">${C.safeStr(it.case_id)}</span>` : null}
            ${!isNaN(score) && score > 0 ? html`<div className="sim" title="相似度">
              <span className="track"><i style=${{ width: Math.round(Math.min(1, score) * 100) + "%" }}></i></span>
              ${Math.round(score * 100)}%
            </div>` : null}
          </div>
          ${arts.length ? html`<div className="arts">关联法条　${arts.map(C.safeStr).join("、")}</div>` : null}
          ${(it.sentence || it.fine) ? html`<div className="sent">
            ${it.sentence ? html`<b>刑期　</b>${C.safeStr(it.sentence)}　` : null}
            ${it.fine ? html`<b>罚金　</b>${C.safeStr(it.fine)}` : null}
          </div>` : null}
          ${it.fact ? html`<div className="fact"><span className="cap">案情摘要</span>${C.safeStr(it.fact)}</div>` : null}
          ${it.judgment_snippet ? html`<details>
            <summary>判决要旨${it.judgment_truncated ? "（已截断）" : ""}</summary>
            <div className="verdict">${C.safeStr(it.judgment_snippet)}</div>
          </details>` : null}
        </div>`;
      })}
    </div></div>`;
  }

  /* ================================================================== 案件库 */
  function CaseManage(props) {
    var user = props.user;
    var write = K.canWrite(user);
    var st = useState([]); var list = st[0], setList = st[1];
    var st1 = useState(true); var loading = st1[0], setLoading = st1[1];
    var st2 = useState(null); var sel = st2[0], setSel = st2[1];
    var st3 = useState(null); var detail = st3[0], setDetail = st3[1];
    var st4 = useState(""); var err = st4[0], setErr = st4[1];
    var st5 = useState(""); var title = st5[0], setTitle = st5[1];
    var st6 = useState(""); var desc = st6[0], setDesc = st6[1];
    var st7 = useState(""); var reportText = st7[0], setReportText = st7[1];
    var st8 = useState(false); var busy = st8[0], setBusy = st8[1];
    var st9 = useState(false); var editing = st9[0], setEditing = st9[1];
    var st10 = useState(""); var editTitle = st10[0], setEditTitle = st10[1];
    var st11 = useState(""); var editDesc = st11[0], setEditDesc = st11[1];
    var st12 = useState(null); var viewing = st12[0], setViewing = st12[1];
    var st13 = useState(false); var creating = st13[0], setCreating = st13[1];
    var st14 = useState(""); var filter = st14[0], setFilter = st14[1];
    var cst = K.useConfirm();
    var confirmNode = cst[0], ask = cst[1];

    var refresh = function () {
      setLoading(true); setErr("");
      C.api("/cases").then(function (r) {
        if (r.code === 0 && r.data) setList(r.data.cases || []);
        else setErr((r && r.message) || "加载失败");
      }).catch(function (e) { setErr(errText(e)); })
        .then(function () { setLoading(false); });
    };
    useEffect(function () { if (write) refresh(); }, []);

    var openCase = function (id) {
      setSel(id); setDetail(null); setErr(""); setEditing(false);
      return C.api("/cases/" + id).then(function (r) {
        if (r.code === 0 && r.data) {
          setDetail(r.data); setEditTitle(r.data.title || ""); setEditDesc(r.data.description || "");
          syncList(r.data);
        } else setErr((r && r.message) || "加载失败");
      }).catch(function (e) { setErr(errText(e)); });
    };

    /* 详情里的报告、文书份数与修改时间回写到列表那一行：
       列表是进页面时一次取回的，之后的保存 / 导入 / 删除都必须让左边那一行跟着变，
       否则左边写着"0 份报告"而右边明明躺着两份。 */
    var syncList = function (d) {
      if (!d || !d.id) return;
      setList(function (prev) {
        return prev.map(function (c) {
          return c.id === d.id ? Object.assign({}, c, {
            title: d.title, status: d.status, updated_at: d.updated_at,
            report_count: (d.reports || []).length, doc_count: (d.docs || []).length,
          }) : c;
        });
      });
    };

    var createCase = function (ev) {
      if (ev && ev.preventDefault) ev.preventDefault();
      var t = title.trim();
      if (!t) { setErr("请先填写案件标题"); return; }
      if (busy) return;
      setBusy(true); setErr("");
      C.api("/cases", { method: "POST", body: JSON.stringify({ title: t, description: desc || "" }) })
        .then(function (r) {
          if (r.code === 0 && r.data) {
            setTitle(""); setDesc(""); setCreating(false);
            setSel(r.data.id); setDetail(r.data); setEditTitle(r.data.title || ""); setEditDesc(r.data.description || "");
            setList(function (prev) { return [r.data].concat(prev); });
            props.toast("案件已创建", "ok");
          } else setErr((r && r.message) || "创建失败");
        }).catch(function (e) { setErr(errText(e)); })
        .then(function () { setBusy(false); });
    };

    var saveEdit = function () {
      if (!sel || busy) return;
      setBusy(true); setErr("");
      C.api("/cases/" + sel + "/update", {
        method: "POST",
        body: JSON.stringify({ title: editTitle.trim() || undefined, description: editDesc }),
      }).then(function (r) {
        if (r.code === 0 && r.data) {
          setDetail(r.data); setEditing(false); syncList(r.data);
          props.toast("案件已更新", "ok");
        } else setErr((r && r.message) || "更新失败");
      }).catch(function (e) { setErr(errText(e)); })
        .then(function () { setBusy(false); });
    };

    var archiveCase = function () {
      if (!sel || busy) return;
      setBusy(true); setErr("");
      C.api("/cases/" + sel + "/archive", { method: "POST", body: JSON.stringify({}) })
        .then(function (r) {
          if (r.code === 0 && r.data) {
            setDetail(r.data); syncList(r.data);
            props.toast("案件已归档", "ok");
          } else setErr((r && r.message) || "归档失败");
        }).catch(function (e) { setErr(errText(e)); })
        .then(function () { setBusy(false); });
    };

    var addReport = function () {
      if (!sel || !reportText.trim() || busy) return;
      setBusy(true); setErr("");
      C.api("/cases/" + sel + "/report", { method: "POST", body: JSON.stringify({ report_text: reportText, citations: [] }) })
        .then(function (r) {
          if (r.code === 0 && r.data) { setReportText(""); setDetail(r.data); syncList(r.data); props.toast("报告已保存", "ok"); }
          else setErr((r && r.message) || "保存报告失败");
        }).catch(function (e) { setErr(errText(e)); })
        .then(function () { setBusy(false); });
    };

    var importDoc = function (ev) {
      var files = ev.target.files ? Array.prototype.slice.call(ev.target.files) : [];
      if (!files.length || !sel) return;
      setBusy(true); setErr("");
      var ok = 0;
      var chain = Promise.resolve();
      files.forEach(function (f) {
        chain = chain.then(function () {
          return f.arrayBuffer().then(function (buf) {
            return C.api("/cases/" + sel + "/upload", {
              method: "POST",
              body: JSON.stringify({ filename: f.name, data: C.toBase64(new Uint8Array(buf)) }),
            });
          }).then(function (r) {
            if (r.code === 0 && r.data) ok++;
            else throw new Error((r && r.message) || ("导入 " + f.name + " 失败"));
          });
        });
      });
      chain.then(function () {
        return openCase(sel);
      }).then(function () {
        props.toast("已导入 " + ok + " 份文书", "ok");
      }).catch(function (e) { setErr(errText(e)); })
        .then(function () { setBusy(false); ev.target.value = ""; });
    };

    /* 删除失败时除了页面顶部的错误条，还在操作现场弹一条：详情很长，用户是滚到下面点的删除 */
    var fail = function (e) { setErr(errText(e)); props.toast(errText(e), "err"); };

    var delDoc = function (d) {
      ask("删除导入文书", "「" + (d.filename || "未命名") + "」删除后无法恢复。", "删除", true, function () {
        setBusy(true); setErr("");
        C.api("/cases/" + sel + "/doc/" + d.id, { method: "DELETE" })
          .then(function (r) { if (r.code === 0) return openCase(sel); throw new Error((r && r.message) || "删除失败"); })
          .then(function () { props.toast("文书已删除", "ok"); })
          .catch(fail)
          .then(function () { setBusy(false); });
      });
    };

    var delReport = function (rp) {
      ask("删除报告", "第 " + (rp.seq != null ? rp.seq : "?") + " 份报告删除后无法恢复。", "删除", true, function () {
        setBusy(true); setErr("");
        C.api("/cases/" + sel + "/report/" + rp.id, { method: "DELETE" })
          .then(function (r) { if (r.code === 0) return openCase(sel); throw new Error((r && r.message) || "删除失败"); })
          .then(function () { props.toast("报告已删除", "ok"); })
          .catch(fail)
          .then(function () { setBusy(false); });
      });
    };

    var delCase = function (c) {
      ask("删除案件", "「" + c.title + "」及其全部报告、导入文书都会一并删除，无法恢复。", "删除案件", true, function () {
        setBusy(true); setErr("");
        C.api("/cases/" + c.id, { method: "DELETE" })
          .then(function (r) {
            if (r.code !== 0) throw new Error((r && r.message) || "删除失败");
            setList(function (prev) { return prev.filter(function (x) { return x.id !== c.id; }); });
            if (sel === c.id) { setSel(null); setDetail(null); }
            props.toast("案件已删除", "ok");
          }).catch(fail)
          .then(function () { setBusy(false); });
      });
    };

    var expReport = function (rp) {
      if (!rp.report_text) return;
      props.exportDocx(rp.report_text, rp.citations || [], (detail && detail.title || "案件") + " 报告");
    };

    if (!write) {
      return html`<div className="page" data-t="page-cases"><div className="inner">
        <div className="sheet"><h3>案件库</h3>
          <${Notice}>当前身份（${C.roleLabel(user)}）没有 WRITE 权限，案件管理与文书导出只对律师和管理员开放。
            请用具备权限的账号登录。</${Notice}>
        </div>
      </div></div>`;
    }

    var shown = list.filter(function (c) {
      if (!filter.trim()) return true;
      return String(c.title || "").toLowerCase().indexOf(filter.trim().toLowerCase()) >= 0;
    });
    var reports = (detail && detail.reports) || [];
    var docs = (detail && detail.docs) || [];

    return html`<div className="page" data-t="page-cases"><div className="inner">
      ${err ? html`<${Notice} err>${err}</${Notice}>` : null}
      <div className="cases">
        <div className="list">
          <div className="sheet new">
            ${creating ? html`<div className="field"><label>案件标题<span className="req">*</span></label>
              <input className="input" data-t="case-new-title" value=${title} autoFocus
                onInput=${function (e) { setTitle(e.target.value); }}
                onKeyDown=${function (e) { if (e.key === "Enter") createCase(e); }}
                placeholder="如：XX 公司合同诈骗合规研判" /></div>
            <div className="field"><label>案件描述（可选）</label>
              <textarea className="area" data-t="case-new-desc" value=${desc} style=${{ minHeight: "56px" }}
                onInput=${function (e) { setDesc(e.target.value); }} placeholder="当事人、事由、进展等"></textarea></div>
            <div style=${{ display: "flex", gap: "8px", marginTop: "10px" }}>
              <button className="btn primary" data-t="case-create" disabled=${busy || !title.trim()} onClick=${createCase}>${busy ? "创建中…" : "创建"}</button>
              <button className="btn quiet" onClick=${function () { setCreating(false); setTitle(""); setDesc(""); }}>取消</button>
            </div>`
            : html`<button className="btn primary" data-t="case-new" style=${{ width: "100%", justifyContent: "center" }}
              onClick=${function () { setCreating(true); }}><${Icon} name="plus" size=${15} /> 新建案件</button>`}
          </div>
          ${list.length > 3 ? html`<input className="input" data-t="case-filter" value=${filter} style=${{ marginBottom: "10px" }}
            placeholder="按标题筛选" onInput=${function (e) { setFilter(e.target.value); }} />` : null}
          ${loading ? html`<${Loading} />` : null}
          ${!loading && !list.length ? html`<p className="muted" style=${{ padding: "6px 4px" }}>还没有案件。先新建一个，把研判结论保存进去。</p>` : null}
          ${!loading && list.length && !shown.length ? html`<p className="muted" style=${{ padding: "6px 4px" }}>没有标题包含「${filter}」的案件。</p>` : null}
          ${shown.map(function (c) {
            var n = c.report_count != null ? c.report_count : (c.reports ? c.reports.length : 0);
            return html`<div key=${c.id} data-t="case-item" className=${"docket case" + (sel === c.id ? " on" : "")}
              onClick=${function () { openCase(c.id); }}>
              <div className="t">${c.title}</div>
              <div className="m">
                <span className=${"tag" + (c.status === "archived" ? " arc" : "")}>${c.status === "archived" ? "已归档" : "在办"}</span>
                <span data-t="case-count">${n} 份报告${c.doc_count ? " · " + c.doc_count + " 份材料" : ""}</span> · ${c.updated_at || ""}
              </div>
            </div>`;
          })}
        </div>

        <div className="sheet case-detail">
          ${!detail ? html`<p className="muted" style=${{ padding: "20px 0" }}>从左侧选择一个案件查看详情，或新建一个。</p>` : html`<div>
            <div className="ttl">
              ${editing ? html`<input className="input" data-t="case-edit-title" value=${editTitle} style=${{ fontSize: "17px", fontWeight: 600 }}
                onInput=${function (e) { setEditTitle(e.target.value); }} />`
              : html`<h2 data-t="case-title">${detail.title}</h2>`}
            </div>
            <div className="meta">${detail.status === "archived" ? "已归档" : "在办"} · 创建于 ${detail.created_at || "—"} · 更新于 ${detail.updated_at || "—"}</div>
            <div style=${{ display: "flex", gap: "8px", marginTop: "12px", flexWrap: "wrap" }}>
              ${editing ? html`<button className="btn primary sm" data-t="case-save" disabled=${busy} onClick=${saveEdit}>保存</button>
                <button className="btn quiet sm" onClick=${function () { setEditing(false); setEditTitle(detail.title); setEditDesc(detail.description); }}>取消</button>`
              : html`<button className="btn sm" data-t="case-edit" onClick=${function () { setEditing(true); }}><${Icon} name="edit" size=${14} /> 编辑</button>`}
              ${detail.status !== "archived" ? html`<button className="btn sm" data-t="case-archive" disabled=${busy} onClick=${archiveCase}>归档</button>` : null}
              <span style=${{ flex: 1 }}></span>
              <button className="btn sm danger" data-t="case-delete" disabled=${busy} onClick=${function () { delCase(detail); }}>删除案件</button>
            </div>
            ${editing ? html`<div className="field" style=${{ marginTop: "12px" }}><label>案件描述</label>
              <textarea className="area" data-t="case-edit-desc" value=${editDesc} onInput=${function (e) { setEditDesc(e.target.value); }}></textarea></div>`
            : html`<div className="sec"><h3>案件描述</h3>
              <div className="desc">${detail.description || "（还没有填写描述）"}</div></div>`}

            <div className="sec">
              <h3>咨询报告<span className="n">${reports.length} 份</span></h3>
              ${reports.length ? reports.map(function (rp) {
                return html`<div className="report" key=${rp.id} data-t="report">
                  <div className="rh"><span className="grow">第 ${rp.seq != null ? rp.seq : "?"} 份 · ${rp.created_at || ""}</span>
                    <button className="btn sm" data-t="report-export" onClick=${function () { expReport(rp); }}><${Icon} name="download" size=${14} /> 导出 Word</button>
                    <button className="btn sm danger" data-t="report-delete" onClick=${function () { delReport(rp); }}>删除</button>
                  </div>
                  <div className="rb"><${Markdown} text=${rp.report_text || ""} tight=${true} /></div>
                </div>`;
              }) : html`<p className="muted">这个案件下还没有报告。在「咨询研判」里完成一次研判后，点「保存到案件」即可归入此处。</p>`}
              <div className="field" style=${{ marginTop: "14px" }}>
                <label>新增报告</label>
                <textarea className="area" data-t="report-new" value=${reportText} onInput=${function (e) { setReportText(e.target.value); }}
                  placeholder="粘贴或录入本案件的咨询结论、法律意见，保存为一份报告"></textarea>
                <div style=${{ display: "flex", gap: "8px", marginTop: "8px" }}>
                  <button className="btn primary" data-t="report-add" disabled=${busy || !reportText.trim()} onClick=${addReport}>保存到案件</button>
                </div>
              </div>
            </div>

            <div className="sec">
              <h3>案件材料<span className="n">${docs.length} 份</span></h3>
              ${docs.length ? docs.map(function (d) {
                return html`<div className="filerow" key=${d.id}>
                  <${Icon} name="file" size=${16} />
                  <span className="nm">${d.filename || "（未命名）"}</span>
                  <span className="sz">${(d.doc_text || "").length} 字 · ${d.created_at || ""}</span>
                  <button className="btn sm quiet" data-t="doc-view" onClick=${function () { setViewing(d); }}>查看</button>
                  <button className="btn sm danger" data-t="doc-delete" onClick=${function () { delDoc(d); }}>删除</button>
                </div>`;
              }) : html`<p className="muted">还没有导入材料。支持 txt、md、docx、pdf。</p>`}
              <label className="btn" style=${{ marginTop: "10px", cursor: "pointer" }}>
                <${Icon} name="plus" size=${15} /> 导入文书
                <input type="file" data-t="doc-upload" accept=".txt,.md,.docx,.pdf" multiple onChange=${importDoc} style=${{ display: "none" }} />
              </label>
            </div>
          </div>`}
        </div>
      </div>
      ${viewing ? html`<${C.Modal} title=${viewing.filename || "未命名文书"} wide=${true} onClose=${function () { setViewing(null); }}>
        <p className="muted" style=${{ marginBottom: "10px" }}>导入于 ${viewing.created_at || ""} · ${(viewing.doc_text || "").length} 字</p>
        <div className="plain selectable">${viewing.doc_text || "（空内容）"}</div>
      <//>` : null}
      ${confirmNode}
    </div></div>`;
  }

  /* ================================================================== 用户管理 */
  function UserManage(props) {
    var user = props.user;
    var st = useState([]); var users = st[0], setUsers = st[1];
    var st1 = useState(true); var loading = st1[0], setLoading = st1[1];
    var st2 = useState(""); var err = st2[0], setErr = st2[1];
    var st3 = useState(""); var uname = st3[0], setUname = st3[1];
    var st4 = useState(""); var pwd = st4[0], setPwd = st4[1];
    var st5 = useState("legal_staff"); var role = st5[0], setRole = st5[1];
    var st6 = useState(""); var dname = st6[0], setDname = st6[1];
    var st7 = useState(false); var busy = st7[0], setBusy = st7[1];
    var cst = K.useConfirm();
    var confirmNode = cst[0], ask = cst[1];

    var refresh = function () {
      setLoading(true); setErr("");
      C.api("/auth/users").then(function (r) {
        if (r.code === 0) setUsers((r.data && r.data.users) || []);
        else setErr((r && r.message) || "加载用户列表失败");
      }).catch(function (e) { setErr(errText(e)); })
        .then(function () { setLoading(false); });
    };
    useEffect(function () { refresh(); }, []);

    var create = function (ev) {
      if (ev && ev.preventDefault) ev.preventDefault();
      var u = uname.trim();
      if (!u || !pwd || busy) return;
      setBusy(true); setErr("");
      C.api("/auth/register", { method: "POST", body: JSON.stringify({ username: u, password: pwd, role: role, display_name: dname || u }) })
        .then(function (r) {
          if (r.code !== 0) throw new Error((r && r.message) || "创建失败");
          props.toast("用户 " + u + " 已创建（" + C.roleLabel({ role: role }) + "）", "ok");
          setUname(""); setPwd(""); setDname("");
          return refresh();
        }).catch(function (e) { setErr(errText(e)); })
        .then(function () { setBusy(false); });
    };

    var patchUser = function (u, body, msg) {
      C.api("/auth/users/update", { method: "POST", body: JSON.stringify(Object.assign({ username: u.username }, body)) })
        .then(function (r) {
          if (r.code !== 0) throw new Error((r && r.message) || "操作失败");
          props.toast(msg, "ok");
          return refresh();
        }).catch(function (e) { props.toast(errText(e), "err"); });
    };

    var removeUser = function (u) {
      ask("删除用户", "删除后「" + u.username + "」将无法登录，此操作不可撤销。", "删除", true, function () {
        C.api("/auth/users/" + encodeURIComponent(u.username), { method: "DELETE" })
          .then(function (r) {
            if (r.code !== 0) throw new Error((r && r.message) || "删除失败");
            props.toast("已删除用户 " + u.username, "ok");
            return refresh();
          }).catch(function (e) { props.toast(errText(e), "err"); });
      });
    };

    return html`<div className="page" data-t="page-users"><div className="inner">
      <div className="sheet">
        <h3>用户管理</h3>
        <p className="lead">只有管理员可以创建和管理用户。所有用户都属于当前租户 <b>${user.tenant_id}</b>，
          不同租户之间的案件与会话互相隔离。不能修改或删除自己的账号。</p>
        ${err ? html`<${Notice} err>${err}</${Notice}>` : null}
        ${loading ? html`<${Loading} />` : null}
        ${!loading && !users.length && !err ? html`<p className="muted">当前租户还没有用户。</p>` : null}
        ${users.length ? html`<table className="grid">
          <thead><tr><th>用户</th><th>角色</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>${users.map(function (u) {
            var me = u.username === user.username;
            return html`<tr key=${u.username} data-t="user-row">
              <td><div className="nm">${u.username}${me ? html` <span className="sub">（我）</span>` : null}</div>
                <div className="sub">${u.display_name || ""}${u.display_name ? " · " : ""}${u.tenant_id}</div></td>
              <td>
                <select className="select" data-t="user-role" disabled=${me} value=${u.role}
                  aria-label=${"修改 " + u.username + " 的角色"}
                  onChange=${function (e) { patchUser(u, { role: e.target.value }, "已将 " + u.username + " 的角色改为 " + C.roleLabel({ role: e.target.value })); }}>
                  ${C.ROLES.map(function (r) { return html`<option key=${r.v} value=${r.v}>${r.l}</option>`; })}
                </select>
              </td>
              <td><span className=${"state " + (u.active ? "on" : "off")}>${u.active ? "启用" : "已禁用"}</span></td>
              <td><div className="acts">
                <button className="btn sm" data-t="user-toggle" disabled=${me}
                  onClick=${function () { patchUser(u, { active: !u.active }, (u.active ? "已禁用 " : "已启用 ") + u.username); }}>
                  ${u.active ? "禁用" : "启用"}</button>
                <button className="btn sm danger" data-t="user-delete" disabled=${me} onClick=${function () { removeUser(u); }}>删除</button>
              </div></td>
            </tr>`;
          })}</tbody>
        </table>` : null}
      </div>

      <div className="sheet">
        <h3>新建用户</h3>
        <form onSubmit=${create}>
          <div className="row">
            <div className="field grow"><label>用户名<span className="req">*</span></label>
              <input className="input" data-t="new-username" value=${uname} onInput=${function (e) { setUname(e.target.value); }} placeholder="登录用户名" /></div>
            <div className="field grow"><label>密码（至少 8 位）<span className="req">*</span></label>
              <input className="input" type="password" data-t="new-password" value=${pwd} onInput=${function (e) { setPwd(e.target.value); }} placeholder="初始密码" /></div>
            <div className="field"><label>角色</label>
              <select className="select" data-t="new-role" value=${role} onChange=${function (e) { setRole(e.target.value); }}>
                ${C.ROLES.map(function (r) { return html`<option key=${r.v} value=${r.v}>${r.l}</option>`; })}
              </select></div>
            <div className="field grow"><label>显示名（可选）</label>
              <input className="input" data-t="new-display" value=${dname} onInput=${function (e) { setDname(e.target.value); }} placeholder="如：张律师" /></div>
            <button className="btn primary" type="submit" data-t="user-create" disabled=${busy || !uname.trim() || !pwd}>${busy ? "创建中…" : "创建用户"}</button>
          </div>
        </form>
      </div>
      ${confirmNode}
    </div></div>`;
  }

  /* ================================================================== 系统信息 */
  var HEALTH_LABEL = {
    status: "状态", graph_ok: "编排图就绪", env: "运行环境", model: "模型",
    warmup_on_build: "启动预热", mock: "模拟模式", auth: "登录校验",
  };
  var HEALTH_VALUE = { ok: "正常", degraded: "降级", error: "异常", on: "开启", off: "关闭" };

  function SystemInfo() {
    var st = useState(null); var health = st[0], setHealth = st[1];
    var st1 = useState(""); var mermaid = st1[0], setMermaid = st1[1];
    var st2 = useState("health"); var tab = st2[0], setTab = st2[1];
    var st3 = useState(false); var busy = st3[0], setBusy = st3[1];
    var st4 = useState(""); var err = st4[0], setErr = st4[1];
    var st5 = useState(true); var graph = st5[0], setGraph = st5[1];

    var loadHealth = function () {
      setBusy(true); setErr("");
      C.api("/health").then(function (r) { setHealth(r.data || r); })
        .catch(function (e) { setErr(errText(e)); })
        .then(function () { setBusy(false); });
    };
    var loadMermaid = function () {
      setBusy(true); setErr("");
      C.request("/mermaid").then(function (res) {
        if (!res.ok) throw { status: res.status, message: "读取编排图失败（HTTP " + res.status + "）" };
        return res.text();
      }).then(function (t) { setMermaid(t); })
        .catch(function (e) { setErr(errText(e)); })
        .then(function () { setBusy(false); });
    };
    useEffect(function () { loadHealth(); }, []);
    useEffect(function () { if (tab === "mermaid" && !mermaid) loadMermaid(); }, [tab]);

    /* ---------------- 编排图：把 Mermaid 源码画成节点连线图（不引入任何图表库） ----------------
       画法是固定的：主链路竖排在中间，条件分支与跳步走右侧，回环（回到前面重做）走左侧虚线，
       兜底单独一列并直接结束。源码里出现不认识的节点时退回通用网格 —— 宁可画得朴素，也不能画错。 */
    var SPINE = ["__start__", "intake", "router", "retrieve", "retrieval_gate", "adversarial",
      "analyze", "draft", "validate", "validation_gate", "finalize", "human_review", "__end__"];
    var EDGE_LABEL = { analyze: "进入研判", END: "结束" };
    var NW = 176, NH = 36, PITCH = 50, TOP = 12, SL = 84, SW = 150, LANE = 14;
    var CX = SL + NW / 2, SR = SL + NW, BUS = SR + 60, FX = BUS + 22;
    var GW = FX + SW + 14, GH = (SPINE.length - 1) * PITCH + NH + 24;
    var isPill = function (n) { return n === "__start__" || n === "__end__"; };
    var cy = function (n) { return TOP + SPINE.indexOf(n) * PITCH + NH / 2; };
    var nTop = function (n) { return cy(n) - (isPill(n) ? 14 : NH / 2); };
    var nBot = function (n) { return cy(n) + (isPill(n) ? 14 : NH / 2); };
    var nRight = function (n) { return isPill(n) ? CX + 48 : SR; };
    var nLeft = function (n) { return isPill(n) ? CX - 48 : SL; };

    /* 折线转角处倒圆角：让正交的连线看起来是"走线"，而不是生硬的折线 */
    function ortho(pts, r) {
      var d = "M" + pts[0][0] + " " + pts[0][1];
      for (var i = 1; i < pts.length - 1; i++) {
        var p0 = pts[i - 1], p1 = pts[i], p2 = pts[i + 1];
        var d1 = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]), d2 = Math.hypot(p2[0] - p1[0], p2[1] - p1[1]);
        var rr = Math.min(r, d1 / 2, d2 / 2);
        d += "L" + (p1[0] + (p0[0] - p1[0]) / d1 * rr) + " " + (p1[1] + (p0[1] - p1[1]) / d1 * rr)
          + "Q" + p1[0] + " " + p1[1] + " " + (p1[0] + (p2[0] - p1[0]) / d2 * rr) + " " + (p1[1] + (p2[1] - p1[1]) / d2 * rr);
      }
      var last = pts[pts.length - 1];
      return d + "L" + last[0] + " " + last[1];
    }

    var Graph = function () {
      if (!mermaid) return html`<${Loading} text="正在读取编排图…" />`;
      var nodes = [], edges = [], seen = {};
      mermaid.split(/\r?\n/).forEach(function (line) {
        /* 两种写法都要认：a --> b / a -.-> b / a -. 文字 .-> b / a -->|文字| b */
        var e = line.match(/^\s*(\w+)\s*-\.?\s*(.*?)\s*\.?->\s*(\w+)/);
        if (!e) return;
        var a = e[1], b = e[3];
        var raw = e[2].replace(/&nbsp;/g, " ").trim().replace(/^\|([^|]*)\|$/, "$1").trim();
        [a, b].forEach(function (n) {
          if (!seen[n]) { seen[n] = true; nodes.push(n); }
        });
        edges.push({ a: a, b: b, label: EDGE_LABEL[raw] || "" });
      });
      if (!nodes.length) return html`<div className="src">${mermaid}</div>`;

      /* fallback 不在主链路名单里，它是单独一列；其余节点必须都认得 */
      var known = nodes.indexOf("fallback") >= 0 && nodes.every(function (n) {
        return n === "fallback" || SPINE.indexOf(n) >= 0;
      });
      var lines = [], body = null;

      if (known) {
        var stubs = [], backs = [], skips = [];
        edges.forEach(function (e) {
          var ia = SPINE.indexOf(e.a), ib = SPINE.indexOf(e.b);
          if (e.b === "fallback") { stubs.push(e); return; }
          if (e.a === "fallback") {
            lines.push({ d: ortho([[FX + SW / 2, nBot("adversarial")], [FX + SW / 2, cy(e.b) + 7], [nRight(e.b), cy(e.b) + 7]], 7), cls: "br", arrow: true });
            return;
          }
          if (ib === ia + 1) {
            lines.push({ d: "M" + CX + " " + nBot(e.a) + "L" + CX + " " + nTop(e.b), cls: "main", arrow: true,
              label: e.label, lx: CX + 8, ly: (nBot(e.a) + nTop(e.b)) / 2 + 3.5 });
            return;
          }
          (ib > ia ? skips : backs).push(e);
        });
        /* 跨度短的走里侧：外侧的线从更低的出口离开、更高的入口进入，彼此不在同一行上重叠 */
        var span = function (e) { return Math.abs(SPINE.indexOf(e.b) - SPINE.indexOf(e.a)); };
        skips.sort(function (x, y) { return span(x) - span(y); }).forEach(function (e, i) {
          var x = SR + LANE * (i + 1), ya = cy(e.a) - 9, yb = cy(e.b) - (isPill(e.b) ? 7 : 9);
          lines.push({ d: ortho([[SR, ya], [x, ya], [x, yb], [nRight(e.b), yb]], 6), cls: "br", arrow: true,
            label: e.label, lx: x + 5, ly: (ya + yb) / 2 + 3.5 });
        });
        backs.sort(function (x, y) { return span(x) - span(y); }).forEach(function (e, i) {
          var x = SL - LANE * ((i % 5) + 1), ya = cy(e.a) + 9, yb = cy(e.b) - 9;
          lines.push({ d: ortho([[SL, ya], [x, ya], [x, yb], [nLeft(e.b), yb]], 6), cls: "bk", arrow: true });
        });
        if (stubs.length) {
          /* 兜底通道：各分支汇到一条竖线上，再进兜底节点 */
          var ys = stubs.map(function (e) { return cy(e.a) + 9; });
          stubs.forEach(function (e) {
            var y = cy(e.a) + 9;
            lines.push({ d: "M" + SR + " " + y + "L" + BUS + " " + y, cls: "br" });
          });
          lines.push({ d: "M" + BUS + " " + Math.min.apply(null, ys) + "L" + BUS + " " + Math.max.apply(null, ys), cls: "br" });
          lines.push({ d: "M" + BUS + " " + cy("adversarial") + "L" + FX + " " + cy("adversarial"), cls: "br", arrow: true });
        }
        body = html`<g>
          ${SPINE.map(function (n) {
            if (nodes.indexOf(n) < 0) return null;
            var c = cy(n);
            if (isPill(n)) {
              return html`<g key=${n}>
                <rect x=${CX - 48} y=${c - 14} width="96" height="28" rx="14" fill="#EDF0ED" stroke="#C9D1CC" />
                <text x=${CX} y=${c + 4} textAnchor="middle" fontSize="12" fill="#16242A">${n === "__start__" ? "开始" : "结束"}</text>
              </g>`;
            }
            var gate = /_gate$|human_review|fallback/.test(n);
            return html`<g key=${n}>
              <rect x=${SL} y=${c - NH / 2} width=${NW} height=${NH} rx="3"
                fill=${gate ? "#F6EEDB" : "#FBFBF8"} stroke=${gate ? "#DCCB9F" : "#C9D1CC"} />
              <text x=${CX} y=${c - 2} textAnchor="middle" fontSize="12" fill="#16242A">${C.NODE_LABEL[n] || n}</text>
              <text x=${CX} y=${c + 12} textAnchor="middle" fontSize="9.5" fill="#74858A">${n}</text>
            </g>`;
          })}
          <g>
            <rect x=${FX} y=${nTop("adversarial")} width=${SW} height=${NH} rx="3" fill="#F6EEDB" stroke="#DCCB9F" />
            <text x=${FX + SW / 2} y=${cy("adversarial") - 2} textAnchor="middle" fontSize="12" fill="#16242A">${C.NODE_LABEL.fallback}</text>
            <text x=${FX + SW / 2} y=${cy("adversarial") + 12} textAnchor="middle" fontSize="9.5" fill="#74858A">fallback</text>
          </g>
        </g>`;
      } else {
        /* 通用网格：每行四个，节点之间直接连线 */
        var x = {}, y = {};
        nodes.forEach(function (n, i) { x[n] = (i % 4) * 196 + 22; y[n] = Math.floor(i / 4) * 78 + 18; });
        edges.forEach(function (e) {
          lines.push({ d: "M" + (x[e.a] + 82) + " " + (y[e.a] + 22) + "L" + (x[e.b] + 82) + " " + (y[e.b] + 22), cls: "br", arrow: true });
        });
        body = html`<g>${nodes.map(function (n) {
          var gate = /_gate$|human_review|fallback/.test(n);
          return html`<g key=${n}>
            <rect x=${x[n]} y=${y[n]} width="164" height="44" rx="3"
              fill=${gate ? "#F6EEDB" : "#FBFBF8"} stroke=${gate ? "#DCCB9F" : "#C9D1CC"} />
            <text x=${x[n] + 82} y=${y[n] + 21} textAnchor="middle" fontSize="12" fill="#16242A">${C.NODE_LABEL[n] || n}</text>
            <text x=${x[n] + 82} y=${y[n] + 36} textAnchor="middle" fontSize="9.5" fill="#74858A">${n}</text>
          </g>`;
        })}</g>`;
      }

      var vw = known ? GW : 4 * 196 + 20, vh = known ? GH : Math.ceil(nodes.length / 4) * 78 + 20;
      return html`<div className="graphwrap" data-t="mermaid-graph">
        <svg viewBox=${"0 0 " + vw + " " + vh} width=${vw} height=${vh} role="img" aria-label="多智能体编排图">
          <defs>
            <marker id="arw" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
              <path d="M0 0L10 5L0 10z" fill="#8A999B" /></marker>
            <marker id="arb" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
              <path d="M0 0L10 5L0 10z" fill="#5E8088" /></marker>
          </defs>
          ${lines.map(function (l, i) {
            return html`<g key=${i}>
              <path d=${l.d} className=${"gl " + l.cls} markerEnd=${l.arrow ? (l.cls === "bk" ? "url(#arb)" : "url(#arw)") : undefined} />
              ${l.label ? html`<text x=${l.lx} y=${l.ly} fontSize="10" fill="#74858A">${l.label}</text>` : null}
            </g>`;
          })}
          ${body}
        </svg>
        ${known ? html`<ul className="glegend">
          <li><i className="main"></i>粗线：主链路，自上而下依次经过</li>
          <li><i className="br"></i>细线：条件分支，或跳过中间环节</li>
          <li><i className="bk"></i>虚线：退回前面的环节重做</li>
          <li><i className="gate"></i>浅色底：质量闸门、人工复核与兜底</li>
          <li className="note">人工复核可以认可出具、退回修改（回到研判）或直接退回；<br />依据不足或无法生成时走兜底，直接结束。</li>
        </ul>` : null}
      </div>`;
    };

    return html`<div className="page" data-t="page-system"><div className="inner">
      <div className="sheet">
        <div style=${{ display: "flex", alignItems: "center", gap: "10px", marginBottom: "14px", flexWrap: "wrap" }}>
          <h3 style=${{ margin: 0 }}>系统信息</h3>
          <span style=${{ flex: 1 }}></span>
          <div className="seg">
            <button className=${tab === "health" ? "on" : ""} data-t="sys-health" onClick=${function () { setTab("health"); }}>运行状态</button>
            <button className=${tab === "mermaid" ? "on" : ""} data-t="sys-mermaid" onClick=${function () { setTab("mermaid"); }}>编排图</button>
          </div>
          <button className="btn sm" data-t="sys-refresh" disabled=${busy} onClick=${function () { if (tab === "health") loadHealth(); else loadMermaid(); }}>刷新</button>
        </div>
        ${err ? html`<${Notice} err>${err}</${Notice}>` : null}
        ${busy && !health ? html`<${Loading} />` : null}
        ${tab === "health" && health ? html`<div className="facts" data-t="health">
          ${Object.keys(health).map(function (k) {
            var v = health[k];
            var text = HEALTH_VALUE[v] || (typeof v === "boolean" ? (v ? "是" : "否") : String(v));
            return html`<div className="row" key=${k}><span className="k">${HEALTH_LABEL[k] || k}</span><span className="v">${text}</span></div>`;
          })}
        </div>` : null}
        ${tab === "mermaid" ? html`<div>
          <div style=${{ display: "flex", gap: "8px", marginBottom: "12px", alignItems: "center" }}>
            <span className="muted">${graph ? "连线图由本机服务返回的编排描述绘制" : "编排描述原文（Mermaid 语法）"}</span>
            <span style=${{ flex: 1 }}></span>
            <button className="btn sm quiet" data-t="mermaid-toggle" onClick=${function () { setGraph(!graph); }}>${graph ? "看源码" : "看连线图"}</button>
          </div>
          ${graph ? html`<${Graph} />` : html`<div className="src selectable" data-t="mermaid-src">${mermaid || "加载中…"}</div>`}
        </div>` : null}
      </div>
      <div className="sheet">
        <h3>关于本客户端</h3>
        <div className="facts">
          <div className="row"><span className="k">运行方式</span><span className="v">桌面客户端 · 本机服务</span></div>
          <div className="row"><span className="k">界面内核</span><span className="v">WebView2 ${C.BOOT && C.BOOT.runtime ? C.BOOT.runtime : ""}</span></div>
          <div className="row"><span className="k">服务地址</span><span className="v">${C.API}</span></div>
          <div className="row"><span className="k">浏览器入口</span><span className="v">无（本服务不提供网页）</span></div>
        </div>
      </div>
    </div></div>`;
  }

  global.CLPPages = { CaseSearch: CaseSearch, CaseManage: CaseManage, UserManage: UserManage, SystemInfo: SystemInfo };
})(window);
