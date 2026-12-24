# -*- coding: utf-8 -*-
"""
validate 节点「类案引用被误判为编造」的归因与修复验证

背景：用户报"合规校验未通过 0/100：引用了两个类案案号，但参考法条中不存在任何案例，
      属于编造引用"。本脚本用同一份待校验文书跑三种组合，定位根因：
  A 修复前（user 无【参考类案】区块）—— 预期复现 fatal，证明 bug 存在
  B 修复后 + 思考关 —— 预期通过
  C 修复后 + 思考开 —— 判断 validate 是否必须保留思考

用法：
    python tests/diag_validate_ab.py
注意：真实调用 DeepSeek（3 次，约 1 分钟）+ 本地检索。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from app.graph import llm, prompts  # noqa: E402

QUERY = "公司为降低税负，让关联公司为自己虚开增值税专用发票，税额 60 万元，刑事风险？"

# 模拟一份 draft 正常产出、且内联引注了类案的文书（人工构造，用于稳定复现）
DOC = {
    "title": "关于公司销售部门虚开增值税发票行为刑事风险的法律意见书",
    "sections": [
        {"heading": "二、事实概述",
         "content": "公司销售部门为降低税负，通过关联公司开具增值税专用发票，涉及税额约 60 万元。"},
        {"heading": "三、法律分析",
         "content": "依照《中华人民共和国刑法》第二百零五条的规定，虚开增值税专用发票的，"
                    "处三年以下有期徒刑或者拘役，并处罚金（参见《中华人民共和国刑法》第二百零五条）。"
                    "若虚开的是增值税专用发票以外的其他发票，则适用第二百零五条之一（"
                    "参见《中华人民共和国刑法》第二百零五条之一）。"
                    "参照类案〔{case1}〕（虚开增值税专用发票罪）的裁判要旨，"
                    "类似事实情形下司法实践倾向于认定构成该罪；"
                    "另参照类案〔{case2}〕的量刑情节认定退缴税款可从宽处理。"},
        {"heading": "四、风险提示", "content": "风险等级：高。"},
        {"heading": "六、声明与保留",
         "content": "本意见为咨询建议，不构成执业律师的正式法律意见，不能替代专业律师的当面咨询与判断。"},
    ],
    "citations": [],
    "risk_statement": "存在被认定为虚开增值税专用发票罪的风险，风险等级为高。",
    "reserved_matters": ["虚开的具体类型与数额尚未查清"],
}


def _precedents() -> List[Dict[str, Any]]:
    """优先取真实判例；判例库不可用时退回人工卡片（案号取用户报告中的真实值）。"""
    try:
        from app.rag import case_retriever
        r = case_retriever.hybrid_search_cases(QUERY, top_k=2)
        items = r.get("items") or []
        if items:
            for it in items:
                it["doc_type"] = "判例"
            return items
    except Exception as e:  # noqa: BLE001
        print(f"（判例检索不可用，改用人工卡片：{type(e).__name__}）")
    return [
        {"doc_type": "判例", "case_id": "5e91eb2d-93b8-422b-8d78-c553c43756f5",
         "crime_type": ["虚开增值税专用发票罪"], "law_articles": [205],
         "fact": "被告单位在无真实交易的情况下，让关联公司为自己开具增值税专用发票，税额 60 万元。",
         "judgment_snippet": "判处有期徒刑二年，缓刑三年，并处罚金。"},
        {"doc_type": "判例", "case_id": "ca7221d6-f421-49de-a2ab-e726cb702f09",
         "crime_type": ["虚开增值税专用发票罪"], "law_articles": [205],
         "fact": "被告单位虚开增值税专用发票后主动补缴税款，具有悔罪表现。",
         "judgment_snippet": "从轻处罚，判处有期徒刑一年，缓刑二年。"},
    ]


def run(user: str, thinking: bool, label: str, max_tokens: int = None) -> None:
    t0 = time.time()
    data, usage, err = None, {}, None
    try:
        data, usage = llm.chat_json(
            prompts.VALIDATION_SYSTEM, user,
            tag="validation", temperature=config.LLM_TEMPERATURE_VALIDATE,
            max_tokens=max_tokens or config.LLM_MAX_TOKENS_VALIDATE,
            required_keys=["passed"], thinking=thinking,
        )
    except Exception as e:  # noqa: BLE001
        err = str(e)[:120]
    mode = "开" if thinking else ("按配置" if thinking is None else "关")
    print(f"\n--- {label}（思考{mode}）--- {time.time() - t0:.1f}s")
    if err:
        print(f"    调用失败: {err}")
        return
    issues = data.get("issues") or []
    print(f"    passed={data.get('passed')} score={data.get('score')} "
          f"| issues={len(issues)} | 思考tok={usage.get('reasoning_tokens')}")
    for i in issues:
        if isinstance(i, dict):
            print(f"      [{i.get('level')}] {str(i.get('problem'))[:90]}")


def main() -> None:
    from app.rag import retriever

    hits = retriever.hybrid_search(QUERY, top_k=5)
    law = [it for it in hits["items"] if it.get("doc_type") != "判例"]
    prec = _precedents()
    print(f"召回法条: {[a['article_no'] for a in law]} | 判例: {len(prec)} 例 "
          f"{[p.get('case_id', '')[:8] for p in prec]}")

    # 干净数据：只引用本轮确实召回的条文（第二百零五条 与 第二百零五条之一），
    # 避免把未召回的条文塞进 citations 而制造出"真实的"幻觉，干扰归因。
    law205 = [a for a in law if a.get("article_no") == 205][:2]
    refs = [a.get("article_ref", "") for a in law205]
    print(f"文书引用条文: {refs}")

    doc = json.loads(json.dumps(DOC)
                     .replace("{case1}", prec[0]["case_id"])
                     .replace("{case2}", prec[-1]["case_id"])
                     .replace("第二百零五条之一", refs[1] if len(refs) > 1 else "第二百零五条之一")
                     .replace("第二百零五条", refs[0] if refs else "第二百零五条"))
    doc["citations"] = [
        {"article_id": a["article_id"], "article_ref": a["article_ref"],
         "point": "界定虚开发票类犯罪的构成要件与法定刑"} for a in law205
    ]

    state: Dict[str, Any] = {
        "user_query": QUERY,
        "retrieved_articles": law + prec,
        "document": doc,
        "analysis": {"legal_basis": doc["citations"], "risk_level": "high"},
    }

    user_fixed = prompts.build_validation_user(state)

    # 修复前模拟：把【参考类案】区块整段删掉，其余保持一致
    i = user_fixed.find("【参考类案】")
    j = user_fixed.find("【待校验内容】")
    user_old = (user_fixed[:i] + user_fixed[j:]) if i != -1 and j > i else user_fixed

    only = sys.argv[1] if len(sys.argv) > 1 else ""
    if only != "b":
        run(user_old, None, "A 无参考类案（按配置默认思考）")
    # thinking=None → 走 config.LLM_THINKING_BY_ROLE["validation"]，即线上真实行为
    run(user_fixed, None, "B 修复后（按配置默认思考）")
    if only != "b":
        run(user_fixed, False, "C 对照：强制关闭思考")


if __name__ == "__main__":
    main()
