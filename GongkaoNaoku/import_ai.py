#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 解析批量导入 / 导出（给本机跑批的 agent 用）。

导入: 把 agent 产出的解析写进 analysis_versions（kind='ai'）
    python3 import_ai.py ai.jsonl
    python3 import_ai.py ai.json --dry-run

导出: 打印「还没有 AI 解析」的题目，喂给 agent
    python3 import_ai.py --export 50 > pending.jsonl
    python3 import_ai.py --export 50 --module 判断推理 > pending.jsonl

输入格式（JSONL，每行一个对象；也接受 JSON 数组）:
    {"qid": "10204454", "content": "解析正文…", "title": "AI 解析",
     "answer": "C", "imgs": "/90-图片/上传/202612/x.webp", "source": "deepseek"}

约束:
- qid 必须在题库里存在，否则跳过（计入 skipped）
- 同 (qid, kind='ai', title) 视为同一份 → 覆盖，不堆叠
- 只写 users.db 的 analysis_versions；qdb 只读，不动题库原字段
"""
import argparse
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
USERS_DB = os.path.join(HERE, "users.db")
QDB = os.path.join(HERE, "kaogong.db")


def _connect():
    c = sqlite3.connect(USERS_DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("ATTACH DATABASE ? AS qdb", (QDB,))
    c.execute("""CREATE TABLE IF NOT EXISTS analysis_versions(
        id INTEGER PRIMARY KEY AUTOINCREMENT, qid TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'manual', title TEXT NOT NULL DEFAULT '',
        content TEXT DEFAULT '', imgs TEXT DEFAULT '', answer TEXT DEFAULT '',
        source TEXT DEFAULT '', created_at TEXT, updated_at TEXT,
        is_primary INTEGER DEFAULT 0)""")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_av ON analysis_versions(qid, kind, title)")
    return c


def _now():
    return __import__("datetime").datetime.now().isoformat(timespec="seconds")


def load_rows(path):
    with open(path, encoding="utf-8") as f:
        txt = f.read().strip()
    if not txt:
        return []
    if txt.startswith("["):
        return json.loads(txt)
    out = []
    for ln in txt.splitlines():
        ln = ln.strip()
        if ln:
            out.append(json.loads(ln))
    return out


def do_import(path, dry):
    rows = load_rows(path)
    conn = _connect()
    cur = conn.cursor()
    ok = skip = 0
    for r in rows:
        qid = str(r.get("qid") or "").strip()
        content = r.get("content") or r.get("analysis") or ""
        if not qid or not content.strip():
            skip += 1
            continue
        if not cur.execute("SELECT 1 FROM qdb.questions WHERE qid=?", (qid,)).fetchone():
            skip += 1
            continue
        title = (r.get("title") or r.get("source") or "AI 解析").strip()[:60] or "AI 解析"
        ans = "".join(ch for ch in (r.get("answer") or "").upper() if ch in "ABCDEF,")
        if not dry:
            cur.execute("""INSERT INTO analysis_versions
                (qid,kind,title,content,imgs,answer,source,created_at,updated_at,is_primary)
                VALUES(?,?,?,?,?,?,?,?,?,0)
                ON CONFLICT(qid,kind,title) DO UPDATE SET
                  content=excluded.content, imgs=excluded.imgs, answer=excluded.answer,
                  source=excluded.source, updated_at=excluded.updated_at""",
                        (qid, "ai", title, content, r.get("imgs") or "", ans,
                         (r.get("source") or "agent")[:80], _now(), _now()))
        ok += 1
    if dry:
        conn.rollback()
        print("[DRY] 可导入 %d 条，跳过 %d 条" % (ok, skip))
    else:
        conn.commit()
        print("[OK] 导入 %d 条，跳过 %d 条" % (ok, skip))
    conn.close()
    return 0 if ok or not rows else 1


def do_export(limit, module):
    conn = _connect()
    cond = "NOT EXISTS (SELECT 1 FROM analysis_versions a WHERE a.qid=q.qid AND a.kind='ai')"
    args = []
    if module:
        cond += " AND q.module=?"
        args.append(module)
    rows = conn.execute("""SELECT q.qid,q.module,q.category,q.kadian,q.region,q.year,
                                  q.stem,q.options,q.answer,q.analysis,q.qtype
                           FROM qdb.questions q WHERE %s ORDER BY q.id LIMIT ?""" % cond,
                        tuple(args) + (limit,)).fetchall()
    import re

    def plain(h, n=None):
        s = re.sub(r"<[^>]+>", " ", h or "")
        s = re.sub(r"\s+", " ", s).strip()
        return s[:n] if n else s

    for r in rows:
        try:
            opts = json.loads(r["options"] or "[]")
        except Exception:
            opts = []
        print(json.dumps({
            "qid": r["qid"], "module": r["module"], "category": r["category"],
            "kadian": r["kadian"], "region": r["region"], "year": r["year"],
            "qtype": r["qtype"] or "single", "stem": plain(r["stem"], 4000),
            "options": [{"key": o.get("key"), "text": plain(o.get("html") or o.get("label"))} for o in opts],
            "answer": r["answer"], "official_analysis": plain(r["analysis"], 4000),
        }, ensure_ascii=False))
    conn.close()
    return 0


def main():
    ap = argparse.ArgumentParser(description="AI 解析批量导入 / 导出")
    ap.add_argument("file", nargs="?", help="要导入的 JSONL / JSON 文件")
    ap.add_argument("--export", type=int, metavar="N", help="导出 N 道还没有 AI 解析的题")
    ap.add_argument("--module", default="", help="导出时按模块过滤")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.export:
        return do_export(a.export, a.module)
    if not a.file:
        ap.error("需要导入文件，或用 --export N")
    if not os.path.exists(a.file):
        sys.exit("找不到文件: " + a.file)
    return do_import(a.file, a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
