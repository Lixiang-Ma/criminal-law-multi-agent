# -*- coding: utf-8 -*-
"""
导入文书「多份 + 逐份删除」回归验证（零依赖）

覆盖：
1. 追加两份导入文书后，docs 有 2 条，且案件 description 不被覆盖；
2. 删除其中一份后剩 1 条，误删返回 False；
3. 删除整个案件级联清空其下 docs；
4. 旧模型（cases.source_doc 单字段）数据可迁移进 case_docs，不丢历史。

直接落库到 data/runtime/cases.sqlite，结束后清理本脚本创建的测试数据（不污染真实数据）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api import case_store  # noqa: E402

TENANT = "verify_tenant_docs"
_FAILS = 0


def check(name, cond):
    global _FAILS
    print(("  [PASS] " if cond else "  [FAIL] ") + name)
    if not cond:
        _FAILS += 1
    return cond


def main():
    case_store.init()
    # 清理可能残留的测试数据
    for c in case_store.list_cases(TENANT):
        case_store.delete(TENANT, c["id"])

    print("=== 创建案件 ===")
    case = case_store.create(TENANT, "测试案件A", "这是原始描述，导入文书不应覆盖它")
    cid = case["id"]
    check("创建成功", bool(cid))
    check("初始 description 保留", case["description"] == "这是原始描述，导入文书不应覆盖它")
    check("初始无 docs", (case.get("docs") or []) == [])

    print("\n=== 追加两份导入文书 ===")
    c1 = case_store.add_doc(TENANT, cid, "合同1.txt", "合同一正文内容……")
    c2 = case_store.add_doc(TENANT, cid, "判决书2.docx", "判决书二正文内容……")
    check("docs 数量 = 2", len(c2["docs"]) == 2)
    check("description 未被覆盖", c2["description"] == "这是原始描述，导入文书不应覆盖它")
    check("source_doc 为最新文件名", c2["source_doc"] == "判决书2.docx")
    check("docs[0] 是后导入的（最新在前）",
          c1["docs"][0]["filename"] == "合同1.txt" and c2["docs"][0]["filename"] == "判决书2.docx")

    print("\n=== 删除其中一份 ===")
    did = c2["docs"][1]["id"]  # 合同1.txt 的 id（seq 较小，排在后面）
    check("delete_doc 返回 True", case_store.delete_doc(TENANT, cid, did) is True)
    c3 = case_store.get(TENANT, cid)
    check("删除后 docs = 1", len(c3["docs"]) == 1)
    check("剩余的是判决书2.docx", c3["docs"][0]["filename"] == "判决书2.docx")
    check("误删返回 False", case_store.delete_doc(TENANT, cid, "doc_not_exist") is False)

    print("\n=== 删除整个案件（级联清 docs）===")
    check("delete 返回 True", case_store.delete(TENANT, cid) is True)
    check("案件已不存在", case_store.get(TENANT, cid) is None)

    print("\n=== 旧数据迁移（source_doc 单字段 -> case_docs）===")
    from app import storage  # noqa: E402
    conn = storage.connect(case_store._db_path())
    old_id = "case_legacy_docs"
    conn.execute(
        "INSERT INTO cases (id, tenant_id, title, description, status, source_doc, "
        "report_text, citations_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (old_id, TENANT, "遗留案件", "遗留文书正文", "active", "遗留文书.pdf",
         "", "[]", "2026-01-01 00:00:00", "2026-01-01 00:00:00"),
    )
    conn.commit()
    conn.close()
    case_store.migrate_legacy_docs()
    leg = case_store.get(TENANT, old_id)
    check("遗留文书迁移为 1 份 docs", len(leg["docs"]) == 1)
    check("迁移文件名正确", leg["docs"][0]["filename"] == "遗留文书.pdf")
    case_store.delete(TENANT, old_id)

    print("\n结果：", "全部通过 ✓" if _FAILS == 0 else f"{_FAILS} 项失败")


if __name__ == "__main__":
    main()
    sys.exit(1 if _FAILS else 0)
