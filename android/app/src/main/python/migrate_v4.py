#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""迁移 v4：本地题目管理 + 解析多版本（幂等，可重复执行）。

- qdb.questions 增加 origin('bank'|'mine') / created_at / updated_at
  自建题与题库题共表 ⇒ 浏览 / 练习 / 模考 / 统计 / 搜索自动全部生效，零查询改动。
- 主库（users.db）增加 analysis_versions：一题可挂多份解析。
  kind: official | ai | manual；is_primary=1 的那份可带 answer 覆盖判分答案。
  放主库而不是 qdb，因为 qdb 会被 parse.py --fresh 整体重导入。

独立运行: python3 migrate_v4.py [users.db] [kaogong.db]
"""
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEF_USERS = os.path.join(HERE, "users.db")
DEF_QDB = os.path.join(HERE, "kaogong.db")

AV_DDL = """
CREATE TABLE IF NOT EXISTS analysis_versions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    qid TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'manual',
    title TEXT NOT NULL DEFAULT '',
    content TEXT DEFAULT '',
    imgs TEXT DEFAULT '',
    answer TEXT DEFAULT '',
    source TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT,
    is_primary INTEGER DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_av ON analysis_versions(qid, kind, title);
CREATE INDEX IF NOT EXISTS ix_av_qid ON analysis_versions(qid);
"""


def _cols(c, table):
    """PRAGMA 不吃 'qdb.questions' 这种带库名写法，需拆开。"""
    if "." in table:
        sch, tbl = table.split(".", 1)
        sql = "PRAGMA %s.table_info(%s)" % (sch, tbl)
    else:
        sql = "PRAGMA table_info(%s)" % table
    return [r[1] for r in c.execute(sql)]


def ensure(c):
    """c 需已把题库库 ATTACH 成 qdb（server.py 的连接天然满足）。"""
    for col, ddl in (("origin", "TEXT DEFAULT 'bank'"),
                     ("created_at", "TEXT"),
                     ("updated_at", "TEXT")):
        if col not in _cols(c, "qdb.questions"):
            c.execute("ALTER TABLE qdb.questions ADD COLUMN %s %s" % (col, ddl))
    c.execute("UPDATE qdb.questions SET origin='bank' WHERE origin IS NULL OR origin=''")
    c.executescript(AV_DDL)
    c.commit()


def main():
    users = sys.argv[1] if len(sys.argv) > 1 else DEF_USERS
    qdb = sys.argv[2] if len(sys.argv) > 2 else DEF_QDB
    if not os.path.exists(users):
        sys.exit("找不到用户库: " + users)
    if not os.path.exists(qdb):
        sys.exit("找不到题库: " + qdb)
    c = sqlite3.connect(users)
    c.execute("ATTACH DATABASE ? AS qdb", (qdb,))
    before = _cols(c, "qdb.questions")
    ensure(c)
    after = _cols(c, "qdb.questions")
    added = [x for x in after if x not in before]
    n_av = c.execute("SELECT COUNT(*) FROM analysis_versions").fetchone()[0]
    print("[OK] 新增列: %s" % (", ".join(added) if added else "无（已是最新）"))
    print("[OK] analysis_versions 现有 %d 条" % n_av)
    c.close()


if __name__ == "__main__":
    main()
