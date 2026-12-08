# -*- coding: utf-8 -*-
"""多设备进度：快照导出 / 对端导入 / 差异计算 / 手动合并 / 进度垃圾箱。

设计前提（2026-12-08 与需求方确定）：
  · 每台设备各自持有一份 users.db（本机 = 唯一真相源），不存在中心合并服务。
  · GitHub 只承载「每台设备自己那一份」进度文件（progress/dev-<id>.json），
    因此 git 层永不冲突；两台机器改了同一道题，冲突只存在于本模块的字段比较里。
  · 合并由用户在设置页手动触发，绝不自动覆盖：「本地没有」的项才自动导入，
    其余差异一律列出来让人选。

所有函数都收 conn 参数（不依赖 server.py 的 db()），便于内存库单测。
时间戳复用既有列：srs.last_review / notes.updated / favorites.added / doubt_status.updated。
"""
import json

SRS_FIELDS = ("status", "ease", "interval", "repetitions", "lapses", "due",
              "last_review", "correct", "wrong", "wb_status", "wb_streak", "last_choice")

SCHEMA = """
CREATE TABLE IF NOT EXISTS device(
    id TEXT PRIMARY KEY, name TEXT, platform TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS peer_meta(
    device_id TEXT PRIMARY KEY, name TEXT, platform TEXT,
    last_sync TEXT, exported_at TEXT, row_count INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS peer_progress(
    device_id TEXT NOT NULL, qid TEXT NOT NULL, payload TEXT,
    PRIMARY KEY(device_id, qid));
CREATE TABLE IF NOT EXISTS peer_favorite(
    device_id TEXT NOT NULL, qid TEXT NOT NULL, added TEXT,
    PRIMARY KEY(device_id, qid));
CREATE TABLE IF NOT EXISTS peer_note(
    device_id TEXT NOT NULL, qid TEXT NOT NULL, text TEXT, updated TEXT,
    PRIMARY KEY(device_id, qid));
CREATE TABLE IF NOT EXISTS peer_doubt(
    device_id TEXT NOT NULL, qid TEXT NOT NULL, status TEXT, note TEXT, updated TEXT,
    PRIMARY KEY(device_id, qid));
CREATE TABLE IF NOT EXISTS progress_trash(
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, qid TEXT,
    payload TEXT, replaced_by TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS modes(
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, filters TEXT,
    builtin INTEGER DEFAULT 0, created TEXT);
"""


def ensure_schema(conn):
    """建表（幂等）。不 ALTER 既有表 —— 时间戳列都是现成的。"""
    conn.executescript(SCHEMA)
    conn.commit()


# ---------------- 本机设备身份 ----------------

def get_device(conn, now, name=None, platform=None):
    """取（或首次生成）本机设备标识。device_id 随 users.db 走，不随机器走。"""
    row = conn.execute("SELECT * FROM device LIMIT 1").fetchone()
    if row:
        d = dict(row)
        if name or platform:            # 允许改名/改平台
            conn.execute("UPDATE device SET name=?, platform=? WHERE id=?",
                         (name or d["name"], platform or d["platform"], d["id"]))
            conn.commit()
            d.update(name=name or d["name"], platform=platform or d["platform"])
        return d
    import uuid
    did = uuid.uuid4().hex[:12]
    d = {"id": did, "name": name or "本机", "platform": platform or "unknown", "created": now}
    conn.execute("INSERT INTO device(id,name,platform,created) VALUES(?,?,?,?)",
                 (d["id"], d["name"], d["platform"], d["created"]))
    conn.commit()
    return d


# ---------------- 快照导出 / 对端导入 ----------------

def export_snapshot(conn, uid, device, modes=None, now=""):
    """本机进度 → 可落盘/上传的 JSON（dict）。只含「有实际行为」的题，避免 27k 空行。"""
    srs = {}
    for r in conn.execute(
            "SELECT qid,status,ease,interval,repetitions,lapses,due,last_review,"
            "correct,wrong,wb_status,wb_streak,last_choice FROM srs "
            "WHERE user_id=? AND (status!='new' OR IFNULL(last_review,'')!='')", (uid,)):
        r = dict(r)
        srs[r.pop("qid")] = r
    favs = [dict(r)["qid"] for r in conn.execute(
        "SELECT qid FROM favorites WHERE user_id=? ORDER BY qid", (uid,))]
    notes = {dict(r)["qid"]: {"text": r["text"], "updated": r["updated"]}
             for r in conn.execute("SELECT qid,text,updated FROM notes WHERE user_id=?", (uid,))}
    doubts = {dict(r)["qid"]: {"status": r["status"], "note": r["note"], "updated": r["updated"]}
              for r in conn.execute(
                  "SELECT qid,status,note,updated FROM doubt_status WHERE user_id=?", (uid,))}
    return {
        "schema": 1,
        "device": {"id": device["id"], "name": device["name"], "platform": device["platform"]},
        "exported_at": now,
        "srs": srs, "favorites": favs, "notes": notes, "doubts": doubts,
        "modes": modes or [],
    }


def import_peer(conn, snap, now):
    """把别台设备的快照存入对端缓存（覆盖该设备旧快照）。数据不合规直接抛 ValueError。"""
    if not isinstance(snap, dict) or snap.get("schema") != 1:
        raise ValueError("unsupported snapshot")
    dev = snap.get("device") or {}
    did = str(dev.get("id") or "").strip()
    if not did:
        raise ValueError("snapshot.device.id required")
    srs = snap.get("srs")
    if srs is None:
        srs = {}
    if not isinstance(srs, dict):      # 注意别写 `or {}`：空列表是假值，会把类型错误吞掉
        raise ValueError("snapshot.srs must be object")

    with conn:                            # 单事务：先清后写，避免半份快照
        for t in ("peer_progress", "peer_favorite", "peer_note", "peer_doubt"):
            conn.execute("DELETE FROM %s WHERE device_id=?" % t, (did,))
        conn.executemany(
            "INSERT INTO peer_progress(device_id,qid,payload) VALUES(?,?,?)",
            [(did, qid, json.dumps(val, ensure_ascii=False)) for qid, val in srs.items()])
        conn.executemany(
            "INSERT OR IGNORE INTO peer_favorite(device_id,qid,added) VALUES(?,?,?)",
            [(did, q, "") for q in (snap.get("favorites") or [])])
        conn.executemany(
            "INSERT OR IGNORE INTO peer_note(device_id,qid,text,updated) VALUES(?,?,?,?)",
            [(did, q, v.get("text", ""), v.get("updated", ""))
             for q, v in (snap.get("notes") or {}).items()])
        conn.executemany(
            "INSERT OR IGNORE INTO peer_doubt(device_id,qid,status,note,updated) VALUES(?,?,?,?,?)",
            [(did, q, v.get("status", ""), v.get("note", ""), v.get("updated", ""))
             for q, v in (snap.get("doubts") or {}).items()])
        conn.execute(
            "INSERT INTO peer_meta(device_id,name,platform,last_sync,exported_at,row_count) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET "
            "name=excluded.name, platform=excluded.platform, last_sync=excluded.last_sync, "
            "exported_at=excluded.exported_at, row_count=excluded.row_count",
            (did, dev.get("name", ""), dev.get("platform", ""), now,
             snap.get("exported_at", ""), len(srs)))
    return {"device_id": did, "rows": len(srs),
            "favorites": len(snap.get("favorites") or []),
            "notes": len(snap.get("notes") or {}), "doubts": len(snap.get("doubts") or {})}


def list_peers(conn):
    return [dict(r) for r in conn.execute(
        "SELECT device_id,name,platform,last_sync,exported_at,row_count "
        "FROM peer_meta ORDER BY last_sync DESC")]


# ---------------- 差异计算 ----------------

def _core(row):
    """用于「是否真的不同」比较的字段子集（去掉纯时间戳，避免只因时间不同就算差异）。"""
    return tuple(row.get(k) for k in SRS_FIELDS if k != "last_review")


def diff(conn, uid, device_id, limit=2000):
    """本机 vs 某台对端设备的差异清单。只回差异项，同题两边一致的不占篇幅。

    每条：
      qid, local, peer, rec_local, rec_peer, suggest, conflict
      conflict=True 表示两边都做过且值不同 → 必须由用户决定（不会自动采纳）。
    """
    local = {}
    for r in conn.execute(
            "SELECT qid,status,ease,interval,repetitions,lapses,due,last_review,"
            "correct,wrong,wb_status,wb_streak,last_choice FROM srs WHERE user_id=?", (uid,)):
        r = dict(r)
        local[r.pop("qid")] = r
    peer = {}
    for r in conn.execute("SELECT qid,payload FROM peer_progress WHERE device_id=?", (device_id,)):
        try:
            peer[r["qid"]] = json.loads(r["payload"] or "{}")
        except ValueError:
            continue

    items = []
    for qid in sorted(set(local) | set(peer)):
        L, P = local.get(qid), peer.get(qid)
        if L is None and P is None:
            continue
        if L is not None and P is not None and _core(L) == _core(P):
            continue                                   # 完全一致，跳过
        tL = (L or {}).get("last_review") or ""
        tP = (P or {}).get("last_review") or ""
        if L is None:
            suggest, conflict = "peer", False           # 本机没做过 → 自动导入
        elif P is None:
            suggest, conflict = "local", False          # 对端没做过 → 保持本机，不回删
        else:
            # 两边都做过且值不同：只有「一方明显更新、另一方其实没动过」才敢建议
            conflict = True
            suggest = "peer" if tP > tL else "local"
        items.append({
            "qid": qid, "local": L, "peer": P,
            "rec_local": tL, "rec_peer": tP,
            "suggest": suggest, "conflict": conflict,
        })
        if len(items) >= limit:
            break

    favs_local = {dict(r)["qid"] for r in conn.execute(
        "SELECT qid FROM favorites WHERE user_id=?", (uid,))}
    favs_peer = {dict(r)["qid"] for r in conn.execute(
        "SELECT qid FROM peer_favorite WHERE device_id=?", (device_id,))}
    return {
        "device_id": device_id,
        "items": items,
        "counts": {
            "total": len(items),
            "conflict": sum(1 for i in items if i["conflict"]),
            "auto_peer": sum(1 for i in items if i["suggest"] == "peer"),
            "auto_local": sum(1 for i in items if i["suggest"] == "local"),
            "fav_local_only": len(favs_local - favs_peer),
            "fav_peer_only": len(favs_peer - favs_local),
        },
    }


# ---------------- 合并落地 ----------------

def merge_apply(conn, uid, device_id, decisions, now):
    """按用户取舍写回本机。decisions = [{qid, action: 'local'|'peer'|'skip'}]。

    被对端值覆盖掉的旧本机行先进 progress_trash（用户可在设置里清），不直接丢。
    返回 {applied, skipped, trashed}。
    """
    applied = skipped = trashed = 0
    with conn:
        for d in decisions or []:
            qid = str(d.get("qid") or "").strip()
            action = (d.get("action") or "skip").lower()
            if not qid or action not in ("local", "peer"):
                skipped += 1
                continue
            if action == "local":
                skipped += 1
                continue
            prow = conn.execute(
                "SELECT payload FROM peer_progress WHERE device_id=? AND qid=?",
                (device_id, qid)).fetchone()
            if not prow:
                skipped += 1
                continue
            try:
                P = json.loads(prow["payload"] or "{}")
            except ValueError:
                skipped += 1
                continue
            old = conn.execute(
                "SELECT qid,status,ease,interval,repetitions,lapses,due,last_review,"
                "correct,wrong,wb_status,wb_streak,last_choice FROM srs "
                "WHERE qid=? AND user_id=?", (qid, uid)).fetchone()
            if old:                                    # 留档，再覆盖
                conn.execute(
                    "INSERT INTO progress_trash(kind,qid,payload,replaced_by,ts) VALUES(?,?,?,?,?)",
                    ("srs", qid, json.dumps(dict(old), ensure_ascii=False),
                     "peer:" + device_id, now))
                trashed += 1
            conn.execute(
                "INSERT INTO srs(qid,user_id,status,ease,interval,repetitions,lapses,due,"
                "last_review,correct,wrong,wb_status,wb_streak,last_choice) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(qid,user_id) DO UPDATE SET status=excluded.status, "
                "ease=excluded.ease, interval=excluded.interval, "
                "repetitions=excluded.repetitions, lapses=excluded.lapses, due=excluded.due, "
                "last_review=excluded.last_review, correct=excluded.correct, "
                "wrong=excluded.wrong, wb_status=excluded.wb_status, "
                "wb_streak=excluded.wb_streak, last_choice=excluded.last_choice",
                (qid, uid, P.get("status", "new"), P.get("ease", 2.5),
                 P.get("interval", 0), P.get("repetitions", 0), P.get("lapses", 0),
                 P.get("due"), P.get("last_review"), P.get("correct", 0),
                 P.get("wrong", 0), P.get("wb_status", "active"),
                 P.get("wb_streak", 0), P.get("last_choice")))
            applied += 1
        # 收藏/笔记/存疑：只做并集导入（不覆盖本机已有），不做逐项取舍
        conn.execute(
            "INSERT OR IGNORE INTO favorites(qid,user_id,added) "
            "SELECT qid, ?, added FROM peer_favorite WHERE device_id=?", (uid, device_id))
        conn.execute(
            "INSERT OR IGNORE INTO notes(qid,user_id,text,updated) "
            "SELECT qid, ?, text, updated FROM peer_note WHERE device_id=?", (uid, device_id))
        conn.execute(
            "INSERT OR IGNORE INTO doubt_status(qid,user_id,status,note,updated) "
            "SELECT qid, ?, status, note, updated FROM peer_doubt WHERE device_id=?",
            (uid, device_id))
    return {"applied": applied, "skipped": skipped, "trashed": trashed}


# ---------------- 进度垃圾箱 ----------------

def trash_list(conn, limit=200):
    return [dict(r) for r in conn.execute(
        "SELECT id,kind,qid,payload,replaced_by,ts FROM progress_trash "
        "ORDER BY id DESC LIMIT ?", (limit,))]


def trash_count(conn):
    return conn.execute("SELECT COUNT(*) n FROM progress_trash").fetchone()[0]


def trash_purge(conn, ids=None):
    """按 id 清；ids 为空 = 清空全部。返回清除条数。"""
    with conn:
        if ids:
            ph = ",".join("?" * len(ids))
            cur = conn.execute("DELETE FROM progress_trash WHERE id IN (%s)" % ph,
                               [int(i) for i in ids])
        else:
            cur = conn.execute("DELETE FROM progress_trash")
    return cur.rowcount


# ---------------- 自定义模式 ----------------

def modes_list(conn):
    return [dict(r) for r in conn.execute(
        "SELECT id,name,filters,builtin,created FROM modes ORDER BY id")]


def modes_save(conn, name, filters, now):
    """新增或按名覆盖自定义模式。filters 存 JSON 字符串。"""
    name = (name or "").strip()
    if not name:
        raise ValueError("name required")
    if not isinstance(filters, str):
        filters = json.dumps(filters, ensure_ascii=False)
    json.loads(filters)                            # 非法 JSON 直接抛，别写坏数据
    with conn:
        conn.execute(
            "INSERT INTO modes(name,filters,builtin,created) VALUES(?,?,0,?) "
            "ON CONFLICT(name) DO UPDATE SET filters=excluded.filters",
            (name, filters, now))
    r = conn.execute("SELECT id,name,filters,builtin,created FROM modes WHERE name=?",
                     (name,)).fetchone()
    return dict(r)


def modes_delete(conn, mode_id):
    with conn:
        cur = conn.execute("DELETE FROM modes WHERE id=?", (int(mode_id),))
    return cur.rowcount
