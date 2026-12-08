# -*- coding: utf-8 -*-
"""progress_sync 自检：内存库跑通快照/差异/合并/垃圾箱/模式。

跑法：python test_progress_sync.py      （无第三方依赖，退出码 0 = 全过）
"""
import ast
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import progress_sync as ps   # noqa: E402

NOW = "2026-12-08T11:00:00"
UID = "u1"

SRS_DDL = """
CREATE TABLE srs(
    qid TEXT NOT NULL, user_id TEXT NOT NULL, status TEXT DEFAULT 'new',
    ease REAL DEFAULT 2.5, interval INTEGER DEFAULT 0, repetitions INTEGER DEFAULT 0,
    lapses INTEGER DEFAULT 0, due TEXT, last_review TEXT,
    correct INTEGER DEFAULT 0, wrong INTEGER DEFAULT 0,
    wb_status TEXT DEFAULT 'active', wb_streak INTEGER DEFAULT 0, last_choice TEXT,
    PRIMARY KEY(qid, user_id));
CREATE TABLE notes(qid TEXT, user_id TEXT, text TEXT, updated TEXT, PRIMARY KEY(qid,user_id));
CREATE TABLE favorites(qid TEXT, user_id TEXT, added TEXT, PRIMARY KEY(qid,user_id));
CREATE TABLE doubt_status(qid TEXT, user_id TEXT, status TEXT, note TEXT, updated TEXT,
                          PRIMARY KEY(qid,user_id));
"""


def fresh():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(SRS_DDL)
    ps.ensure_schema(c)
    return c


def put_srs(c, qid, **kw):
    row = {"status": "learning", "ease": 2.5, "interval": 1, "repetitions": 1,
           "lapses": 0, "due": "2026-12-09", "last_review": NOW, "correct": 1,
           "wrong": 0, "wb_status": "active", "wb_streak": 0, "last_choice": "A"}
    row.update(kw)
    c.execute("INSERT INTO srs(qid,user_id,status,ease,interval,repetitions,lapses,due,"
              "last_review,correct,wrong,wb_status,wb_streak,last_choice) "
              "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (qid, UID, row["status"], row["ease"], row["interval"], row["repetitions"],
               row["lapses"], row["due"], row["last_review"], row["correct"],
               row["wrong"], row["wb_status"], row["wb_streak"], row["last_choice"]))
    c.commit()


def snap_for(dev_id, srs, favs=(), exported="2026-12-08T10:00:00", name="PC-B"):
    return {"schema": 1,
            "device": {"id": dev_id, "name": name, "platform": "win"},
            "exported_at": exported, "srs": srs, "favorites": list(favs),
            "notes": {}, "doubts": {}, "modes": []}


def t_schema_idempotent():
    c = fresh()
    ps.ensure_schema(c)          # 第二次不报错
    ps.ensure_schema(c)
    n = c.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    assert n >= 8, "expect >= 8 tables, got %d" % n


def t_device_identity():
    c = fresh()
    a = ps.get_device(c, NOW, name="PC-A", platform="win")
    b = ps.get_device(c, NOW)
    assert a["id"] == b["id"], "device id must be stable"
    assert b["name"] == "PC-A"
    r = ps.get_device(c, NOW, name="台式机")
    assert r["name"] == "台式机" and r["id"] == a["id"]
    assert len(a["id"]) == 12


def t_export_only_active():
    c = fresh()
    dev = ps.get_device(c, NOW, "PC-A", "win")
    put_srs(c, "101")
    c.execute("INSERT INTO srs(qid,user_id,status) VALUES('102',?,'new')", (UID,))  # 空进度行
    c.commit()
    c.execute("INSERT INTO favorites(qid,user_id,added) VALUES('101',?,?)", (UID, NOW))
    c.commit()
    snap = ps.export_snapshot(c, UID, dev, now=NOW)
    assert list(snap["srs"]) == ["101"], snap["srs"].keys()
    assert snap["favorites"] == ["101"]
    assert snap["device"]["id"] == dev["id"] and snap["schema"] == 1


def t_import_and_list():
    c = fresh()
    r = ps.import_peer(c, snap_for("devB", {"101": {"status": "learning", "last_review": NOW,
                                                   "ease": 2.5, "interval": 1,
                                                   "repetitions": 1, "lapses": 0,
                                                   "due": "2026-12-09", "correct": 1,
                                                   "wrong": 0, "wb_status": "active",
                                                   "wb_streak": 0, "last_choice": "B"}},
                                   favs=["101", "102"]), NOW)
    assert r["device_id"] == "devB" and r["rows"] == 1
    peers = ps.list_peers(c)
    assert len(peers) == 1 and peers[0]["device_id"] == "devB" and peers[0]["row_count"] == 1
    # 重复导入 = 覆盖该设备旧快照，不产生第二行
    ps.import_peer(c, snap_for("devB", {}), NOW)
    assert len(ps.list_peers(c)) == 1
    assert ps.list_peers(c)[0]["row_count"] == 0


def t_import_rejects_bad():
    c = fresh()
    for bad in ({"schema": 2}, {"schema": 1}, {"schema": 1, "device": {}},
                {"schema": 1, "device": {"id": "x"}, "srs": []}):
        try:
            ps.import_peer(c, bad, NOW)
        except ValueError:
            continue
        raise AssertionError("should reject: %r" % (bad,))


def t_diff_four_cases():
    """本地独有 / 对端独有 / 完全一致 / 两边都改（冲突）。"""
    c = fresh()
    put_srs(c, "101")                                   # 本地独有
    put_srs(c, "103")                                   # 两边一致
    put_srs(c, "104", last_choice="A", last_review=NOW)  # 冲突（本地较旧）
    same = {"status": "learning", "ease": 2.5, "interval": 1, "repetitions": 1,
            "lapses": 0, "due": "2026-12-09", "last_review": NOW, "correct": 1,
            "wrong": 0, "wb_status": "active", "wb_streak": 0, "last_choice": "A"}
    peer = {
        "102": dict(same),                              # 对端独有
        "103": dict(same, last_review="2026-12-07T09:00:00"),  # 值一致，仅时间不同
        "104": dict(same, last_choice="B", last_review="2026-12-08T12:00:00"),  # 更新
    }
    ps.import_peer(c, snap_for("devB", peer, favs=["102"]), NOW)

    d = ps.diff(c, UID, "devB")
    by = {i["qid"]: i for i in d["items"]}
    assert set(by) == {"101", "102", "104"}, by.keys()
    assert by["102"]["suggest"] == "peer" and by["102"]["conflict"] is False
    assert by["101"]["suggest"] == "local" and by["101"]["conflict"] is False
    assert by["104"]["conflict"] is True and by["104"]["suggest"] == "peer"
    assert d["counts"]["conflict"] == 1 and d["counts"]["total"] == 3


def t_diff_identical_is_empty():
    c = fresh()
    put_srs(c, "101")
    row = {"status": "learning", "ease": 2.5, "interval": 1, "repetitions": 1, "lapses": 0,
           "due": "2026-12-09", "last_review": "2026-12-01T00:00:00", "correct": 1,
           "wrong": 0, "wb_status": "active", "wb_streak": 0, "last_choice": "A"}
    ps.import_peer(c, snap_for("devB", {"101": row}), NOW)
    d = ps.diff(c, UID, "devB")
    assert d["items"] == [], d["items"]


def t_merge_apply_and_trash():
    c = fresh()
    put_srs(c, "104", last_choice="A", last_review="2026-12-08T01:00:00")
    peer_row = {"status": "review", "ease": 2.6, "interval": 3, "repetitions": 2, "lapses": 1,
                "due": "2026-12-11", "last_review": "2026-12-08T12:00:00", "correct": 2,
                "wrong": 1, "wb_status": "active", "wb_streak": 0, "last_choice": "B"}
    ps.import_peer(c, snap_for("devB", {"104": peer_row, "105": peer_row}), NOW)

    r = ps.merge_apply(c, UID, "devB", [
        {"qid": "104", "action": "peer"},
        {"qid": "105", "action": "local"},     # 用户选了保留本机（本机没有 → 跳过）
        {"qid": "999", "action": "peer"},      # 对端没有 → 跳过
        {"qid": "104", "action": "bogus"},     # 非法动作 → 跳过
    ], NOW)
    assert r["applied"] == 1 and r["trashed"] == 1 and r["skipped"] == 3, r

    got = dict(c.execute("SELECT * FROM srs WHERE qid='104' AND user_id=?", (UID,)).fetchone())
    assert got["last_choice"] == "B" and got["ease"] == 2.6 and got["wrong"] == 1

    assert ps.trash_count(c) == 1
    t = ps.trash_list(c)[0]
    assert t["kind"] == "srs" and t["qid"] == "104" and t["replaced_by"] == "peer:devB"
    assert json.loads(t["payload"])["last_choice"] == "A", "旧值必须留档"


def t_merge_union_side_tables():
    c = fresh()
    snap = snap_for("devB", {})
    snap["favorites"] = ["201"]
    snap["notes"] = {"201": {"text": "考点写错在第二步", "updated": NOW}}
    snap["doubts"] = {"201": {"status": "doubt", "note": "答案存疑", "updated": NOW}}
    ps.import_peer(c, snap, NOW)
    ps.merge_apply(c, UID, "devB", [], NOW)
    assert dict(c.execute("SELECT * FROM favorites WHERE qid='201'").fetchone())["qid"] == "201"
    assert dict(c.execute("SELECT * FROM notes WHERE qid='201'").fetchone())["text"].startswith("考点")
    assert dict(c.execute("SELECT * FROM doubt_status WHERE qid='201'").fetchone())["note"] == "答案存疑"


def t_trash_purge():
    c = fresh()
    put_srs(c, "104")
    peer_row = {"status": "review", "ease": 2.0, "interval": 2, "repetitions": 1, "lapses": 0,
                "due": "2026-12-10", "last_review": "2026-12-08T12:00:00", "correct": 1,
                "wrong": 0, "wb_status": "active", "wb_streak": 0, "last_choice": "C"}
    ps.import_peer(c, snap_for("devB", {"104": peer_row}), NOW)
    ps.merge_apply(c, UID, "devB", [{"qid": "104", "action": "peer"}], NOW)
    assert ps.trash_count(c) == 1
    ids = [ps.trash_list(c)[0]["id"]]
    assert ps.trash_purge(c, ids) == 1 and ps.trash_count(c) == 0
    ps.merge_apply(c, UID, "devB", [{"qid": "104", "action": "peer"}], NOW)
    assert ps.trash_purge(c) == 1 and ps.trash_count(c) == 0     # 不带 id = 全清


def t_modes_crud():
    c = fresh()
    assert ps.modes_list(c) == []
    m = ps.modes_save(c, "江苏近三年判断", {"module": "判断推理", "region": "江苏",
                                            "year_from": "2023", "year_to": "2026"}, NOW)
    assert m["name"] == "江苏近三年判断" and m["builtin"] == 0
    ps.modes_save(c, "江苏近三年判断", {"module": "判断推理"}, NOW)     # 同名覆盖
    rows = ps.modes_list(c)
    assert len(rows) == 1 and json.loads(rows[0]["filters"])["module"] == "判断推理"
    try:
        ps.modes_save(c, "坏模式", "{not json", NOW)
    except ValueError:
        pass
    else:
        raise AssertionError("bad JSON must raise")
    assert ps.modes_delete(c, m["id"]) == 1 and ps.modes_list(c) == []


def t_py38_syntax():
    """平板 Chaquopy 钉 Python 3.8 —— 语法必须 3.8 可解析。"""
    for fn in ("progress_sync.py",):
        src = open(os.path.join(HERE, fn), encoding="utf-8").read()
        ast.parse(src, filename=fn, feature_version=(3, 8))


def main():
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("t_") and callable(v)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("  PASS  %s" % name)
        except Exception as e:
            failed += 1
            print("  FAIL  %s -> %s: %s" % (name, type(e).__name__, e))
    print("\n%d/%d passed" % (len(tests) - failed, len(tests)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
