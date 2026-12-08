# -*- coding: utf-8 -*-
"""github_sync 自检：本地假 GitHub，验配置/探活/上传/列取/回读 + 写者隔离。

跑法：python test_github_sync.py    （零第三方依赖，退出码 0 = 全过）
"""
import base64
import json
import os
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import github_sync as gs   # noqa: E402

NOW = "2026-12-08T12:00:00"


# ---------------- 假 GitHub ----------------

class Store:
    def __init__(self):
        self.files = {}          # "progress/dev-x.json" -> bytes
        self.token_ok = {"good-token": "lizhen"}
        self.puts = 0


def make_handler(store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, code, obj):
            b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _auth(self):
            h = self.headers.get("Authorization") or ""
            tok = h.replace("token ", "").strip()
            return store.token_ok.get(tok)

        def do_GET(self):
            p = self.path.split("?")[0]
            # raw 通道（download_url）
            if p.startswith("/raw/"):
                name = p[len("/raw/"):]
                if name not in store.files:
                    return self._json(404, {"message": "Not Found"})
                b = store.files[name]
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            if p == "/user":
                who = self._auth()
                if not who:
                    return self._json(401, {"message": "Bad credentials"})
                return self._json(200, {"login": who})
            if p == "/repos/owner/kaogong-progress":
                return self._json(200, {"full_name": "owner/kaogong-progress",
                                        "permissions": {"push": bool(self._auth()), "pull": True}})
            if p.startswith("/repos/owner/kaogong-progress/contents/"):
                path = p[len("/repos/owner/kaogong-progress/contents/"):]
                if path.endswith("/") or path == "progress":
                    # 目录列举
                    items = []
                    for name, b in sorted(store.files.items()):
                        if not name.startswith(path + "/"):
                            continue
                        items.append({"name": name.split("/")[-1], "path": name, "type": "file",
                                      "size": len(b), "sha": "sha-" + name,
                                      "download_url": self.server.base + "/raw/" + name})
                    if not items:
                        return self._json(404, {"message": "Not Found"})
                    return self._json(200, items)
                if path not in store.files:
                    return self._json(404, {"message": "Not Found"})
                b = store.files[path]
                return self._json(200, {"name": path.split("/")[-1], "path": path, "sha": "sha-" + path,
                                        "size": len(b),
                                        "content": base64.b64encode(b).decode()})
            return self._json(404, {"message": "no route " + p})

        def do_PUT(self):
            p = self.path.split("?")[0]
            if not self._auth():
                return self._json(401, {"message": "Bad credentials"})
            if not p.startswith("/repos/owner/kaogong-progress/contents/"):
                return self._json(404, {"message": "no route"})
            path = p[len("/repos/owner/kaogong-progress/contents/"):]
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            store.files[path] = base64.b64decode(body.get("content") or "")
            store.puts += 1
            self._json(200, {"content": {"sha": "sha-" + path}, "commit": {"sha": "c%d" % store.puts}})

    return H


def start_mock():
    store = Store()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store))
    srv.base = "http://127.0.0.1:%d" % srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return store, srv


def fresh_conn():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    c.commit()
    return c


def snap(dev_id, rows=1, name="PC"):
    return {"schema": 1, "device": {"id": dev_id, "name": name, "platform": "win"},
            "exported_at": NOW,
            "srs": {str(1000 + i): {"status": "learning", "ease": 2.5, "interval": 1,
                                    "repetitions": 1, "lapses": 0, "due": "2026-12-09",
                                    "last_review": NOW, "correct": 1, "wrong": 0,
                                    "wb_status": "active", "wb_streak": 0, "last_choice": "A"}
                    for i in range(rows)},
            "favorites": [], "notes": {}, "doubts": {}, "modes": []}


def cfg_for(base, token="good-token"):
    return {"repo": "owner/kaogong-progress", "token": token, "branch": "main",
            "dir": "progress", "api_base": base}


# ---------------- 用例 ----------------

def t_config_roundtrip():
    c = fresh_conn()
    assert gs.get_config(c)["repo"] == ""
    cfg = gs.save_config(c, {"repo": "owner/kaogong-progress", "token": "good-token"})
    assert cfg["branch"] == "main" and cfg["dir"] == "progress"
    pub = gs.public_config(c)
    assert pub["token"] == "***" and pub["token_set"] is True, "token 不能回明文"
    gs.save_config(c, {"token": ""})
    assert gs.public_config(c)["token_set"] is False


def t_whoami():
    store, srv = start_mock()
    try:
        ok = gs.whoami(cfg_for(srv.base))
        assert ok["ok"] and ok["login"] == "lizhen" and ok["repo_ok"] and ok["can_write"], ok
        bad = gs.whoami(cfg_for(srv.base, token="wrong"))
        assert bad["ok"] is False and "token" in bad["error"], bad
    finally:
        srv.shutdown()


def t_push_create_then_update():
    store, srv = start_mock()
    try:
        cfg = cfg_for(srv.base)
        dev = {"id": "devA", "name": "PC-A"}
        r1 = gs.put_snapshot(cfg, dev, snap("devA", rows=2))
        assert r1["ok"] and r1["created"] is True and r1["rows"] == 2, r1
        first = store.files["progress/dev-devA.json"]
        r2 = gs.put_snapshot(cfg, dev, snap("devA", rows=5))
        assert r2["ok"] and r2["created"] is False, r2
        assert store.files["progress/dev-devA.json"] != first, "第二次应覆盖自己的文件"
        assert len(json.loads(store.files["progress/dev-devA.json"].decode())["srs"]) == 5
        assert store.puts == 2
    finally:
        srv.shutdown()


def t_write_isolation():
    """核心保证：两台设备只写自己那份，互不覆盖。"""
    store, srv = start_mock()
    try:
        cfg = cfg_for(srv.base)
        gs.put_snapshot(cfg, {"id": "devA", "name": "PC-A"}, snap("devA", rows=3, name="PC-A"))
        gs.put_snapshot(cfg, {"id": "devB", "name": "PC-B"}, snap("devB", rows=7, name="PC-B"))
        gs.put_snapshot(cfg, {"id": "devA", "name": "PC-A"}, snap("devA", rows=4, name="PC-A"))
        a = json.loads(store.files["progress/dev-devA.json"].decode())
        b = json.loads(store.files["progress/dev-devB.json"].decode())
        assert len(a["srs"]) == 4 and a["device"]["id"] == "devA"
        assert len(b["srs"]) == 7 and b["device"]["id"] == "devB", "B 的文件被 A 覆盖了"
        assert len(store.files) == 2
    finally:
        srv.shutdown()


def t_list_and_fetch():
    store, srv = start_mock()
    try:
        cfg = cfg_for(srv.base)
        gs.put_snapshot(cfg, {"id": "devA", "name": "PC-A"}, snap("devA", rows=2))
        gs.put_snapshot(cfg, {"id": "devB", "name": "PC-B"}, snap("devB", rows=3))
        lst = gs.list_remote(cfg, exclude_device_id="devA")
        assert lst["ok"] and [f["device_id"] for f in lst["files"]] == ["devB"], lst
        got = gs.fetch_snapshot(cfg, lst["files"][0])
        assert got["device"]["id"] == "devB" and len(got["srs"]) == 3
    finally:
        srv.shutdown()


def t_list_empty_dir():
    store, srv = start_mock()
    try:
        lst = gs.list_remote(cfg_for(srv.base))
        assert lst["ok"] and lst["files"] == [], lst
    finally:
        srv.shutdown()


def t_push_requires_token():
    store, srv = start_mock()
    try:
        r = gs.put_snapshot(cfg_for(srv.base, token=""), {"id": "devA"}, snap("devA"))
        assert r["ok"] is False and "token" in r["error"], r
        r2 = gs.put_snapshot(dict(cfg_for(srv.base), repo=""), {"id": "devA"}, snap("devA"))
        assert r2["ok"] is False and "repo" in r2["error"], r2
        assert store.puts == 0
    finally:
        srv.shutdown()


def t_fetch_falls_back_to_contents():
    """没有 download_url 时退回 contents API 的 base64 正文。"""
    store, srv = start_mock()
    try:
        cfg = cfg_for(srv.base)
        gs.put_snapshot(cfg, {"id": "devB", "name": "PC-B"}, snap("devB", rows=1))
        item = {"device_id": "devB", "path": "progress/dev-devB.json", "download_url": None}
        got = gs.fetch_snapshot(cfg, item)
        assert got["device"]["id"] == "devB"
    finally:
        srv.shutdown()


def t_py38_syntax():
    import ast
    for fn in ("github_sync.py",):
        ast.parse(open(os.path.join(HERE, fn), encoding="utf-8").read(), filename=fn,
                  feature_version=(3, 8))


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
