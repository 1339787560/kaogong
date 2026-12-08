# -*- coding: utf-8 -*-
"""GitHub 进度搬运：每台设备只写自己那一份 progress/dev-<id>.json。

为什么要这样设计（2026-12-08 定）：
  · GitHub 是免费的"共享盘"，移动端不依赖 PC 开机也能同步 —— 这是选它的唯一理由。
  · 但 git 的合并语义是文件/行，两台机器写同一个进度文件必然产生 `<<<<<<<` 冲突，
    而我们要的冲突粒度是"某道题的 ease 信谁"。所以**写者隔离**：一台设备一个文件，
    永不写别人那份 ⇒ git 层不可能冲突，领域层冲突交给 progress_sync 的差异合并。
  · 因此本模块只做搬运（读别人的、写自己的），不做任何合并裁决。

鉴权：读公开仓不需要 token；**写必须** token（PAT，contents:write 或私有仓的 repo）。
配置存在 users.db 的 settings，不进 git。api_base 可指向本地 mock 以便离线验证。
"""
import base64
import json
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_API = "https://api.github.com"
SETTINGS_KEY = "github"


def get_config(conn):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (SETTINGS_KEY,)).fetchone()
    cfg = {"repo": "", "token": "", "branch": "main", "dir": "progress", "api_base": DEFAULT_API}
    if row and row[0]:
        try:
            cfg.update(json.loads(row[0]))
        except ValueError:
            pass
    if not cfg.get("api_base"):          # 存量空串也当「用官方地址」
        cfg["api_base"] = DEFAULT_API
    return cfg


def save_config(conn, patch):
    """只覆盖传入的字段；token 传空字符串表示显式清空。"""
    cfg = get_config(conn)
    for k in ("repo", "token", "branch", "dir", "api_base"):
        if k in patch and patch[k] is not None:
            cfg[k] = str(patch[k]).strip()
    if not cfg["branch"]:
        cfg["branch"] = "main"
    if not cfg["dir"]:
        cfg["dir"] = "progress"
    # api_base 清空 = 回官方地址。留空串会让 _opener/_request 各自兜底，行为不直观，
    # 且容易把测试用的 mock 地址（如 127.0.0.1:50000）残留在配置里 → 报「连接被拒绝」。
    if not cfg.get("api_base"):
        cfg["api_base"] = DEFAULT_API
    with conn:
        conn.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (SETTINGS_KEY, json.dumps(cfg, ensure_ascii=False)))
    return cfg


def public_config(conn):
    """给前端看的配置（token 只回是否已配置，不回明文）。"""
    cfg = get_config(conn)
    out = dict(cfg)
    out["token"] = "***" if cfg["token"] else ""
    out["token_set"] = bool(cfg["token"])
    return out


def _is_local(url):
    host = urllib.parse.urlparse(url).hostname or ""
    return host in ("127.0.0.1", "localhost", "::1")


def _opener(api_base):
    """一律**直连**，不走系统代理。

    实测坑：本机 https_proxy 的出口 IP 被 GitHub 限流时，走代理拿到的是
    `403 {"message":"API rate limit exceeded ..."}`，而直连完全正常。
    这跟 token 有没有权限毫无关系，但旧日志会报成「token 无效或无权限」，误导排查。
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _request(cfg, method, path, body=None, accept="application/vnd.github+json"):
    api = (cfg.get("api_base") or DEFAULT_API).rstrip("/")
    url = api + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", accept)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    tok = cfg.get("token") or ""
    if tok:
        req.add_header("Authorization", "token " + tok)
    req.add_header("User-Agent", "kaogong-progress-sync")
    try:
        with _opener(api).open(req, timeout=30) as r:
            payload = r.read()
            try:
                return r.status, json.loads(payload.decode("utf-8"))
            except ValueError:
                return r.status, payload.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"error": raw[:300]}


def device_filename(device):
    return "dev-%s.json" % device["id"]


def _content_path(cfg, name):
    d = (cfg.get("dir") or "progress").strip("/")
    return "%s/%s" % (d, name) if d else name


def _gh_msg(body):
    """把 GitHub 的 message + documentation_url 抠出来，别再只报状态码。"""
    if isinstance(body, dict):
        m = str(body.get("message") or "").strip()
        doc = str(body.get("documentation_url") or "").strip()
        return (m + ("　" + doc if doc else "")).strip()
    return str(body or "").strip()[:300]


def _gh_hint(msg):
    low = (msg or "").lower()
    if "rate limit" in low:
        return "（GitHub 限流：通常是代理出口 IP 被限，或未带 token；稍后重试即可）"
    if "bad credentials" in low:
        return "（token 本身无效，已被 GitHub 拒绝）"
    if "resource not accessible" in low or "not accessible by personal access token" in low:
        return "（fine-grained token 缺少该权限；给它仓库的 Contents 读写即可）"
    return ""


def whoami(cfg):
    """探活 + 校验权限。返回 {ok, login, repo_ok, can_write, error}。"""
    st, body = _request(cfg, "GET", "/user")
    msg = _gh_msg(body)
    repo = (cfg.get("repo") or "").strip()
    if st != 200:
        # 只有 403 才兜底：fine-grained PAT 没有 User 权限时 /user 就是 403
        # （"Resource not accessible by personal access token"），这不代表 token 无效。
        # 401 表示凭证本身无效 —— 此时**绝不能**因为「仓库能读」就判 OK：
        # 公共仓库不带 token 也能读，仓库可读并不能证明 token 可用（上传会失败）。
        if repo and st == 403:
            st2, b2 = _request(cfg, "GET", "/repos/" + repo)
            if st2 == 200:
                return {"ok": True, "login": "", "repo": repo, "repo_ok": True,
                        "can_write": bool((b2 or {}).get("permissions", {}).get("push")),
                        "note": "已通过仓库校验（/user 不可用：%s）" % (msg or "HTTP %s" % st)}
            return {"ok": False, "status": st2, "repo": repo, "repo_ok": False,
                    "error": "仓库不可访问（HTTP %s）：%s%s"
                             % (st2, _gh_msg(b2) or repo, _gh_hint(_gh_msg(b2)))}
        return {"ok": False, "status": st,
                "error": "GitHub 拒绝（HTTP %s）：%s%s" % (st, msg or "无说明", _gh_hint(msg))}
    login = (body or {}).get("login", "")
    out = {"ok": True, "login": login, "repo": repo, "status": 200}
    if repo:
        st2, b2 = _request(cfg, "GET", "/repos/" + repo)
        out["repo_ok"] = st2 == 200
        out["can_write"] = bool((b2 or {}).get("permissions", {}).get("push"))
        if st2 != 200:
            out["ok"] = False
            out["error"] = "仓库不可访问（HTTP %s）：%s" % (st2, repo)
    return out


def list_remote(cfg, exclude_device_id=None):
    """列出远端已有的设备进度文件（只读，无需 token）。"""
    d = (cfg.get("dir") or "progress").strip("/")
    st, body = _request(cfg, "GET", "/repos/%s/contents/%s?ref=%s"
                        % (cfg["repo"], urllib.parse.quote(d), cfg.get("branch") or "main"))
    if st == 404:
        return {"ok": True, "files": []}            # 目录还没有 = 还没人上传过
    if st != 200:
        return {"ok": False, "status": st, "error": body if isinstance(body, str) else body.get("message", "")}
    files = []
    for it in body or []:
        nm = it.get("name") or ""
        if it.get("type") != "file" or not nm.startswith("dev-") or not nm.endswith(".json"):
            continue
        did = nm[len("dev-"):-len(".json")]
        if exclude_device_id and did == exclude_device_id:
            continue
        files.append({"device_id": did, "name": nm, "path": it.get("path"),
                      "sha": it.get("sha"), "size": it.get("size"),
                      "download_url": it.get("download_url")})
    return {"ok": True, "files": files}


def fetch_snapshot(cfg, item):
    """取一份设备快照正文：优先 raw（大文件也能取），退回 contents API 的 base64。"""
    if item.get("download_url"):
        req = urllib.request.Request(item["download_url"])
        tok = cfg.get("token") or ""
        if tok:
            req.add_header("Authorization", "token " + tok)   # 私有仓 raw 也要鉴权
        with _opener(cfg.get("api_base") or DEFAULT_API).open(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    st, body = _request(cfg, "GET", "/repos/%s/contents/%s?ref=%s"
                        % (cfg["repo"], urllib.parse.quote(item["path"]), cfg.get("branch") or "main"))
    if st != 200:
        raise ValueError("取 %s 失败（HTTP %s）" % (item.get("path"), st))
    raw = base64.b64decode((body or {}).get("content") or "")
    return json.loads(raw.decode("utf-8"))


def put_snapshot(cfg, device, snapshot):
    """上传（或更新）本机那一份。只 PUT 自己的文件名 —— 这是不冲突的根本。"""
    if not cfg.get("token"):
        return {"ok": False, "error": "未配置 token，无法上传（读取不需要 token，写入需要）"}
    if not cfg.get("repo"):
        return {"ok": False, "error": "未配置 repo（owner/name）"}
    path = _content_path(cfg, device_filename(device))
    api_path = "/repos/%s/contents/%s" % (cfg["repo"], urllib.parse.quote(path))
    branch = cfg.get("branch") or "main"
    st, old = _request(cfg, "GET", api_path + "?ref=" + urllib.parse.quote(branch))
    sha = (old or {}).get("sha") if st == 200 else None
    body = {
        "message": "progress: %s @ %s" % (device.get("name") or device["id"], snapshot.get("exported_at", "")),
        "content": base64.b64encode(json.dumps(snapshot, ensure_ascii=False).encode("utf-8")).decode(),
        "branch": branch,
    }
    if sha:
        body["sha"] = sha
    st2, res = _request(cfg, "PUT", api_path, body)
    if st2 in (200, 201):
        return {"ok": True, "path": path, "created": not sha,
                "sha": ((res or {}).get("content") or {}).get("sha"), "rows": len(snapshot.get("srs") or {})}
    return {"ok": False, "status": st2,
            "error": (res or {}).get("message") if isinstance(res, dict) else str(res)[:200]}
