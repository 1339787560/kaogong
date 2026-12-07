#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v4 自检（不引测试框架，直跑）:

    python3 test_manage.py

覆盖：OCR 草稿拆分 / 迁移幂等 / AI 解析导入幂等。
UI 与 HTTP 面用运行时冒烟（见 LOCAL-CHANGES.md 的验收命令）。
"""
import json
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def test_draft_from_ocr():
    import server
    text = """1．下列哪项最能削弱上述论证？
A．意大利撒丁岛等地区长寿老人以植物或鱼肉为主
B．古代人主要以植物为基础饮食
C．研究表明 65 岁以上需大量摄入蛋白质
D．每隔 3 到 4 个月禁食可降低疾病风险
答案：C"""
    d = server.draft_from_ocr(text)
    keys = [o["key"] for o in d["options"]]
    assert keys == ["A", "B", "C", "D"], keys
    assert d["answer"] == "C", d["answer"]
    assert "削弱" in d["stem"], d["stem"]
    assert "答案" not in d["stem"]

    # 没有选项的场景：整段归题干，不崩
    d2 = server.draft_from_ocr("只有一句话的题干\n第二行")
    assert d2["options"] == [] and "只有一句话" in d2["stem"], d2
    # 空输入
    assert server.draft_from_ocr("")["stem"] == ""
    print("[OK] draft_from_ocr")


def test_migrate_idempotent():
    import migrate_v4
    tmp = tempfile.mkdtemp()
    users = os.path.join(tmp, "users.db")
    qdb = os.path.join(tmp, "kaogong.db")
    c0 = sqlite3.connect(qdb)
    c0.execute("CREATE TABLE questions(id INTEGER PRIMARY KEY AUTOINCREMENT, qid TEXT UNIQUE, stem TEXT)")
    c0.execute("INSERT INTO questions(qid,stem) VALUES('1','x')")
    c0.commit()
    c0.close()

    c = sqlite3.connect(users)
    c.execute("ATTACH DATABASE ? AS qdb", (qdb,))
    migrate_v4.ensure(c)
    migrate_v4.ensure(c)          # 幂等：第二次不报错、不重复建列
    cols = [r[1] for r in c.execute("PRAGMA qdb.table_info(questions)")]
    for col in ("origin", "created_at", "updated_at"):
        assert col in cols, (col, cols)
    row = c.execute("SELECT origin FROM qdb.questions WHERE qid='1'").fetchone()
    assert row[0] == "bank", row
    assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='analysis_versions'").fetchone()[0] == 1
    c.close()
    print("[OK] migrate_v4 幂等")


def test_ai_import_idempotent():
    import import_ai
    tmp = tempfile.mkdtemp()
    users = os.path.join(tmp, "users.db")
    qdb = os.path.join(tmp, "kaogong.db")
    c = sqlite3.connect(qdb)
    c.execute("CREATE TABLE questions(id INTEGER PRIMARY KEY AUTOINCREMENT, qid TEXT UNIQUE, stem TEXT)")
    c.execute("INSERT INTO questions(qid,stem) VALUES('100','题目')")
    c.commit()
    c.close()

    import_ai.USERS_DB = users
    import_ai.QDB = qdb
    src = os.path.join(tmp, "ai.jsonl")
    with open(src, "w", encoding="utf-8") as f:
        f.write(json.dumps({"qid": "100", "content": "第一版解析", "answer": "c"}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"qid": "999", "content": "不存在的题，应被跳过"}, ensure_ascii=False) + "\n")
    assert import_ai.do_import(src, True) == 0          # dry-run 也要成功
    assert import_ai.do_import(src, False) == 0
    with open(src, "w", encoding="utf-8") as f:        # 再导一次：同 (qid,ai,title) 覆盖，不堆叠
        f.write(json.dumps({"qid": "100", "content": "第二版解析", "answer": "C"}, ensure_ascii=False) + "\n")
    import_ai.do_import(src, False)
    c = sqlite3.connect(users)
    rows = c.execute("SELECT kind,title,content,answer FROM analysis_versions WHERE qid='100'").fetchall()
    c.close()
    assert len(rows) == 1, rows
    assert rows[0][0] == "ai" and rows[0][2] == "第二版解析" and rows[0][3] == "C", rows
    print("[OK] import_ai 幂等 + 跳过不存在的题")


if __name__ == "__main__":
    test_draft_from_ocr()
    test_migrate_idempotent()
    test_ai_import_idempotent()
    print("\n全部通过 ✅")
