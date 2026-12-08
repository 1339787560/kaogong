#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""考公间隔重复系统 - 零依赖后端 (Python 标准库)
启动:  python server.py    然后浏览器打开 http://127.0.0.1:8300
"""
import os, re, sys, json, gzip, shutil, sqlite3, datetime, mimetypes, urllib.parse, urllib.request, threading, email.utils, hashlib, secrets, time, subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sm2
import migrate_v2
import migrate_v4
import progress_sync
import github_sync
import import_qa

# ---------- 多用户（纯本地身份标识，最多 3 个账号） ----------
DEFAULT_UID = "u1"
MAX_USERS = 3

VAULT_ROOT = os.environ.get("KAOGONG_VAULT") or os.path.abspath(os.path.join(HERE, "..", "kaogongzhentizhengliu-main"))
# 数据目录与 python 代码目录解耦：Android 上代码在只读区，数据必须落在可写目录
DATA_DIR = os.environ.get("KG_DATA_DIR") or HERE
DB_PATH = os.path.join(DATA_DIR, "kaogong.db")          # 题库（只读，ATTACH 为 qdb）
USERS_DB_PATH = os.path.join(DATA_DIR, "users.db")      # 用户库（主连接：账号/学习记录，首次启动自动生成）
# 图片优先读数据目录内的自包含副本（WebP），没有再回退到原题库
_LOCAL_IMG = os.path.join(DATA_DIR, "90-图片")
_VAULT_IMG = os.path.join(VAULT_ROOT, "90-图片")
# 三级降级：数据目录里的自包含副本 → 题库原目录（PC）→ 数据目录（可写，用来缓存从电脑回源的图）。
# 原来的写法只有两级：安卓上数据目录没图时会指到 APK 内不存在的 VAULT_ROOT，
# os.makedirs 直接失败 → 回源永远 return False → 每张图都 404（「大量图片打不开」真因）。
IMG_ROOT = (_LOCAL_IMG if os.path.isdir(_LOCAL_IMG)
            else (_VAULT_IMG if os.path.isdir(_VAULT_IMG) else _LOCAL_IMG))

# 内置图片包：把 90-图片 打成 zip 放进 APK assets，Android 首启复制到数据目录。
# 缺图时**先读它** —— 这样离线也能看图，不再依赖「电脑回源」（「下载即用」的关键）。
# 格式：["KGI1" 4B][索引长度 uint32][gzip(JSON: name -> [offset, length])][图片字节...]
# 用「单文件 + 偏移索引」而不是 zip：39200 个 zip 条目会带 5.7MB 结构性开销
# （文件名在本地头和中央目录各存一次），而这个开销在 APK 里又被 aapt 压掉大半，
# 所以换 pack 对 APK 只省 ~1.5MB；真正的好处是一次 seek 就能取图（zip 要先查中央目录）。
IMG_PACK = os.path.join(DATA_DIR, "images.pack")
IMAGES_OLD_ZIP = os.path.join(DATA_DIR, "images.zip")     # 老版本兼容
_pack_lock = threading.Lock()
_pack = [None]      # (fileobj, index dict, payload_base)


def _open_pack():
    with _pack_lock:
        if _pack[0] is None:
            with open(IMG_PACK, "rb") as f:
                if f.read(4) != b"KGI1":
                    raise ValueError("bad pack magic")
                import struct
                n = struct.unpack("<I", f.read(4))[0]
                idx = json.loads(gzip.decompress(f.read(n)).decode("utf-8"))
                _pack[0] = (open(IMG_PACK, "rb"), idx, 8 + n)
        return _pack[0]


def pack_image(rel):
    """从内置图片包取一张图；没有就返回 None（名字用 / 分隔，与 URL 一致）。"""
    rel = rel.replace(os.sep, "/")
    if os.path.isfile(IMG_PACK):
        try:
            f, idx, base = _open_pack()
            ent = idx.get(rel)
            if not ent:
                return None
            f.seek(base + ent[0])
            return f.read(ent[1])
        except KeyError:
            return None
        except Exception:
            pass
    # 老版本（v0.0.2 及以前）装的是 images.zip，保留兼容
    if os.path.isfile(IMAGES_OLD_ZIP):
        try:
            import zipfile
            with zipfile.ZipFile(IMAGES_OLD_ZIP) as z:
                return z.read(rel)
        except Exception:
            return None
    return None
STATIC = os.environ.get("KG_STATIC") or os.path.join(HERE, "static")

# 热更新：KG_HOT 指向设备上的可写目录（Android = getExternalFilesDir()/hot，adb 可写）。
# 静态资源按「热更目录优先、内置目录兜底」解析 —— 删掉热更文件即可回退，不用重装 APK。
HOT_DIR = (os.environ.get("KG_HOT") or "").strip()
HOT_STATIC = os.path.join(HOT_DIR, "static") if HOT_DIR else ""


def static_file(rel):
    """静态资源解析：热更目录里存在就用它，否则回落 KG_STATIC。"""
    if HOT_STATIC:
        hot = os.path.join(HOT_STATIC, rel)
        if os.path.isfile(hot):
            return hot
    return os.path.join(STATIC, rel)

OPS_DIR = os.path.join(HERE, "ops")          # 运营面板静态页（与用户端完全分离）
PORT = int(os.environ.get("PORT") or os.environ.get("KAOGONG_PORT") or "8300")
BIND_HOST = os.environ.get("KG_BIND") or "0.0.0.0"
# 单用户模式（平板）：跳过登录，所有请求都落到 u1；图片缺失时回源到这台电脑
SINGLE_USER = os.environ.get("KG_SINGLE_USER") == "1"
REMOTE_BASE = (os.environ.get("KG_REMOTE_BASE") or "").rstrip("/")

# 「电脑地址」的唯一默认值：平板没填也能直接用（前端热更 / 进度拉取 / 图片回源三处共用）。
DEFAULT_PC_BASE = (os.environ.get("KG_PC_BASE") or "http://192.168.41.158:8300").rstrip("/")


def pc_base():
    """电脑地址：手动设置 > 启动参数 > 内置默认。

    平板一次填、三处生效，避免「热更能拉、图片打不开」这种分裂状态。
    """
    try:
        row = db().execute("SELECT value FROM settings WHERE key='pc_base'").fetchone()
        if row and row[0]:
            return str(row[0]).rstrip("/")
    except Exception:
        pass
    return (REMOTE_BASE or DEFAULT_PC_BASE).rstrip("/")
mimetypes.add_type("image/webp", ".webp")

_Q_TOTAL = None               # 题库总题数缓存
_LOCK = threading.RLock()      # 进程内写串行：绝不让两条连接同时写 users.db
_conn_local = threading.local()  # 当前请求借到的那条连接

def _new_conn():
    # timeout / busy_timeout 都放到 30s：外部（备份、sqlite3 命令行、另一实例）短暂占锁时
    # 宁可等一等，也不要把 "database is locked" 直接甩给用户
    c = sqlite3.connect(USERS_DB_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=30000")
    # ATTACH 必须在事务外（此刻刚 connect，无未决事务）；不支持参数绑定，' 需双写转义
    c.execute("ATTACH DATABASE '%s' AS qdb" % DB_PATH.replace("'", "''"))
    return c

class _Conn:
    """一条连接的生命周期：借出 → 用 → 关掉。
    用一条新建、用完即关，换来两件事：线程之间绝不共用同一条 SQLite 连接
    （之前所有线程共用一条，交叉提交/读未提交事务正是 locked 的放大器），
    且任何异常都不会把半截事务留在进程里把库锁死。"""
    def __enter__(self):
        self._c = _new_conn()
        _conn_local.c = self._c   # 临时借用也挂到线程上：db() 后续取用不会拿到已关闭的连接
        return self._c
    def __exit__(self, et, ev, tb):
        c, self._c = self._c, None
        if c is None:
            return False
        try:
            if c.in_transaction:
                c.rollback()
        finally:
            c.close()
        if getattr(_conn_local, "c", None) is c:
            _conn_local.c = None
        return False

def db():
    """主连接 = 用户库 users.db；题库 kaogong.db 以别名 qdb ATTACH 进来。
    题库表一律写 qdb.questions 等带前缀引用；跨库 JOIN/事务由 SQLite 主日志保证。"""
    t = getattr(_conn_local, "c", None)
    if t is None:   # 未显式借用（启动校验等）→ 临时一条，语句级自动提交
        with _Conn() as c:
            return c
    return t

def borrow():
    """一个请求内复用同一条连接（含事务）。"""
    ctx = _Conn()
    _conn_local.c = ctx.__enter__()
    return ctx

def unborrow():
    c = getattr(_conn_local, "c", None)
    if c is not None:
        _conn_local.c = None
        try:
            if c.in_transaction:
                c.rollback()
        finally:
            c.close()

def today():
    return datetime.date.today().isoformat()

def now():
    return datetime.datetime.now().isoformat(timespec="seconds")

_APP_VER = {"v": None, "mtime": None}

def app_ver():
    """当前前端版本号：以 index.html 的 kg-app-ver 为唯一来源。"""
    fp = static_file("index.html")
    try:
        mt = os.stat(fp).st_mtime
        if _APP_VER["mtime"] == mt and _APP_VER["v"]:
            return _APP_VER["v"]
        with open(fp, encoding="utf-8") as f:
            m = re.search(r'name="kg-app-ver"\s+content="([^"]+)"', f.read())
        v = m.group(1) if m else "0"
        _APP_VER.update(v=v, mtime=mt)
        return v
    except Exception:
        return _APP_VER["v"] or "0"

def q_one(sql, args=()):
    r = db().execute(sql, args).fetchone()
    return dict(r) if r else None

def _int(v, d):
    """query 参数安全取整：非数字/空 → 默认值（防 ?size=abc 直接 500）"""
    try:
        return int(v)
    except (TypeError, ValueError):
        return d

def q_all(sql, args=()):
    return [dict(r) for r in db().execute(sql, args).fetchall()]

class Unauthorized(Exception):
    """未登录 / token 失效。由 do_GET / do_POST 统一捕获并返回 401。"""


def auth_uid(token):
    """由 token 反查账号 id；无效或缺失返回 None。
    注意：绝不采信客户端传来的 u= 参数，避免越权访问他人数据。"""
    tok = (token or "").strip()
    if not tok:
        return None
    r = q_one("SELECT id FROM users WHERE token=? AND IFNULL(token,'')<>''", (tok,))
    return r["id"] if r else None


def need_uid(token):
    """解析 token → 账号 id；失败抛 Unauthorized（上层转 401）。"""
    if SINGLE_USER:            # 平板：无登录，全部落到 u1
        return DEFAULT_UID
    uid = auth_uid(token)
    if not uid:
        raise Unauthorized()
    return uid


def ensure_user(uid):
    """确保账号存在；不存在则按默认名创建。返回用户行。"""
    r = q_one("SELECT * FROM users WHERE id=?", (uid,))
    if not r:
        db().execute("INSERT INTO users(id,name,created) VALUES(?,?,?)",
                     (uid, "用户" + uid[-1], now()))
        db().commit()
        r = q_one("SELECT * FROM users WHERE id=?", (uid,))
    return r


def init_user_srs(uid):
    """新账号初始化。
    只建账号行、不预铺 2.7 万行空白进度：以前注册要写满全库题量，
    在 180 万行的 users.db 上要一两秒且长时间占写锁 —— 既慢又是 locked 的温床。
    现在进度按需生成：取题时 auto_create=1 会给抽到的题建行，
    统计「新题剩余」用总数减已学，不再依赖预铺行。"""
    return 0


def ensure_srs_rows(uid, qids):
    """给指定题补齐空白进度行（已存在的跳过）。抽题/看详情时按需调用，
    一条语句完成、耗时毫秒级，取代过去注册时一次性铺 2.7 万行。"""
    qids = [q for q in (qids or []) if q]
    if not qids:
        return
    vals = ",".join("(?,?,?)" for _ in qids)
    args = []
    for q in qids:
        args += [q, uid, "new"]
    with _LOCK:
        try:
            db().execute("INSERT OR IGNORE INTO srs(qid,user_id,status) VALUES " + vals, args)
            db().commit()
        except Exception:
            db().rollback()
            raise


def learned_qids(uid):
    """该账号已接触过的 qid 集合（有进度行即算）。"""
    return {r["qid"] for r in q_all("SELECT qid FROM srs WHERE user_id=?", (uid,))}


def q_total():
    """题库总题数（进程内缓存，题库是只读的）。"""
    global _Q_TOTAL
    if _Q_TOTAL is None:
        _Q_TOTAL = q_one("SELECT COUNT(*) n FROM qdb.questions")["n"]
    return _Q_TOTAL


# ============ 云端账号：密码哈希 / token 鉴权 ============
def pw_hash(pw):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, 200000)
    return f"{salt.hex()}$200000${dk.hex()}"


def pw_verify(pw, stored):
    try:
        salt_hex, it, hash_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt_hex), int(it))
        return secrets.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def new_token():
    return secrets.token_hex(24)


def cloud_uid(token):
    """由 token 反查云端账号 id（即用户名）；无效返回 None。"""
    if not token:
        return None
    r = q_one("SELECT id FROM cloud_accounts WHERE token=?", (token,))
    return r["id"] if r else None


# ============ 数据导出 / 导入（同步载体，支持本地与云端两套命名空间） ============
def _read_ns(prefix, uid_col, uid):
    """从指定命名空间（本地 srs / 云端 cloud_srs）读取某账号的全量业务数据。
    uid_col 为该命名空间的账号列名（本地为 user_id，云端为 uid）。"""
    return {
        "srs": q_all(f"""SELECT qid,status,ease,interval,repetitions,lapses,due,last_review,
                                correct,wrong,wb_status,wb_streak,last_choice
                         FROM {prefix}srs WHERE {uid_col}=?""", (uid,)),
        "reviews": q_all(f"""SELECT id,qid,grade,ts,interval_before,interval_after,ease,timeout
                           FROM {prefix}reviews WHERE {uid_col}=?""", (uid,)),
        "notes": q_all(f"SELECT qid,text,updated FROM {prefix}notes WHERE {uid_col}=?", (uid,)),
        "favorites": q_all(f"SELECT qid,added FROM {prefix}favorites WHERE {uid_col}=?", (uid,)),
        "doubt_status": q_all(f"SELECT qid,status,note,updated FROM {prefix}doubt_status WHERE {uid_col}=?", (uid,)),
        "exam_history": q_all(f"SELECT id,title,total,correct,score,duration,ts FROM {prefix}exam_history WHERE {uid_col}=?", (uid,)),
    }


def _write_ns(prefix, uid_col, uid, data):
    """把全量业务数据覆盖写入指定命名空间。全量覆盖（个人单用户、最后写入优先）。"""
    if not isinstance(data, dict):
        return
    with _LOCK:
        # 一次性长事务（原来逐表 commit，中途失败会留下半截数据）
        # srs：保留 qid 维度，按账号覆盖
        db().execute(f"DELETE FROM {prefix}srs WHERE {uid_col}=?", (uid,))
        for r in (data.get("srs") or []):
            db().execute(f"""INSERT OR REPLACE INTO {prefix}srs
                (qid,{uid_col},status,ease,interval,repetitions,lapses,due,last_review,
                 correct,wrong,wb_status,wb_streak,last_choice)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (r["qid"], uid, r.get("status", "new"), r.get("ease", 2.5), r.get("interval", 0),
                 r.get("repetitions", 0), r.get("lapses", 0), r.get("due"), r.get("last_review"),
                 r.get("correct", 0), r.get("wrong", 0), r.get("wb_status", "active"),
                 r.get("wb_streak", 0), r.get("last_choice")))
        db().execute(f"DELETE FROM {prefix}reviews WHERE {uid_col}=?", (uid,))
        for r in (data.get("reviews") or []):
            db().execute(f"""INSERT OR REPLACE INTO {prefix}reviews
                (id,qid,{uid_col},grade,ts,interval_before,interval_after,ease,timeout)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (r.get("id"), r.get("qid"), uid, r.get("grade"), r.get("ts"),
                 r.get("interval_before"), r.get("interval_after"), r.get("ease"), r.get("timeout", 0)))
        db().execute(f"DELETE FROM {prefix}notes WHERE {uid_col}=?", (uid,))
        for r in (data.get("notes") or []):
            db().execute(f"INSERT OR REPLACE INTO {prefix}notes(qid,{uid_col},text,updated) VALUES(?,?,?,?)",
                         (r["qid"], uid, r.get("text"), r.get("updated")))
        db().execute(f"DELETE FROM {prefix}favorites WHERE {uid_col}=?", (uid,))
        for r in (data.get("favorites") or []):
            db().execute(f"INSERT OR REPLACE INTO {prefix}favorites(qid,{uid_col},added) VALUES(?,?,?)",
                         (r["qid"], uid, r.get("added")))
        db().execute(f"DELETE FROM {prefix}doubt_status WHERE {uid_col}=?", (uid,))
        for r in (data.get("doubt_status") or []):
            db().execute(f"INSERT OR REPLACE INTO {prefix}doubt_status(qid,{uid_col},status,note,updated) VALUES(?,?,?,?,?)",
                         (r["qid"], uid, r.get("status"), r.get("note"), r.get("updated")))
        db().execute(f"DELETE FROM {prefix}exam_history WHERE {uid_col}=?", (uid,))
        for r in (data.get("exam_history") or []):
            db().execute(f"""INSERT OR REPLACE INTO {prefix}exam_history
                (id,title,total,correct,score,duration,ts,{uid_col}) VALUES(?,?,?,?,?,?,?,?)""",
                (r.get("id"), r.get("title"), r.get("total"), r.get("correct"),
                 r.get("score"), r.get("duration"), r.get("ts"), uid))
        db().commit()


def export_data(uid):
    """导出本地某账号（u1..u3）的全部学习数据。"""
    return _read_ns("", "user_id", uid)


def import_data(uid, data):
    """用 data 覆盖本地某账号的全部学习数据。"""
    _write_ns("", "user_id", uid, data)


def export_cloud(uid):
    """导出云端某账号的全部学习数据。"""
    return _read_ns("cloud_", "uid", uid)


def import_cloud(uid, data):
    """用 data 覆盖云端某账号的全部学习数据。"""
    _write_ns("cloud_", "uid", uid, data)


# ---------- 拆库迁移：旧版混合 kaogong.db → 纯题库 + users.db（一次性，幂等） ----------
USER_TABLES = ("users", "srs", "reviews", "notes", "favorites", "doubt_status", "settings",
               "exam_history", "cloud_accounts", "cloud_meta", "cloud_srs", "cloud_reviews",
               "cloud_notes", "cloud_favorites", "cloud_doubt_status", "cloud_exam_history")


def ensure_split():
    """首次以拆库版启动时自动迁移：把 kaogong.db 里的用户表搬到 users.db。
    单事务跨 ATTACH 库（SQLite 主日志保证原子），失败整体回滚；迁移后主库 VACUUM 收缩。
    不开 WAL——跨库原子性依赖回滚日志的 super-journal。"""
    if os.path.exists(USERS_DB_PATH):
        return  # 已拆分，幂等返回
    src = sqlite3.connect(DB_PATH, timeout=30)
    have = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    src.close()
    if "users" not in have:
        return  # 纯题库 + 全新用户 → ensure_tables 自建空用户库即可
    bak = DB_PATH + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.copy2(DB_PATH, bak)
    print(f"[split] 备份原库 → {bak}")
    dst = sqlite3.connect(USERS_DB_PATH, timeout=30)
    dst.isolation_level = None  # 手动事务
    dst.execute("ATTACH DATABASE '%s' AS old" % DB_PATH.replace("'", "''"))
    try:
        dst.execute("BEGIN")
        for t in USER_TABLES:
            row = dst.execute("SELECT sql FROM old.sqlite_master WHERE type='table' AND name=?",
                              (t,)).fetchone()
            if not row:
                continue
            dst.execute(row[0])  # 原样 DDL 建入 users.db
            cols = ",".join(r[1] for r in dst.execute(f"PRAGMA old.table_info({t})"))
            dst.execute(f"INSERT INTO main.{t}({cols}) SELECT {cols} FROM old.{t}")
            n = dst.execute("SELECT changes()").fetchone()[0]
            print(f"[split] {t}: {n} 行")
        ph = ",".join("?" * len(USER_TABLES))
        for (sql,) in dst.execute("SELECT sql FROM old.sqlite_master WHERE type='index' "
                                  f"AND sql IS NOT NULL AND tbl_name IN ({ph})", USER_TABLES):
            dst.execute(sql)
        for t in USER_TABLES:
            dst.execute(f"DROP TABLE old.{t}")
        dst.execute("COMMIT")
    except Exception as e:
        dst.execute("ROLLBACK")
        dst.close()
        print(f"[split] 迁移失败已回滚（原库与 users.db 均未破坏）: {e}")
        sys.exit(1)
    dst.execute("DETACH DATABASE old")
    dst.close()
    v = sqlite3.connect(DB_PATH, timeout=30)
    v.execute("VACUUM")  # 事务外收缩主库
    v.close()
    print("[split] 题库/用户库拆分完成：kaogong.db(纯题库) + users.db")


def _warm():
    """启动预热：把首页要用的统计和整份 qid 列表先读一遍，让 OS 页缓存兜住冷读。"""
    try:
        q_all("SELECT qid FROM qdb.questions")
        q_all("SELECT module, COUNT(*) n FROM qdb.questions GROUP BY module")
    except Exception as e:
        print("[WARN] 预热失败（不影响服务）:", e)


def ensure_tables():
    migrate_v2.ensure(db())   # v2：多用户隔离 / 错题本字段 / 超时标记（幂等；含缺表兜底）
    migrate_v4.ensure(db())   # v4：自建题标记 origin + 解析多版本 analysis_versions
    db().executescript("""
    CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, name TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS notes(
        qid TEXT PRIMARY KEY, text TEXT, updated TEXT);
    CREATE TABLE IF NOT EXISTS favorites(
        qid TEXT PRIMARY KEY, added TEXT);
    CREATE TABLE IF NOT EXISTS doubt_status(
        qid TEXT PRIMARY KEY, status TEXT, note TEXT, updated TEXT);
    CREATE TABLE IF NOT EXISTS settings(
        key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS exam_history(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT, total INT, correct INT, score REAL, duration INT, ts TEXT);
    """)
    if not q_one("SELECT value FROM settings WHERE key='daily_goal'"):
        db().execute("INSERT INTO settings(key,value) VALUES('daily_goal','20')")
    db().commit()
    progress_sync.ensure_schema(db())   # v2：设备身份 / 对端快照 / 进度垃圾箱 / 模式
    # v2：作答记录补「耗时」与「模式」，供「今日/总进度按模式筛选 + 单题均耗时」使用
    for _col, _ddl in (("elapsed_ms", "INTEGER DEFAULT 0"), ("mode", "TEXT DEFAULT ''")):
        try:
            db().execute("ALTER TABLE reviews ADD COLUMN %s %s" % (_col, _ddl))
            db().commit()
        except Exception:
            pass          # 已存在
    # 游客(匿名)账号标记：anon=1 表示免注册账号，退出时一并清除数据
    try:
        db().execute("ALTER TABLE users ADD COLUMN anon INTEGER DEFAULT 0")
        db().commit()
    except Exception:
        pass
    # ---------- 云端账号体系（与本地纯昵称账号并存，互不影响） ----------
    db().executescript("""
    CREATE TABLE IF NOT EXISTS cloud_accounts(
        id TEXT PRIMARY KEY, username TEXT UNIQUE,
        pw_hash TEXT, token TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS cloud_meta(uid TEXT PRIMARY KEY, last_sync TEXT);
    CREATE TABLE IF NOT EXISTS cloud_srs(
        qid TEXT NOT NULL, uid TEXT NOT NULL,
        status TEXT DEFAULT 'new', ease REAL DEFAULT 2.5,
        interval INTEGER DEFAULT 0, repetitions INTEGER DEFAULT 0,
        lapses INTEGER DEFAULT 0, due TEXT, last_review TEXT,
        correct INTEGER DEFAULT 0, wrong INTEGER DEFAULT 0,
        wb_status TEXT DEFAULT 'active', wb_streak INTEGER DEFAULT 0,
        last_choice TEXT, PRIMARY KEY(qid, uid));
    CREATE TABLE IF NOT EXISTS cloud_reviews(
        id INTEGER PRIMARY KEY AUTOINCREMENT, qid TEXT, uid TEXT NOT NULL,
        grade INT, ts TEXT, interval_before INT, interval_after INT, ease REAL,
        timeout INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS cloud_notes(
        qid TEXT NOT NULL, uid TEXT NOT NULL, text TEXT, updated TEXT,
        PRIMARY KEY(qid, uid));
    CREATE TABLE IF NOT EXISTS cloud_favorites(
        qid TEXT NOT NULL, uid TEXT NOT NULL, added TEXT, PRIMARY KEY(qid, uid));
    CREATE TABLE IF NOT EXISTS cloud_doubt_status(
        qid TEXT NOT NULL, uid TEXT NOT NULL, status TEXT, note TEXT, updated TEXT,
        PRIMARY KEY(qid, uid));
    CREATE TABLE IF NOT EXISTS cloud_exam_history(
        id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, total INT, correct INT,
        score REAL, duration INT, ts TEXT, uid TEXT);
    CREATE INDEX IF NOT EXISTS idx_cloud_srs ON cloud_srs(uid);
    CREATE INDEX IF NOT EXISTS idx_cloud_rev ON cloud_reviews(uid);
    """)

def get_setting(key, default=None):
    r = q_one("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else default

def resolve_qid(qid_int):
    r = q_one("SELECT qid FROM qdb.questions WHERE id=?", (qid_int,))
    return r["qid"] if r else None

# 练习阶段对题干/材料做答案剧透清洗，避免直接泄露正确选项字母
_ANS_LEAK_PATTERNS = [
    # 负向断言(?!\s*项)：避免误伤题干设问，如"正确答案为D项的题目有多少道？"
    re.compile(r"正确答案[是为：: ]*[A-F](?!\s*项)"),
    re.compile(r"本题(的)?答案[是为：: ]*[A-F]"),
    re.compile(r"答案选[是为：: ]*[A-F]"),
    re.compile(r"应选[择：: ]*[A-F]"),
    re.compile(r"应当?选[择：: ]*[A-F]"),
    re.compile(r"因此?选[是为：: ]*[A-F]"),
    re.compile(r"故(而)?选[是为：: ]*[A-F]"),
]


def mask_answer_leak(text):
    """把题干/材料里直接点出正确选项的句式替换为占位，避免练习时剧透。
    仅作用于做题阶段(reveal=False)；作答后看解析(reveal=True)保留原文。"""
    if not text:
        return text
    for p in _ANS_LEAK_PATTERNS:
        text = p.sub("【答案已隐藏】", text)
    return text


# ---- 整块泄露剥离：材料里混入的「疑点/官方解析」备注会直接写出"答案X" ----
# Obsidian callout 块：'> [!warning] 标题' 及其后续连续的 '>' 行
_LEAK_CALLOUT = re.compile(r"^[ \t]*>[^\n]*(?:\n[ \t]*>[^\n]*)*", re.M)
# HTML 引用块
_LEAK_BLOCKQUOTE = re.compile(r"<blockquote\b[\s\S]*?</blockquote>", re.I)
# 行内强解析信号（用于兜底清理不带 callout 标记的裸解析段落）
_LEAK_LINE = re.compile(
    r"(官方解析|疑点|待人工复核|人工复核"
    r"|不影响\s*(正确)?答案|不影响结论|不影响本题"
    r"|与答案\s*[：:]?\s*[A-F]|答案\s*[：:]?\s*[A-F]\s*(无误|一致|不受影响)"
    r"|以\s*[A-F]\s*作答为准|解析笔误|应为笔误|结论\s*无误)")


def strip_leak_blocks(text):
    """剥离材料里混入的解析/疑点备注块（做题阶段调用）。
    这些块形如 '> [!warning] 疑点（官方解析可能有误…）' 并在正文中直接写明"答案B"，
    属于解析范畴，作答前展示等于剧透。看解析(reveal=True)时保留原文。"""
    if not text:
        return text
    s = _LEAK_BLOCKQUOTE.sub("", text)
    s = _LEAK_CALLOUT.sub("", s)          # 覆盖 190 条 callout 材料
    # 兜底：整行含强解析信号的（且不含图片标签）直接剔除，避免裸解析段落残留
    out = []
    for line in s.split("\n"):
        plain = re.sub(r"<[^>]+>", "", line)
        if plain.strip() and not re.search(r"<img|<p>|</p>", line, re.I) \
                and _LEAK_LINE.search(plain):
            continue
        out.append(line)
    s = "\n".join(out)
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    return s


def safe_material(text, mask=True):
    """做题阶段展示材料：先剥离泄露块，再打码残留句式。"""
    if not text:
        return text
    s = strip_leak_blocks(text)
    return mask_answer_leak(s) if mask else s


# ---------- v4：解析多版本 / 自建题目 / 拍照上传 ----------
UPLOAD_SUB = "上传"                       # 上传图落 IMG_ROOT/上传/YYYYMM/
OCRBIN = os.path.join(HERE, "ocrbin")     # build_ocr.sh 编译产物；缺失时 OCR 优雅降级
MAX_UPLOAD = 20 * 1024 * 1024
IMG_MAGIC = ((b"\x89PNG\r\n", ".png"), (b"\xff\xd8\xff", ".jpg"),
             (b"RIFF", ".webp"), (b"GIF8", ".gif"))


def av_list(qid):
    """一道题的全部解析版本，主版本排前。"""
    return q_all("""SELECT id,qid,kind,title,content,imgs,answer,source,created_at,updated_at,is_primary
                    FROM analysis_versions WHERE qid=? ORDER BY is_primary DESC, id ASC""", (qid,))


def av_primary(qid):
    return q_one("SELECT * FROM analysis_versions WHERE qid=? AND is_primary=1 LIMIT 1", (qid,))


def _new_my_qid():
    """自建题号：M000001 起单调递增（与题库的数字题号互不干扰）。"""
    r = q_one("SELECT qid FROM qdb.questions WHERE qid LIKE 'M%' ORDER BY qid DESC LIMIT 1")
    n = 1
    if r and r["qid"][1:].isdigit():
        n = int(r["qid"][1:]) + 1
    return "M%06d" % n


def insert_mine(vals, opts, qtype="single"):
    """自建题入库：手工新建（/api/manage/save）与批量导入（/api/import/save）共用。

    qtype 支持 single / multi / judge —— 原 manage 那条硬编码 single，导入多选会丢语义。
    """
    qid = _new_my_qid()
    refs = extract_imgs(vals.get("stem", ""))
    db().execute("""INSERT INTO qdb.questions
        (qid,module,category,kadian,region,year,paper,ask_model,reasoning,fastest,pitfalls,mother,
         stem,options,answer,analysis,material,material_ref,doubt,related,img_refs,has_image,
         path,freq,qtype,source,n_paper,origin,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (qid, vals.get("module", ""), vals.get("category", ""), vals.get("kadian", ""),
                  vals.get("region", ""), vals.get("year", ""), vals.get("paper", ""),
                  vals.get("ask_model", ""), vals.get("reasoning", ""), vals.get("fastest", ""),
                  vals.get("pitfalls", ""), vals.get("mother", ""), vals.get("stem", ""),
                  json.dumps(opts or [], ensure_ascii=False), vals.get("answer", ""),
                  vals.get("analysis", ""), vals.get("material", ""), "", "", "",
                  refs, 1 if refs else 0,
                  "", 1, qtype, "自建", 1, "mine", now(), now()))
    db().commit()
    return q_one("SELECT id FROM qdb.questions WHERE qid=?", (qid,))["id"], qid



def extract_imgs(text):
    """从 HTML 里抠出 /90-图片/ 引用（与 parse.py 同口径）。"""
    refs = re.findall(r"/90-图片/[^\"' )>]+", text or "")
    return ",".join(dict.fromkeys(refs))[:2000]


def draft_from_ocr(text):
    """OCR 原文 → 题干/选项/答案草稿（只出骨架，必须人工校对）。
    行首 A./B、/C）… 视为选项；「答案：C」抽出答案；其余归题干。"""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    ans = ""
    for ln in list(lines):
        m = re.search(r"(?:正确答案|答案|参考答案)\s*[:：]?\s*([A-Fa-f]{1,4})\b", ln)
        if m:
            ans = m.group(1).upper()
            lines.remove(ln)
            break
    pat = re.compile(r"^([A-Da-d])\s*[\.、．\)）:：]\s*(.*)$")
    stem, opts = [], []
    for ln in lines:
        m = pat.match(ln)
        if m and (not opts or m.group(1).upper() > opts[-1]["key"]):
            k = m.group(1).upper()
            opts.append({"key": k, "label": m.group(2).strip(), "html": ""})
        elif opts:
            opts[-1]["label"] += ln          # 选项悬挂续行
        else:
            stem.append(ln)
    if len(opts) < 2:                        # 没识别到像样的选项就整段当题干
        stem, opts = lines, []
    for o in opts:
        o["label"] = re.sub(r"\s+", " ", o["label"]).strip()
        o["html"] = o["label"]
    return {"stem": "\n".join(stem).strip(), "options": opts, "answer": ans}


def clean_card(row, reveal=False, uid=DEFAULT_UID):
    d = {
        "id": row["id"], "qid": row["qid"], "module": row["module"],
        "category": row["category"], "kadian": row["kadian"],
        "region": row["region"], "year": row["year"], "paper": row["paper"],
        "ask_model": row["ask_model"],
        # 做题阶段(reveal=False)才清洗；看解析时还原原题原文
        "stem": mask_answer_leak(row["stem"]) if not reveal else row["stem"],
        "options": json.loads(row["options"] or "[]"),
        "material": safe_material(row["material"]) if not reveal else row["material"],
        "material_ref": row.get("material_ref", ""),
        "qtype": row["qtype"],       # single / multi / judge —— 前端据此决定单选还是多选提交
    }
    if not reveal:
        for o in d["options"]:
            o["is_answer"] = False
    else:
        # 解析多版本：is_primary=1 的版本若带 answer 则覆盖判分答案；
        # 题库原答案始终保留在 answer_official，便于对照。
        vers = av_list(row["qid"])
        prim = next((v for v in vers if v["is_primary"]), None)
        if prim and (prim.get("answer") or "").strip():
            keys = set(re.sub(r"[^A-Fa-f]", "", prim["answer"]).upper())
            for o in d["options"]:
                o["is_answer"] = (o.get("key") or "") in keys
        d.update({
            "answer": (prim or {}).get("answer") or row["answer"],
            "answer_official": row["answer"], "versions": vers,
            "reasoning": row["reasoning"],
            "fastest": row["fastest"], "pitfalls": row["pitfalls"],
            "mother": row["mother"], "analysis": row["analysis"],
            "doubt": row["doubt"], "related": row["related"],
        })
        eqid = row["qid"]
        nt = q_one("SELECT text,updated FROM notes WHERE qid=? AND user_id=?", (eqid, uid))
        d["note"] = nt["text"] if nt else ""
        d["note_updated"] = nt["updated"] if nt else ""
        d["fav"] = 1 if q_one("SELECT qid FROM favorites WHERE qid=? AND user_id=?", (eqid, uid)) else 0
        ds = q_one("SELECT status,note FROM doubt_status WHERE qid=? AND user_id=?", (eqid, uid))
        d["doubt_status"] = ds["status"] if ds else ""
        d["srs_wrong"] = (q_one("SELECT wrong FROM srs WHERE qid=? AND user_id=?", (eqid, uid)) or {}).get("wrong", 0)
    vr = q_one("SELECT * FROM qdb.review_verified WHERE qid=?", (row["qid"],))
    if vr:
        # 做题阶段仅给"已复核"标记，不剧透答案；作答后(reveal)才给完整核实详情
        d["verified"] = {"status": vr["status"]} if not reveal else {
            "status": vr["status"], "answer": vr["verified_answer"],
            "supplement": vr["supplement"], "source_name": vr["source_name"],
            "source_url": vr["source_url"], "reasoning": vr["reasoning"],
        }
    else:
        d["verified"] = None
    return d

def plain_text(html, n=None):
    """题干/材料去 HTML 标签，取纯文本（导出与搜索摘要用）。"""
    s = re.sub(r"<[^>]+>", " ", html or "")
    s = re.sub(r"&(nbsp|amp|lt|gt|quot);?", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n] if n else s


def build_where(module, category, kadian):
    cond, args = [], []
    if module:
        cond.append("q.module=?"); args.append(module)
    if category:
        cond.append("q.category=?"); args.append(category)
    if kadian:
        cond.append("q.kadian LIKE ?"); args.append("%" + kadian + "%")
    return (" AND " + " AND ".join(cond)) if cond else "", args
def review_stat(uid, day=None, mode="", module="", region="", year="", dfrom="", dto=""):
    """作答聚合（今日 / 总进度共用）。准度按 grade>=3 记对，与 sm2 判分口径一致。

    reviews 只有 qid/grade/ts/elapsed_ms/mode；按模块/地区/年份筛需 JOIN 题库。
    ponytail: LEFT JOIN 全表扫，2.7 万题 + 数万条作答仍是毫秒级；上百万条再考虑加索引。
    """
    cond, args = [], []
    if day:
        cond.append("date(r.ts)=?"); args.append(day)
    if mode:
        cond.append("r.mode=?"); args.append(mode)
    if module:
        cond.append("q.module=?"); args.append(module)
    if region:
        cond.append("q.region=?"); args.append(region)
    if year:
        cond.append("q.year=?"); args.append(year)
    if dfrom:
        cond.append("date(r.ts)>=?"); args.append(dfrom)
    if dto:
        cond.append("date(r.ts)<=?"); args.append(dto)
    w = (" AND " + " AND ".join(cond)) if cond else ""
    r = q_one("SELECT COUNT(*) n, COUNT(DISTINCT r.qid) qc, "
              "COALESCE(SUM(r.elapsed_ms),0) ms, "
              "COALESCE(SUM(CASE WHEN r.grade>=3 THEN 1 ELSE 0 END),0) ok, "
              "COUNT(DISTINCT CASE WHEN r.grade<3 THEN r.qid END) wrongq "
              "FROM reviews r LEFT JOIN qdb.questions q ON q.qid=r.qid "
              "WHERE r.user_id=?" + w, (uid, *args))
    n = r["n"] or 0
    return {"answered": n, "questions": r["qc"] or 0, "wrong_questions": r["wrongq"] or 0,
            "total_ms": r["ms"] or 0, "avg_ms": int((r["ms"] or 0) / n) if n else 0,
            "correct": r["ok"] or 0,
            "accuracy": round((r["ok"] or 0) * 100.0 / n, 1) if n else 0.0}


# ============ 只读运营面板（/ops）============
# 设计约束：
# 1. 口令只从环境变量 OPS_TOKEN 取，不落库、不进代码库；未配置则整个面板不可用（默认关闭）。
# 2. 会话令牌只存在进程内存（重启即失效），与用户 token 体系完全隔离 —— 普通用户 token 进不来。
# 3. 全部接口只读：只做 SELECT，没有任何写库路径。
OPS_TOKEN = (os.environ.get("OPS_TOKEN") or "").strip()
_OPS_SESS = {}            # sid -> (expire_ts, ua_hash)
_OPS_TTL = 8 * 3600
_OPS_TRIES = {}           # ip -> [timestamps]，失败口令限流
_OPS_HIDE_ANON = os.environ.get("OPS_HIDE_ANON", "1") != "0"   # 默认不把游客算进活跃


def ops_enabled():
    """口令至少 16 位才启用 —— 短口令等同没口令，宁可面板不可用。"""
    return len(OPS_TOKEN) >= 16


def _ops_rate_ok(ip):
    """同一 IP 10 分钟内最多 8 次失败，防暴力猜口令。"""
    now_ts = time.time()
    lst = [t for t in _OPS_TRIES.get(ip, []) if now_ts - t < 600]
    _OPS_TRIES[ip] = lst
    return len(lst) < 8


def _ops_fail(ip):
    _OPS_TRIES.setdefault(ip, []).append(time.time())


def ops_issue():
    sid = secrets.token_urlsafe(32)
    _OPS_SESS[sid] = (time.time() + _OPS_TTL, None)
    if len(_OPS_SESS) > 32:      # 会话上限，防内存被刷
        for k in sorted(_OPS_SESS, key=lambda k: _OPS_SESS[k][0])[:len(_OPS_SESS) - 32]:
            _OPS_SESS.pop(k, None)
    return sid


def ops_check(sid):
    rec = _OPS_SESS.get(sid or "")
    if not rec:
        return False
    if rec[0] < time.time():
        _OPS_SESS.pop(sid, None)
        return False
    return True


def ops_drop(sid):
    _OPS_SESS.pop(sid or "", None)


def ops_overview(days=30):
    days = max(1, min(365, int(days)))
    anon_cond = " AND IFNULL(u.anon,0)=0" if _OPS_HIDE_ANON else ""
    t = today()
    c = db()
    one = lambda sql, a=(): (c.execute(sql, a).fetchone() or [0])[0]

    # --- 账号 ---
    total_users = one("SELECT COUNT(*) FROM users")
    real_users = one("SELECT COUNT(*) FROM users WHERE IFNULL(anon,0)=0")
    anon_users = total_users - real_users
    new_today = one("SELECT COUNT(*) FROM users WHERE date(created)=?", (t,))
    new_7 = one("SELECT COUNT(*) FROM users WHERE date(created)>=date(?,'-6 day')", (t,))

    # --- 活跃（有答题记录 = 真学过的证据）---
    def active_users(d0):
        return one(f"""SELECT COUNT(DISTINCT r.user_id) FROM reviews r JOIN users u ON u.id=r.user_id
                       WHERE date(r.ts)>=date(?,'-{d0} day'){anon_cond}""", (t,))
    act_today = one(f"""SELECT COUNT(DISTINCT r.user_id) FROM reviews r JOIN users u ON u.id=r.user_id
                        WHERE date(r.ts)=?{anon_cond}""", (t,))
    act_7, act_30 = active_users(6), active_users(29)

    # --- 答题量 ---
    ans_today = one("SELECT COUNT(*) FROM reviews WHERE date(ts)=?", (t,))
    ans_7 = one("SELECT COUNT(*) FROM reviews WHERE date(ts)>=date(?,'-6 day')", (t,))
    ans_all = one("SELECT COUNT(*) FROM reviews")

    # --- 日期轴先铺满（没数据的日期补 0），否则柱子会挤在一侧、刻度也对不上 ---
    d0 = (datetime.date.today() - datetime.timedelta(days=days - 1)).isoformat()
    axis = [(datetime.date.fromisoformat(d0) + datetime.timedelta(days=i)).isoformat()
            for i in range(days)]

    # --- 每日趋势 ---
    rows = {r["d"]: dict(r) for r in c.execute(f"""
        SELECT date(r.ts) d, COUNT(DISTINCT r.user_id) users, COUNT(*) answers,
               SUM(CASE WHEN r.grade>=3 THEN 1 ELSE 0 END) right_n
        FROM reviews r JOIN users u ON u.id=r.user_id
        WHERE date(r.ts)>=date(?,'-{days - 1} day'){anon_cond}
        GROUP BY d ORDER BY d""", (t,))}
    trend = [rows.get(d) or {"d": d, "users": 0, "answers": 0, "right_n": 0} for d in axis]

    # --- 新增账号趋势 ---
    rrows = {r["d"]: dict(r) for r in c.execute(f"""
        SELECT date(u.created) d, COUNT(*) n,
               SUM(CASE WHEN IFNULL(u.anon,0)=0 THEN 1 ELSE 0 END) real_n
        FROM users u WHERE date(u.created)>=date(?,'-{days - 1} day')
        GROUP BY d ORDER BY d""", (t,))}
    reg = [rrows.get(d) or {"d": d, "n": 0, "real_n": 0} for d in axis]

    # --- 用户粘性分布 ---
    stick = [dict(r) for r in c.execute(f"""
        SELECT CASE WHEN n>=100 THEN '100+ 题' WHEN n>=30 THEN '30-99 题'
                    WHEN n>=10 THEN '10-29 题' WHEN n>=1 THEN '1-9 题' ELSE '0 题' END b,
               COUNT(*) n FROM (
            SELECT u.id, COUNT(r.user_id) n FROM users u
            LEFT JOIN reviews r ON r.user_id=u.id WHERE 1=1{anon_cond} GROUP BY u.id)
        GROUP BY b""")]

    # --- 最近活跃账号（只显示昵称与量级，不含任何学习内容）---
    recent = [dict(r) for r in c.execute(f"""
        SELECT u.name, IFNULL(u.anon,0) anon, MAX(r.ts) last_ts, COUNT(*) answers
        FROM reviews r JOIN users u ON u.id=r.user_id
        WHERE date(r.ts)>=date(?,'-6 day'){anon_cond}
        GROUP BY u.id ORDER BY last_ts DESC LIMIT 12""", (t,))]

    return {
        "today": t,
        "accounts": {"total": total_users, "real": real_users, "anon": anon_users,
                     "new_today": new_today, "new_7": new_7},
        "active": {"today": act_today, "d7": act_7, "d30": act_30},
        "answers": {"today": ans_today, "d7": ans_7, "all": ans_all},
        "trend": trend, "reg": reg, "stick": stick, "recent": recent,
        "scope": "正式账号" if _OPS_HIDE_ANON else "含游客",
    }


# 完整性自检很贵：1.8GB 的 users.db 上 PRAGMA quick_check 实测要分钟级，
# 且 journal_mode=delete 下它会持共享锁把并发写全堵住（曾导致游客登录 database is locked）。
# 结论：这个操作不属于 HTTP 请求，也不该跟服务跑在同一个连接/线程里。
# 做法：接口只报告 state 文件；真正的检查由独立进程（运维脚本/低峰期 cron）写文件。
_INTEG_FILE = os.path.join(HERE, "kaogong-integrity.json")
_INTEG_CACHE = {"mtime": None, "data": None}


def _integrity_read():
    """读最近一次自检结果（独立进程写入的文件），带 mtime 缓存，绝不触发实际检查。"""
    try:
        st = os.stat(_INTEG_FILE)
    except Exception:
        return {"state": "未执行", "at": None, "took": None,
                "how": "由服务器定时任务或手动执行 check_integrity.py 生成"}
    if _INTEG_CACHE["mtime"] == st.st_mtime:
        return _INTEG_CACHE["data"]
    try:
        with open(_INTEG_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        data = {"state": "读取失败: " + str(e)[:60], "at": None, "took": None}
    _INTEG_CACHE.update(mtime=st.st_mtime, data=data)
    return data


def ops_health():
    """题库与库文件健康度（只读，全部走计数与缓存，不做重活）。"""
    c = db()
    out = {"questions": q_one("SELECT COUNT(*) n FROM qdb.questions")["n"]}
    ig = _integrity_read()
    out["integrity"] = ig.get("state") or "未执行"
    out["integrity_at"] = ig.get("at")
    out["integrity_took"] = ig.get("took")
    try:
        out["users_db_mb"] = round(os.path.getsize(USERS_DB_PATH) / 1048576)
        out["qbank_mb"] = round(os.path.getsize(DB_PATH) / 1048576)
    except Exception:
        pass
    out["srs_rows"] = q_one("SELECT COUNT(*) n FROM srs")["n"]
    out["no_analysis"] = q_one("SELECT COUNT(*) n FROM qdb.questions WHERE IFNULL(analysis,'')=''")["n"]
    out["no_image_flag"] = q_one("SELECT COUNT(*) n FROM qdb.questions WHERE has_image=1")["n"]
    out["by_module"] = q_all("SELECT module m, COUNT(*) n FROM qdb.questions GROUP BY module ORDER BY n DESC")
    out["db_journal_mode"] = c.execute("PRAGMA journal_mode").fetchone()[0]
    out["ops_scope"] = "正式账号" if _OPS_HIDE_ANON else "含游客"
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # gzip 压缩结果缓存（静态文件按 path+mtime 复用，避免每请求重复压缩）
    _GZ_CACHE = {}
    _GZ_TYPES = ("text/", "application/json", "application/javascript")

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None, gz_key=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        # gzip：文本类响应 + 客户端支持 + 超过阈值才压（304/HEAD/小响应自动跳过）；
        # 必须在 send_response（状态行）之后、end_headers 之前发头
        if (code == 200 and gz_key is not False and len(body) > 512
                and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
                and any(t in ctype for t in self._GZ_TYPES)):
            if gz_key:
                hit = self._GZ_CACHE.get(gz_key)
                if hit and hit[0] == gz_key[1]:
                    body = hit[1]
                else:
                    body = gzip.compress(body, 6)
                    if len(self._GZ_CACHE) > 64:
                        self._GZ_CACHE.clear()
                    self._GZ_CACHE[gz_key] = (gz_key[1], body)
            else:
                body = gzip.compress(body, 6)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # 跨域：云端服务器常与本机应用不同源（不同主机/端口），需放行 CORS
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        # 默认禁用缓存；但若 extra 已提供 Cache-Control（如静态资源/图片长缓存），
        # 则不再叠加 no-store，避免两个 Cache-Control 头互相冲突导致缓存失效。
        if not extra or "Cache-Control" not in extra:
            self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _file(self, path, cache=True, max_age=86400, revalidate=False):
        """发送磁盘文件；静态资源/图片默认长缓存(强缓存+ETag+304)，
        避免资料分析材料展开时几十张公式图反复向服务端拉取导致卡顿。
        revalidate=True → 只发 `no-cache`（仍带 ETag，未变更返回 304），
        用于 index.html / app.js / style.css，保证改版后浏览器立即拿到新文件。"""
        try:
            st = os.stat(path)
        except Exception:
            return self._send(404, {"error": "not found"})
        with open(path, "rb") as f:
            data = f.read()
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        extra = {}
        if cache:
            etag = f'"{st.st_size:x}-{int(st.st_mtime):x}"'
            extra["Cache-Control"] = "no-cache" if revalidate else f"public, max-age={max_age}"
            extra["Last-Modified"] = email.utils.formatdate(st.st_mtime, usegmt=True)
            extra["ETag"] = etag
            inm = self.headers.get("If-None-Match")
            ims = self.headers.get("If-Modified-Since")
            if inm and inm.strip('"') == etag.strip('"'):
                return self._send(304, b"", extra=extra)
            if ims and not inm:
                try:
                    its = email.utils.parsedate_to_datetime(ims)
                    if its.tzinfo is None:
                        its = its.replace(tzinfo=datetime.timezone.utc)
                    if st.st_mtime <= its.timestamp() + 1:
                        return self._send(304, b"", extra=extra)
                except Exception:
                    pass
        self._send(200, data, ctype, extra=extra, gz_key=(path, int(st.st_mtime)))

    def _fetch_remote_image(self, rel, fp):
        """本机没有这张图 → 从 KG_REMOTE_BASE 拉一份并落盘（平板按需缓存）。"""
        # 整条路径都要 quote：前缀里的「图片」是中文，不编码的话 urllib 会抛
        # UnicodeEncodeError（Python 不像浏览器会自动转义），被下面 except 吞成 404。
        # 这就是「平板上一张图都打不开」的真因 —— PC 上图片在本地，这条路径从不执行。
        url = pc_base() + urllib.parse.quote("/90-图片/" + rel)
        try:
            os.makedirs(os.path.dirname(fp) or IMG_ROOT, exist_ok=True)
            with urllib.request.urlopen(url, timeout=15) as r:
                if r.status != 200:
                    return False
                data = r.read()
            if not data or data[:4] == b"<!DO":     # 别把错误页当图片存下来
                return False
            with open(fp, "wb") as f:
                f.write(data)
            return True
        except Exception as e:
            print("[WARN] 图片回源失败 %s: %r" % (url, e), flush=True)
            return False

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(u.path)
        qs = urllib.parse.parse_qs(u.query)
        g = lambda k, d="": (qs.get(k) or [d])[0]

        if path == "/" or path == "/index.html":
            return self._file(static_file("index.html"), cache=True, revalidate=True)
        if path == "/ops" or path == "/ops/":
            # 未配置口令 → 404，连"这里有个后台"都不暴露
            if not ops_enabled():
                return self._send(404, {"error": "no route"})
            fp = os.path.join(OPS_DIR, "index.html")
            return self._file(fp, cache=False)
        if path.startswith("/ops/api/"):
            return self.ops_api(path[len("/ops/api/"):], g)

        if path == "/favicon.ico":
            return self._send(200, b"", "image/x-icon")
        if path == "/sw.js":
            # Service Worker 必须从根路径发出，作用域才能覆盖整站；
            # 同时给 Service-Worker-Allowed 兜底，并禁止缓存以便随时更新策略。
            try:
                with open(static_file("sw.js"), "rb") as f:
                    data = f.read()
                # SW 版本号以 index.html 的 kg-app-ver 为唯一来源，避免三处手改漏一处
                data = data.replace(b"__APP_VER__", app_ver().encode())
            except Exception:
                return self._send(404, {"error": "not found"})
            return self._send(200, data, "application/javascript; charset=utf-8",
                              extra={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})
        if path.startswith("/static/"):
            fp = os.path.normpath(static_file(path[len("/static/"):]))
            if not (fp.startswith(os.path.normpath(STATIC))
                    or (HOT_STATIC and fp.startswith(os.path.normpath(HOT_STATIC)))):
                return self._send(403, {"error": "forbidden"})
            # 页面脚本/样式：内容随 ?v= 版本串变化 → 强缓存 30 天，版本升级即换 URL 必回源，
            # 日常访问零协商 RTT（此前 no-cache 每次都多付一个往返）
            if fp.endswith(".js") or fp.endswith(".css"):
                return self._file(fp, cache=True, max_age=2592000)
            return self._file(fp, cache=True, max_age=600)
        if path.startswith("/90-图片/"):
            rel = path[len("/90-图片/"):]
            fp = os.path.normpath(os.path.join(IMG_ROOT, rel))
            if not fp.startswith(IMG_ROOT):
                return self._send(403, {"error": "forbidden"})
            if not os.path.exists(fp):
                # ① 内置图片包（离线可用，发布版的主力路径）
                data = pack_image(rel)
                if data:
                    ct = mimetypes.guess_type(rel)[0] or "image/webp"
                    return self._send(200, data, ct,
                                      extra={"Cache-Control": "public, max-age=2592000"})
                # ② 内置包里没有 → 从电脑回源并落盘
                self._fetch_remote_image(rel, fp)
            if not os.path.exists(fp):
                # 仍拿不到 → 「图片暂缺」占位。**绝不能长缓存**：否则浏览器把占位图
                # 记 30 天，之后配好电脑地址也不会重取，表现就是「大量图片打不开」。
                return self._file(os.path.join(IMG_ROOT, "__missing__.webp"),
                                  cache=False, max_age=0)
            return self._file(fp, cache=True, max_age=2592000)  # 图片内容不变，长缓存省回源
        if path.startswith("/api/"):
            borrow()   # 本请求独占一条连接（多线程不再共用，杜绝 database is locked）
            try:
                return self.api(path, g)
            except Unauthorized:
                return self._send(401, {"error": "未登录或登录已失效，请重新登录"})
            except Exception as e:
                import traceback; traceback.print_exc()
                return self._send(500, {"error": str(e)})
            finally:
                unborrow()
        return self._send(404, {"error": "no route"})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(u.path)
        # 图片上传走原始字节（浏览器 fetch(body: file) 直传），不解析 JSON
        if path == "/api/upload":
            return self.api_upload(u.query)
        if path in ("/api/import/file", "/api/import/ocr"):
            return self.api_import_blob(path, u.query)

        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}
        if path in ("/ops/api/login", "/ops/api/logout"):
            return self.ops_post(path, payload)

        routes = {
            "/api/grade": self.api_grade,
            "/api/note": self.api_note,
            "/api/fav": self.api_fav,
            "/api/goal": self.api_goal,
            "/api/doubt": self.api_doubt,
            "/api/exam/submit": self.api_exam_submit,
            "/api/users/rename": self.api_users_rename,
            "/api/users/delete": self.api_users_delete,
            # v4：题目管理 / 解析多版本 / OCR / AI 解析导入
            "/api/manage/save": self.api_manage_save,
            "/api/manage/delete": self.api_manage_delete,
            "/api/analysis/save": self.api_analysis_save,
            "/api/analysis/delete": self.api_analysis_delete,
            "/api/analysis/primary": self.api_analysis_primary,
            "/api/ocr": self.api_ocr,
            "/api/ai/import": self.api_ai_import,
            # 账号：注册 / 登录 / 退出 / 改密码 / 老账号补设密码
            "/api/auth/register": self.api_auth_register,
            "/api/auth/login": self.api_auth_login,
            "/api/auth/logout": self.api_auth_logout,
            "/api/auth/guest": self.api_auth_guest,
            "/api/auth/upgrade": self.api_auth_upgrade,
            "/api/auth/password": self.api_auth_password,
            "/api/auth/claim": self.api_auth_claim,
            # v2：多设备进度 / 自定义模式
            "/api/device/hello": self.api_device_hello,
            "/api/progress/import": self.api_progress_import,
            "/api/progress/merge": self.api_progress_merge,
            "/api/trash/purge": self.api_trash_purge,
            "/api/modes/save": self.api_modes_save,
            "/api/modes/delete": self.api_modes_delete,
            # v2：GitHub 进度搬运（一台设备一个文件，写者隔离）
            "/api/github/config": self.api_github_config,
            "/api/github/test": self.api_github_test,
            "/api/github/pull": self.api_github_pull,
            # v2：题目导入（文件 / 图片 → 切题 → 入库）
            "/api/import/save": self.api_import_save,
            # v2：前端热更新 / 从电脑拉进度
            "/api/pc/base": self.api_pc_base,
            "/api/hot/pull": self.api_hot_pull,
            "/api/hot/reset": self.api_hot_reset,
            "/api/progress/pull_pc": self.api_progress_pull_pc,
        }
        fn = routes.get(path)
        if fn:
            borrow()   # 同上：注册/登录/游客等写操作各用各的连接
            try:
                return fn(payload)
            except Unauthorized:
                return self._send(401, {"error": "未登录或登录已失效，请重新登录"})
            except Exception as e:
                import traceback; traceback.print_exc()
                return self._send(500, {"error": str(e)})
            finally:
                unborrow()
        return self._send(404, {"error": "no route"})

    def do_OPTIONS(self):
        """CORS 预检：云端接口跨源调用时浏览器会先发 OPTIONS。"""
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---------- GET API ----------
    # ---------- 只读运营面板 ----------
    def _ops_sid(self, g):
        sid = g("sid") or self.headers.get("X-Ops-Sid") or ""
        if not sid:
            ck = self.headers.get("Cookie") or ""
            for part in ck.split(";"):
                k, _, v = part.strip().partition("=")
                if k == "kg_ops":
                    sid = v
        return sid

    def _ops_guard(self, g):
        """返回 True 表示已鉴权；否则已自行响应 401/429，调用方直接 return。"""
        if not ops_enabled():
            self._send(404, {"error": "no route"})
            return False
        if not ops_check(self._ops_sid(g)):
            self._send(401, {"error": "需要运营口令"})
            return False
        return True

    def ops_post(self, path, p):
        ip = self.client_address[0]
        if not ops_enabled():
            return self._send(404, {"error": "no route"})
        if path == "/ops/api/logout":
            ops_drop(self._ops_sid(lambda k, d="": (p.get(k) or d)))
            return self._send(200, {"ok": True}, extra={
                "Set-Cookie": "kg_ops=; Path=/ops; Max-Age=0; HttpOnly; SameSite=Strict"})
        # 登录
        if not _ops_rate_ok(ip):
            return self._send(429, {"error": "尝试过于频繁，请 10 分钟后再试"})
        got = (p.get("token") or "").strip()
        if not got or not secrets.compare_digest(got, OPS_TOKEN):
            _ops_fail(ip)
            time.sleep(0.4)          # 拖慢暴力猜解
            return self._send(401, {"error": "口令不正确"})
        sid = ops_issue()
        return self._send(200, {"ok": True}, extra={
            "Set-Cookie": "kg_ops=%s; Path=/ops; Max-Age=%d; HttpOnly; SameSite=Strict" % (sid, _OPS_TTL)})

    def ops_api(self, name, g):
        if not self._ops_guard(g):
            return
        borrow()          # 只读也要独立连接：不与主站请求抢同一条连接
        try:
            if name == "overview":
                return self._send(200, ops_overview(_int(g("days"), 30)))
            if name == "health":
                return self._send(200, ops_health())
            if name == "session":
                return self._send(200, {"ok": True, "scope": "正式账号" if _OPS_HIDE_ANON else "含游客"})
            return self._send(404, {"error": "no such ops api"})
        except Exception as e:
            import traceback; traceback.print_exc()
            return self._send(500, {"error": str(e)})
        finally:
            unborrow()

    def api(self, path, g):
        # v2：多设备进度（快照/差异/合并/垃圾箱）+ 自定义模式
        if path.startswith("/api/progress/") or path.startswith("/api/device/") \
                or path.startswith("/api/import/") \
                or path.startswith("/api/hot/") or path.startswith("/api/pc/") \
                or path.startswith("/api/github/") \
                or path == "/api/trash" or path == "/api/modes":
            return self.api_v2_get(path, g)

        # 平板同步
        if path == "/api/sync/info":
            return self.api_sync_info()
        if path == "/api/sync/bank":
            return self.api_sync_bank()
        if path == "/api/sync/state":
            return self.api_sync_state(g)
        # v4：题目管理列表 / 单题详情（含解析版本）
        if path == "/api/manage/list":
            return self.api_manage_list(g)
        if path == "/api/manage/get":
            return self.api_manage_get(g)
        # v4：给外部 agent 导出「还没有 AI 解析」的题目清单
        if path == "/api/ai/export":
            return self.api_ai_export(g)

        if path == "/api/bootstrap":
            mods = q_all("SELECT module, COUNT(*) n FROM qdb.questions GROUP BY module ORDER BY n DESC")
            cats = q_all("SELECT module, category, COUNT(*) n FROM qdb.questions GROUP BY module,category ORDER BY n DESC")
            total = q_one("SELECT COUNT(*) n FROM qdb.questions")["n"]
            return self._send(200, {"total": total, "modules": mods, "categories": cats, "today": today()})

        if path == "/api/stats":
            t = today(); uid = need_uid(g("token"))
            # 可选筛选（今日/总进度共用）：mode / module / region / year / from / to
            flt = dict(mode=(g("mode") or "").strip(), module=(g("module") or "").strip(),
                       region=(g("region") or "").strip(), year=(g("year") or "").strip(),
                       dfrom=(g("from") or "").strip(), dto=(g("to") or "").strip())
            learned = q_one("SELECT COUNT(*) n FROM srs WHERE user_id=? AND status!='new'", (uid,))["n"]
            total_q = q_total()
            due_new = max(0, total_q - learned)   # 没进度行的题都算新题，不必预铺行
            due_rev = q_one("SELECT COUNT(*) n FROM srs WHERE user_id=? AND status!='new' AND due<=?", (uid, t))["n"]
            studied_today = q_one("SELECT COUNT(DISTINCT qid) n FROM reviews WHERE user_id=? AND date(ts)=?", (uid, t))["n"]
            wrong_n = q_one("SELECT COUNT(*) n FROM srs WHERE user_id=? AND wrong>0", (uid,))["n"]
            fav_n = q_one("SELECT COUNT(*) n FROM favorites WHERE user_id=?", (uid,))["n"]
            fav_today = q_one("SELECT COUNT(*) n FROM favorites WHERE user_id=? AND date(added)=?", (uid, t))["n"]
            by_mod = q_all("""SELECT q.module m, COUNT(*) total,
                              SUM(CASE WHEN s.qid IS NOT NULL AND s.status!='new' THEN 1 ELSE 0 END) learned
                              FROM qdb.questions q LEFT JOIN srs s ON s.qid=q.qid AND s.user_id=?
                              GROUP BY q.module""", (uid,))
            due_by_mod = q_all("""SELECT q.module m, COUNT(*) n FROM srs s JOIN qdb.questions q ON q.qid=s.qid
                                  WHERE s.user_id=? AND s.status!='new' AND s.due<=? GROUP BY q.module""", (uid, t))
            mastery = q_all("SELECT interval FROM srs WHERE user_id=? AND status!='new'", (uid,))
            buckets = {"学习中": 0, "初记": 0, "短期": 0, "长期": 0, "稳固": 0}
            for r in mastery:
                buckets[sm2.mastery_bucket(r["interval"])] += 1
            return self._send(200, {
                "new": due_new, "due_review": due_rev, "learned": learned,
                "studied_today": studied_today, "by_module": by_mod,
                "due_by_module": due_by_mod, "mastery": buckets,
                "wrong": wrong_n, "fav": fav_n, "fav_today": fav_today,
                "total": total_q, "today_date": t, "filter": flt,
                # v2：今日 / 总进度 6 指标（已学习 / 错题 / 收藏 / 准度 / 单题均耗时 / 总时长）
                "today": review_stat(uid, day=t, **flt),
                "sum": review_stat(uid, **flt),
            })
        if path == "/api/next":
            mode = g("mode", "mix")
            size = max(1, min(60, _int(g("size"), 10)))
            uid = need_uid(g("token"))
            # 自定义模式：mode_id 指向 modes 表，其 filters 覆盖 URL 上的同名维度
            filters, mode_name = {}, ""
            mid = (g("mode_id") or "").strip()
            if mid:
                try:
                    mr = q_one("SELECT * FROM modes WHERE id=?", (int(mid),))
                except (TypeError, ValueError):
                    mr = None
                if mr:
                    mode_name = mr["name"]
                    try:
                        filters = json.loads(mr["filters"] or "{}")
                    except ValueError:
                        filters = {}
                    mode = "custom"

            def _f(k):
                v = filters.get(k)
                return str(v).strip() if v not in (None, "") else (g(k) or "").strip()

            cond, args = build_where(_f("module"), _f("category"), _f("kadian"))
            if _f("region"):
                cond += " AND q.region=?"; args.append(_f("region"))
            if _f("year"):
                cond += " AND q.year=?"; args.append(_f("year"))
            if _f("year_from"):
                cond += " AND q.year>=?"; args.append(_f("year_from"))
            if _f("year_to"):
                cond += " AND q.year<=?"; args.append(_f("year_to"))
            if _f("paper"):
                cond += " AND q.paper=?"; args.append(_f("paper"))
            if _f("origin"):
                cond += " AND q.origin=?"; args.append(_f("origin"))
            if _f("source"):
                cond += " AND q.source=?"; args.append(_f("source"))
            ref = g("ref")
            # 跨次去重：exclude（近期已练过的 qid）只用于「新题」分支，
            # 绝不能用于复习/错题/收藏——那些队列里的题本来就是做过的，一排除就全空了。
            excl = g("exclude", "")
            excl_ids = [x for x in excl.split(",") if re.fullmatch(r"\d+", x.strip())][:500] if excl else []
            ea = args + excl_ids
            J = "FROM qdb.questions q LEFT JOIN srs s ON s.qid=q.qid AND s.user_id=?"
            NEW = "(s.qid IS NULL OR s.status='new')"
            excl_clause = (" AND q.qid NOT IN (%s)" % ",".join("?" * len(excl_ids))) if excl_ids else ""
            if mode == "ids":
                ids = [int(x) for x in g("ids", "").split(",") if re.fullmatch(r"\d+", x.strip())][:200]
                if not ids:
                    rows = []
                else:
                    ph = ",".join("?" * len(ids))
                    rows = q_all("SELECT * FROM qdb.questions WHERE id IN (%s)" % ph, ids)
                    order = {int(x): i for i, x in enumerate(ids)}
                    rows.sort(key=lambda r: order.get(r["id"], 9999))
            elif mode == "material":
                rows = q_all("SELECT * FROM qdb.questions WHERE material_ref=? ORDER BY id LIMIT ?", (ref, size))
            elif mode == "fav":
                rows = q_all("SELECT q.* %s WHERE q.qid IN (SELECT qid FROM favorites WHERE user_id=?)%s "
                             "ORDER BY RANDOM() LIMIT ?" % (J, cond), (uid, uid, *args, size))
            elif mode == "ebbinghaus":
                # 艾宾浩斯默认池 = 到期复习 ∪ 错题 ∪ 收藏（需求方口径）
                rows = q_all("SELECT * FROM qdb.questions q WHERE q.qid IN ("
                             "SELECT qid FROM srs WHERE user_id=? AND status!='new' AND due<=? "
                             "UNION SELECT qid FROM srs WHERE user_id=? AND wrong>0 "
                             "UNION SELECT qid FROM favorites WHERE user_id=?)%s "
                             "ORDER BY RANDOM() LIMIT ?" % cond,
                             (uid, today(), uid, uid, *args, size))
            elif mode == "paper":
                # 真题 / 模考：整卷按题号顺序取（限时与交卷由前端负责）
                rows = q_all("SELECT * %s WHERE 1=1%s ORDER BY q.id LIMIT ?" % (J, cond), (uid, *args, size))
            elif mode == "wrongredo":
                rows = q_all("SELECT q.* %s WHERE s.wrong>0 AND IFNULL(s.wb_status,'active')='active'%s "
                             "ORDER BY RANDOM() LIMIT ?" % (J, cond), (uid, *args, size))
            elif mode == "wrong":
                rows = q_all("SELECT q.* %s WHERE s.wrong>0%s ORDER BY s.wrong DESC, s.ease ASC LIMIT ?"
                             % (J, cond), (uid, *args, size))
            elif mode == "review":
                rows = q_all("SELECT q.* %s WHERE s.status!='new' AND s.due<=?%s "
                             "ORDER BY s.due ASC, s.ease ASC LIMIT ?" % (J, cond),
                             (uid, today(), *args, size))
            elif mode == "mix":
                # 重复练习题优先：答错 > 遗忘(lapses) > 到期复习；新题仅作补充且排除近期已练过
                rows = q_all("SELECT q.* %s WHERE 1=1%s AND (s.wrong>0 OR s.lapses>0 OR "
                             "(s.status!='new' AND s.due<=?)) "
                             "ORDER BY (CASE WHEN s.wrong>0 THEN 0 WHEN s.lapses>0 THEN 1 ELSE 2 END), "
                             "s.due ASC, RANDOM() LIMIT ?" % (J, cond), (uid, *args, today(), size))
                if len(rows) < size:
                    rows += q_all("SELECT q.* %s WHERE 1=1%s AND %s%s ORDER BY RANDOM() LIMIT ?"
                                  % (J, cond, NEW, excl_clause), (uid, *ea, size - len(rows)))
            else:  # new / study / exam / custom
                rows = q_all("SELECT q.* %s WHERE %s%s%s ORDER BY RANDOM() LIMIT ?"
                             % (J, NEW, cond, excl_clause), (uid, *ea, size))
            if rows:
                ensure_srs_rows(uid, [r["qid"] for r in rows])   # 抽到的题补齐进度行（一次事务）
            return self._send(200, {"mode": mode, "mode_name": mode_name, "count": len(rows),
                                    "cards": [clean_card(r, reveal=False) for r in rows]})
        if path == "/api/papers":
            # 真题 / 模考选卷用；按题量降序
            return self._send(200, {"rows": q_all(
                "SELECT paper, COUNT(*) n, MIN(year) y, MIN(region) r, MIN(module) m "
                "FROM qdb.questions WHERE paper!='' GROUP BY paper ORDER BY n DESC LIMIT ?",
                (max(1, min(1000, _int(g("size"), 300))),))})
        if path == "/api/question":
            uid = need_uid(g("token"))
            r = q_one("SELECT * FROM qdb.questions WHERE id=?", (_int(g("id"), 0),))
            if not r:
                return self._send(404, {"error": "no such question"})
            srs = q_one("SELECT * FROM srs WHERE qid=? AND user_id=?", (r["qid"], uid))
            if not srs:   # 按需生成：直接看某题也补一条空白进度，详情页/收藏才能正常标状态
                ensure_srs_rows(uid, [r["qid"]])
                srs = q_one("SELECT * FROM srs WHERE qid=? AND user_id=?", (r["qid"], uid))
            return self._send(200, {"card": clean_card(r, reveal=True, uid=uid), "srs": srs})

        if path == "/api/browse":
            page = max(1, _int(g("page"), 1)); size = max(1, min(100, _int(g("size"), 25)))
            uid = need_uid(g("token"))
            cond, args = build_where(g("module"), g("category"), g("kadian"))
            region = g("region"); year = g("year"); kw = g("q")
            only = g("only")  # wrong | fav | mastered
            a2, b2 = list(args), list(args)
            if only == "wrong":
                cond += " AND s.wrong>0 AND IFNULL(s.wb_status,'active')='active'"
            elif only == "mastered":
                cond += " AND s.wrong>0 AND s.wb_status='cleared'"
            elif only == "fav":
                cond += " AND q.qid IN (SELECT qid FROM favorites WHERE user_id=?)"
                a2.append(uid); b2.append(uid)
            if region:
                cond += " AND q.region=?"; a2.append(region); b2.append(region)
            if year:
                cond += " AND q.year=?"; a2.append(year); b2.append(year)
            if kw:
                cond += " AND (q.stem LIKE ? OR q.kadian LIKE ?)"; a2 += ["%" + kw + "%"] * 2; b2 += ["%" + kw + "%"] * 2
            # LEFT JOIN：没进度行的题也列出（空白进度 = 新题），不再依赖预铺行
            total = q_one(f"""SELECT COUNT(*) n FROM qdb.questions q LEFT JOIN srs s ON s.qid=q.qid AND s.user_id=?
                              WHERE 1=1{cond}""", (uid, *b2))["n"]
            rows = q_all(f"""SELECT q.id,q.qid,q.module,q.category,q.kadian,q.region,q.year,q.answer,q.has_image,q.ask_model,
                            IFNULL(s.status,'new') status,s.due,s.interval,
                            IFNULL(s.correct,0) correct,IFNULL(s.wrong,0) wrong,
                            IFNULL(s.wb_status,'active') wb_status,
                            CASE WHEN f.qid IS NOT NULL THEN 1 ELSE 0 END fav
                            FROM qdb.questions q
                            LEFT JOIN srs s ON s.qid=q.qid AND s.user_id=?
                            LEFT JOIN favorites f ON f.qid=q.qid AND f.user_id=?
                            WHERE 1=1{cond}
                            ORDER BY q.module,q.category,q.year DESC LIMIT ? OFFSET ?""",
                         (uid, uid, *a2, size, (page - 1) * size))
            return self._send(200, {"total": total, "page": page, "size": size, "rows": rows})

        if path == "/api/kadian":
            cond, args = build_where(g("module"), g("category"), "")
            rows = q_all(f"""SELECT q.kadian kd, q.module m, q.category c, COUNT(*) n,
                            MIN(q.mother) mother
                            FROM qdb.questions q WHERE 1=1{cond}
                            GROUP BY q.kadian ORDER BY n DESC LIMIT ?""", (*args, _int(g("size"), 500)))
            return self._send(200, {"rows": rows})

        if path == "/api/facets":
            return self._send(200, {
                "regions": [r["region"] for r in q_all("SELECT DISTINCT region FROM qdb.questions WHERE region!='' ORDER BY region")],
                "years": [r["year"] for r in q_all("SELECT DISTINCT year FROM qdb.questions WHERE year!='' ORDER BY year DESC")],
            })

        if path == "/api/favs":
            uid = need_uid(g("token"))
            ids = [r["qid"] for r in q_all("SELECT qid FROM favorites WHERE user_id=?", (uid,))]
            return self._send(200, {"ids": ids})

        if path == "/api/heatmap":
            days = max(30, min(365, _int(g("days"), 120)))
            uid = need_uid(g("token"))
            # 必须是**连续** N 天：只回有记录的日子的话，前端画出来是稀疏方块，
            # 没有时间轴、也标不出日期（手机上完全看不出哪天是哪天）。
            rows = q_all("""SELECT date(ts) d, COUNT(*) n FROM reviews WHERE user_id=?
                            GROUP BY date(ts)""", (uid,))
            got = {r["d"]: r["n"] for r in rows}
            # ⚠ 变量名不能叫 today：那会让整个 api() 里的 today 变成局部变量，
            # 上面 /api/bootstrap 的 today() 调用直接 UnboundLocalError（实测 500）。
            _t0 = datetime.date.today()
            out = []
            for back in range(days - 1, -1, -1):
                d = (_t0 - datetime.timedelta(days=back)).isoformat()
                out.append({"d": d, "n": got.get(d, 0)})
            return self._send(200, {"days": out})

        if path == "/api/streak":
            uid = need_uid(g("token"))
            dates = [r["d"] for r in q_all("""SELECT DISTINCT date(ts) d FROM reviews
                                              WHERE user_id=? ORDER BY d DESC""", (uid,))]
            dset = set(dates)
            cur = 0
            probe = datetime.date.today()
            # 今天没学也不断签：从昨天开始数
            if probe.isoformat() not in dset and dates:
                probe = probe - datetime.timedelta(days=1)
            while probe.isoformat() in dset:
                cur += 1
                probe -= datetime.timedelta(days=1)
            # best streak
            best = 0; run = 0; prev = None
            for d in sorted(dset):
                dt = datetime.date.fromisoformat(d)
                if prev and (dt - prev).days == 1:
                    run += 1
                else:
                    run = 1
                best = max(best, run); prev = dt
            goal = int(get_setting("daily_goal", "20") or 20)
            today_n = q_one("SELECT COUNT(DISTINCT qid) n FROM reviews WHERE user_id=? AND date(ts)=?",
                            (uid, today()))["n"]
            return self._send(200, {"current": cur, "best": best, "goal": goal, "today": today_n})

        if path == "/api/accuracy":
            uid = need_uid(g("token"))
            def agg(col):
                return q_all(f"""SELECT q.{col} k, COUNT(*) n, SUM(s.correct) c, SUM(s.wrong) w
                                FROM qdb.questions q JOIN srs s ON s.qid=q.qid AND s.user_id=?
                                WHERE s.status!='new' GROUP BY q.{col} HAVING n>=1 ORDER BY n DESC LIMIT 40""", (uid,))
            return self._send(200, {
                "module": agg("module"), "category": agg("category"),
                "region": agg("region"), "year": agg("year"),
            })

        if path == "/api/weak":
            uid = need_uid(g("token"))
            rows = q_all("""SELECT q.kadian kd, q.module m, q.category cat, COUNT(*) seen,
                            SUM(s.correct) c, SUM(s.wrong) w, SUM(s.lapses) lp, MIN(s.ease) ease
                            FROM qdb.questions q JOIN srs s ON s.qid=q.qid AND s.user_id=?
                            WHERE s.status!='new' GROUP BY q.kadian
                            HAVING seen>=1 AND (w>0 OR lp>0)
                            ORDER BY (CAST(w AS REAL)+lp)/seen DESC, ease ASC LIMIT 30""", (uid,))
            for r in rows:
                tot = (r["c"] or 0) + (r["w"] or 0)
                r["acc"] = round((r["c"] or 0) / tot * 100, 1) if tot else 0
            return self._send(200, {"rows": rows})

        if path == "/api/materials":
            size = max(1, min(100, _int(g("size"), 50)))
            rows = q_all("""SELECT g.ref, g.n, q.id rep_id, q.material, q.kadian
                            FROM (SELECT material_ref ref, COUNT(*) n, MIN(id) rep
                                  FROM qdb.questions WHERE module='资料分析' AND material_ref!=''
                                  GROUP BY material_ref HAVING n>=2) g
                            JOIN qdb.questions q ON q.id=g.rep
                            ORDER BY g.n DESC LIMIT ?""", (size,))
            out = []
            for r in rows:
                # 先剥离疑点/解析块，避免材料组列表页剧透答案
                snippet = re.sub(r"<[^>]+>", " ", strip_leak_blocks(r["material"] or ""))
                snippet = re.sub(r"\s+", " ", snippet).strip()[:70]
                out.append({"ref": r["ref"], "n": r["n"], "rep_id": r["rep_id"], "snippet": snippet})
            return self._send(200, {"rows": out})

        if path == "/api/doubts":
            page = max(1, _int(g("page"), 1)); size = max(1, min(50, _int(g("size"), 20)))
            only = g("only")  # pending
            cond = "q.doubt!=''"; args = []
            if only == "pending":
                cond += " AND (ds.status IS NULL OR ds.status='')"
            total = q_one(f"""SELECT COUNT(*) n FROM qdb.questions q LEFT JOIN doubt_status ds ON ds.qid=q.qid
                             WHERE {cond}""", args)["n"]
            rows = q_all(f"""SELECT q.id,q.qid,q.module,q.category,q.kadian,q.region,q.year,q.doubt,
                            ds.status ds_status, ds.note ds_note
                            FROM qdb.questions q LEFT JOIN doubt_status ds ON ds.qid=q.qid
                            WHERE {cond} ORDER BY q.module,q.category LIMIT ? OFFSET ?""",
                         args + [size, (page - 1) * size])
            return self._send(200, {"total": total, "page": page, "size": size, "rows": rows})

        if path == "/api/exam/history":
            uid = need_uid(g("token"))
            rows = q_all("SELECT * FROM exam_history WHERE user_id=? ORDER BY id DESC LIMIT 30", (uid,))
            return self._send(200, {"rows": rows})

        # ---------- 账号 ----------
        if path == "/api/users":
            # 仅返回「当前登录者自己」的信息；不再列出全部账号，避免泄露他人昵称
            uid = need_uid(g("token"))
            u = q_one("SELECT id,name,username,anon,created FROM users WHERE id=?", (uid,))
            return self._send(200, {"users": [u] if u else [], "me": u, "max": 0})
        if path == "/api/auth/me":
            if SINGLE_USER:
                return self._send(200, {"ok": True, "user": {
                    "id": DEFAULT_UID, "name": "本机", "username": "本机", "anon": 0}})
            uid = auth_uid(g("token"))
            if not uid:
                return self._send(200, {"ok": False})
            u = q_one("SELECT id,name,username,anon FROM users WHERE id=?", (uid,))
            return self._send(200, {"ok": True, "user": u})

        # ---------- 功能1：错题本统计 ----------
        if path == "/api/wrongbook/stats":
            uid = need_uid(g("token"))
            total = q_one("SELECT COUNT(*) n FROM srs WHERE user_id=? AND wrong>0", (uid,))["n"]
            mastered = q_one("""SELECT COUNT(*) n FROM srs WHERE user_id=? AND wrong>0
                                AND wb_status='cleared'""", (uid,))["n"]
            return self._send(200, {"total": total, "mastered": mastered, "pending": total - mastered})

        # ---------- 功能4：题干关键词搜题 ----------
        if path == "/api/search":
            uid = need_uid(g("token"))
            kw = (g("q") or "").strip()
            size = max(1, min(60, _int(g("size"), 30)))
            if not kw:
                return self._send(200, {"total": 0, "rows": []})
            cond, args = build_where(g("module"), g("category"), "")
            like, pre = "%" + kw + "%", kw + "%"
            total = q_one(f"""SELECT COUNT(*) n FROM qdb.questions q LEFT JOIN srs s ON s.qid=q.qid AND s.user_id=?
                              WHERE (q.stem LIKE ? OR q.kadian LIKE ?){cond}""",
                          (uid, like, like, *args))["n"]
            rows = q_all(f"""SELECT q.id,q.qid,q.module,q.category,q.kadian,q.region,q.year,q.stem,
                                    q.answer,q.ask_model,s.wrong,IFNULL(s.status,'new') status,
                                    (SELECT 1 FROM favorites f WHERE f.qid=q.qid AND f.user_id=?) fav
                             FROM qdb.questions q LEFT JOIN srs s ON s.qid=q.qid AND s.user_id=?
                             WHERE (q.stem LIKE ? OR q.kadian LIKE ?){cond}
                             ORDER BY (CASE WHEN q.stem LIKE ? THEN 0 ELSE 1 END), q.id LIMIT ?""",
                         (uid, uid, like, like, *args, pre, size))
            out = []
            for r in rows:
                d = {k: r[k] for k in ("id", "qid", "module", "category", "kadian",
                                       "region", "year", "answer", "wrong", "status", "fav")}
                d["snippet"] = plain_text(r["stem"], 20)      # 题干前 20 字摘要
                out.append(d)
            return self._send(200, {"total": total, "rows": out})

        # ---------- 功能5：Markdown 导出 ----------
        if path == "/api/export/wrongbook":
            uid = need_uid(g("token"))
            rows = q_all("""SELECT q.id,q.qid,q.module,q.category,q.kadian,q.stem,q.options,q.answer,
                                   q.analysis,q.reasoning,q.fastest,q.pitfalls,
                                   s.wrong,s.correct,s.last_choice,s.wb_status
                            FROM qdb.questions q JOIN srs s ON s.qid=q.qid AND s.user_id=?
                            WHERE s.wrong>0 ORDER BY q.module, s.wrong DESC, q.id""", (uid,))
            bymod = {}
            for r in rows:
                bymod.setdefault(r["module"] or "未分类", []).append(r)
            L = [f"# 错题本 · {today()}", "",
                 f"> 共 {len(rows)} 题 · 待重练 {sum(1 for r in rows if (r['wb_status'] or 'active') != 'cleared')} "
                 f"· 已掌握 {sum(1 for r in rows if r['wb_status'] == 'cleared')}", ""]
            for mod, items in bymod.items():
                L.append(f"## {mod}（{len(items)} 题）")
                for i, r in enumerate(items, 1):
                    L.append(f"\n### {i}. {plain_text(r['kadian'], 40) or '未命名考点'}")
                    L.append(f"- **题干**：{plain_text(r['stem'], 300)}")
                    try:
                        opts = json.loads(r["options"] or "[]")
                    except Exception:
                        opts = []
                    if opts:
                        L.append("- **选项**：" + " / ".join(
                            f"{o.get('key','')}. {plain_text(o.get('html') or o.get('label',''), 60)}" for o in opts))
                    L.append(f"- **你的答案**：{r['last_choice'] or '—'}")
                    L.append(f"- **正确答案**：{r['answer'] or '—'}")
                    L.append(f"- **错误次数**：{r['wrong'] or 0}　**答对次数**：{r['correct'] or 0}")
                    L.append(f"- **状态**：{'✅ 已掌握（已移出待重练）' if r['wb_status']=='cleared' else '🔁 待重练'}")
                    if r["analysis"]:
                        L.append(f"- **官方解析**：{plain_text(r['analysis'], 500)}")
                    elif r["reasoning"]:
                        L.append(f"- **推理链**：{plain_text(r['reasoning'], 500)}")
                    if r["pitfalls"]:
                        L.append(f"- **易错点**：{plain_text(r['pitfalls'], 300)}")
                    L.append(f"- [查看详情](#/detail?id={r['id']})")
            return self._send(200, {"filename": f"错题本_{today().replace('-','')}.md",
                                    "count": len(rows), "text": "\n".join(L) + "\n"})

        if path == "/api/export/notes":
            uid = need_uid(g("token"))
            rows = q_all("""SELECT q.id,q.qid,q.module,q.kadian,q.stem,n.text,n.updated
                            FROM notes n JOIN qdb.questions q ON q.qid=n.qid
                            WHERE n.user_id=? AND TRIM(IFNULL(n.text,''))!=''
                            ORDER BY q.module, n.updated DESC""", (uid,))
            bymod = {}
            for r in rows:
                bymod.setdefault(r["module"] or "未分类", []).append(r)
            L = [f"# 我的笔记 · {today()}", "", f"> 共 {len(rows)} 条笔记", ""]
            for mod, items in bymod.items():
                L.append(f"## {mod}（{len(items)} 条）")
                for i, r in enumerate(items, 1):
                    L.append(f"\n### {i}. {plain_text(r['kadian'], 40) or '未命名考点'}")
                    L.append(f"- **题干摘要**：{plain_text(r['stem'], 80)}")
                    L.append(f"- **更新时间**：{r['updated'] or '—'}")
                    L.append(f"\n{r['text']}\n")
            return self._send(200, {"filename": f"我的笔记_{today().replace('-','')}.md",
                                    "count": len(rows), "text": "\n".join(L) + "\n"})

        return self._send(404, {"error": "no api"})

    # ---------- POST API ----------
    def _apply_grade(self, eqid, grade, uid=DEFAULT_UID, timeout=0, choice=None, elapsed=0, mode=""):
        """写入一次评分。含错题本状态机：连续 2 次自评「一般/熟悉」自动移出错题本。"""
        st = q_one("SELECT * FROM srs WHERE qid=? AND user_id=?", (eqid, uid))
        if not st:
            return None
        before = st["interval"]
        new = sm2.grade_state(st, grade)
        correct = 1 if grade >= 3 else 0
        wrong_now = (st["wrong"] or 0) + (0 if correct else 1)
        streak = st["wb_streak"] or 0
        wb = st["wb_status"] or "active"
        if wrong_now > 0:                      # 只有错过题的题才在错题本里
            if correct and grade >= 4:         # 一般(4) / 熟悉(5)
                streak += 1
                if streak >= 2:
                    wb = "cleared"             # 连续两次掌握 → 移出错题本
            else:
                streak = 0
                wb = "active"                  # 又答错/遗忘 → 回到待重练
        db().execute("""UPDATE srs SET status=?,ease=?,interval=?,repetitions=?,lapses=?,due=?,
                        last_review=?, correct=correct+?, wrong=wrong+?, wb_status=?, wb_streak=?,
                        last_choice=COALESCE(?,last_choice)
                        WHERE qid=? AND user_id=?""",
                     (new["status"], new["ease"], new["interval"], new["repetitions"], new["lapses"],
                      new["due"], now(), correct, 0 if correct else 1, wb, streak, choice, eqid, uid))
        db().execute("""INSERT INTO reviews(qid,user_id,grade,ts,interval_before,interval_after,ease,timeout,elapsed_ms,mode)
                        VALUES(?,?,?,?,?,?,?,?,?,?)""",
                     (eqid, uid, grade, now(), before, new["interval"], new["ease"],
                      1 if timeout else 0, int(elapsed or 0), (mode or "")[:40]))
        return new

    def api_grade(self, p):
        try:
            qid_int = int(p.get("id")); grade = int(p.get("grade"))
        except Exception:
            return self._send(400, {"error": "id/grade required"})
        uid = need_uid(p.get("token"))
        timeout = 1 if p.get("timeout") else 0
        choice = (p.get("choice") or "").strip()[:4] or None
        try:
            elapsed = max(0, min(3600000, int(p.get("elapsed") or 0)))   # 单题毫秒，1h 封顶
        except (TypeError, ValueError):
            elapsed = 0
        mode = (p.get("mode") or "").strip()[:40]
        eqid = resolve_qid(qid_int)
        if not eqid:
            return self._send(404, {"error": "no such question"})
        st = q_one("SELECT * FROM srs WHERE qid=? AND user_id=?", (eqid, uid))
        if not st:   # 按需生成：极端情况下（旧缓存页面、外部写入）也能正常评分
            ensure_srs_rows(uid, [eqid])
            st = q_one("SELECT * FROM srs WHERE qid=? AND user_id=?", (eqid, uid))
        with _LOCK:
            new = self._apply_grade(eqid, grade, uid, timeout, choice, elapsed, mode)
            db().commit()
        return self._send(200, {"ok": True, "eqid": eqid, **(new or {})})

    # ---------- v2：多设备进度 + 自定义模式 ----------
    # 每台设备各自持有一份 users.db（本机=唯一真相源）；GitHub 只承载"每台设备自己那份"进度文件，
    # 所以 git 层永不冲突。合并由用户在设置页手动触发，绝不自动覆盖 —— 详见 progress_sync 模块头注。
    def api_v2_get(self, path, g):
        # 设备级接口（device / modes / peers / trash）不需要 token；涉及某账号进度的分支各自解析
        if path == "/api/device/info":
            d = progress_sync.get_device(db(), now(), platform=sys.platform)
            return self._send(200, {"device": d, "peers": progress_sync.list_peers(db()),
                                    "trash": progress_sync.trash_count(db())})
        if path == "/api/progress/export":
            uid = need_uid(g("token"))
            d = progress_sync.get_device(db(), now(), platform=sys.platform)
            snap = progress_sync.export_snapshot(db(), uid, d,
                                                 modes=progress_sync.modes_list(db()), now=now())
            return self._send(200, {"snapshot": snap, "rows": len(snap["srs"])})
        if path == "/api/progress/peers":
            return self._send(200, {"peers": progress_sync.list_peers(db())})
        if path == "/api/progress/diff":
            uid = need_uid(g("token"))
            dev = (g("peer") or "").strip()
            if not dev:
                return self._send(400, {"error": "peer required"})
            return self._send(200, progress_sync.diff(
                db(), uid, dev, limit=max(1, min(5000, _int(g("limit"), 2000)))))
        if path == "/api/trash":
            return self._send(200, {"count": progress_sync.trash_count(db()),
                                    "rows": progress_sync.trash_list(
                                        db(), max(1, min(1000, _int(g("limit"), 200))))})
        if path == "/api/github/config":
            return self._send(200, github_sync.public_config(db()))
        if path == "/api/github/list":
            d = progress_sync.get_device(db(), now(), platform=sys.platform)
            try:
                return self._send(200, github_sync.list_remote(github_sync.get_config(db()), d["id"]))
            except Exception as e:
                return self._send(200, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
        if path == "/api/pc/info":
            return self._send(200, {"base": pc_base(), "default": DEFAULT_PC_BASE})
        if path == "/api/hot/info":
            # hot 只在**真的有覆盖文件**时为真：目录存在但空（比如刚回退过）不算，
            # 否则设置页会显示「热更（已覆盖）」，与实际生效的内置版不符。
            ov = [f for f in ("index.html", "app.js", "style.css", "sw.js")
                  if HOT_STATIC and os.path.isfile(os.path.join(HOT_STATIC, f))]
            return self._send(200, {
                "hot": bool(ov), "dir": HOT_STATIC, "static": STATIC,
                "files": ov, "ver": app_ver(),
            })
        if path == "/api/progress/export_lan":
            # 局域网 / 回环免 token 导出（平板「从电脑拉进度」用）；跨网段拒绝
            if not self._is_private():
                return self._send(403, {"error": "仅限局域网"})
            uid = (g("uid") or "").strip() or DEFAULT_UID
            d = progress_sync.get_device(db(), now(), platform=sys.platform)
            snap = progress_sync.export_snapshot(db(), uid, d, modes=progress_sync.modes_list(db()), now=now())
            return self._send(200, {"snapshot": snap, "rows": len(snap["srs"]), "uid": uid})

        if path == "/api/import/mine":
            return self.api_import_mine(g)
        if path == "/api/modes":
            return self._send(200, {"rows": progress_sync.modes_list(db())})
        return self._send(404, {"error": "no route"})

    def api_device_hello(self, p):
        """登记/取回本机设备身份（客户端首次启动调一次，之后随 users.db 走）。"""
        platform = str(p.get("platform") or sys.platform)[:32]
        name = (p.get("name") or "").strip()[:40] or None
        d = progress_sync.get_device(db(), now(), name, platform)
        return self._send(200, {"device": d})

    def api_progress_import(self, p):
        """导入别台设备的进度快照（只存为对端缓存，不动本机进度）。"""
        try:
            r = progress_sync.import_peer(db(), p.get("snapshot"), now())
        except (ValueError, TypeError) as e:
            return self._send(400, {"error": str(e)})
        return self._send(200, dict(ok=True, peers=progress_sync.list_peers(db()), **r))

    def api_progress_merge(self, p):
        """按用户取舍写回本机。decisions=[{qid,action:'local'|'peer'}]；旧值进垃圾箱。"""
        uid = need_uid(p.get("token"))
        dev = str(p.get("peer") or "").strip()
        if not dev:
            return self._send(400, {"error": "peer required"})
        decisions = p.get("decisions")
        if not isinstance(decisions, list):
            return self._send(400, {"error": "decisions must be list"})
        r = progress_sync.merge_apply(db(), uid, dev, decisions[:5000], now())
        return self._send(200, dict(ok=True, diff=progress_sync.diff(db(), uid, dev)["counts"], **r))

    def api_trash_purge(self, p):
        """清进度垃圾箱：给 ids 按条清，不给则全清。"""
        ids = p.get("ids")
        if ids is not None and not isinstance(ids, list):
            return self._send(400, {"error": "ids must be list"})
        n = progress_sync.trash_purge(db(), ids)
        return self._send(200, {"ok": True, "purged": n,
                                "count": progress_sync.trash_count(db())})

    def api_modes_save(self, p):
        try:
            row = progress_sync.modes_save(db(), p.get("name"), p.get("filters") or {}, now())
        except (ValueError, TypeError) as e:
            return self._send(400, {"error": str(e)})
        return self._send(200, {"ok": True, "mode": row, "rows": progress_sync.modes_list(db())})

    def api_modes_delete(self, p):
        try:
            n = progress_sync.modes_delete(db(), p.get("id"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "id required"})
        return self._send(200, {"ok": True, "deleted": n, "rows": progress_sync.modes_list(db())})
    # ---------- v2：GitHub 进度搬运 ----------
    def api_github_config(self, p):
        github_sync.save_config(db(), p or {})
        return self._send(200, {"ok": True, "config": github_sync.public_config(db())})

    def api_github_test(self, p):
        """探活：校验 token / 仓 / 写权限。读公开仓时 token 可留空。"""
        try:
            return self._send(200, github_sync.whoami(github_sync.get_config(db())))
        except Exception as e:
            return self._send(200, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})

    def api_github_pull(self, p):
        """拉别台设备的进度 → 存成对端缓存。不自动合并，合并仍需用户在设置页手动点。"""
        cfg = github_sync.get_config(db())
        d = progress_sync.get_device(db(), now(), platform=sys.platform)
        try:
            lst = github_sync.list_remote(cfg, d["id"])
        except Exception as e:
            return self._send(200, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
        if not lst.get("ok"):
            return self._send(200, lst)
        out = {"ok": True, "pulled": [], "errors": []}
        for it in lst.get("files") or []:
            try:
                r = progress_sync.import_peer(db(), github_sync.fetch_snapshot(cfg, it), now())
                out["pulled"].append({"device_id": r["device_id"], "rows": r["rows"]})
            except Exception as e:
                out["errors"].append({"name": it.get("name"), "error": "%s: %s" % (type(e).__name__, e)})
        out["peers"] = progress_sync.list_peers(db())
        return self._send(200, out)


    # ---------- v2：前端热更新 / 从电脑拉进度 ----------
    def api_pc_base(self, p):
        """设置「电脑地址」：平板填一次，前端热更 / 进度拉取 / 图片回源都用它。"""
        base = (p.get("base") or "").strip().rstrip("/")
        if base and not base.startswith("http"):
            return self._send(400, {"error": "必须以 http:// 开头"})
        conn = db()
        with conn:
            conn.execute("INSERT INTO settings(key,value) VALUES('pc_base',?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (base,))
        return self._send(200, {"ok": True, "base": pc_base(), "default": DEFAULT_PC_BASE,
                                "custom": bool(base)})

    def api_hot_pull(self, p):
        """从电脑拉最新前端到热更目录：只搬 4 个静态文件，不碰 APK、不重装。

        base 形如 http://192.168.41.158:8300（PC 上同一个 server 的地址）。
        """
        base = (p.get("base") or "").strip().rstrip("/") or pc_base()
        if not base.startswith("http"):
            return self._send(400, {"error": "base 必须形如 http://192.168.1.10:8300"})
        if not HOT_STATIC:
            return self._send(200, {"ok": False, "error": "本机没有热更目录（KG_HOT 未设置，需新版 APK）"})
        try:
            os.makedirs(HOT_STATIC, exist_ok=True)
        except OSError as e:
            return self._send(200, {"ok": False, "error": "热更目录不可写：%s" % e})
        got = {}
        for rel, url in (("index.html", "/"), ("app.js", "/static/app.js"),
                         ("style.css", "/static/style.css"), ("sw.js", "/sw.js")):
            try:
                with urllib.request.urlopen(base + url, timeout=20) as r:
                    data = r.read()
                with open(os.path.join(HOT_STATIC, rel), "wb") as f:
                    f.write(data)
                got[rel] = len(data)
            except Exception as e:
                return self._send(200, {"ok": False, "files": got,
                                        "error": "拉 %s 失败：%s" % (rel, e)})
        return self._send(200, {"ok": True, "files": got, "dir": HOT_STATIC, "ver": app_ver()})

    def api_hot_reset(self, p):
        """回退到 APK 内置前端：删掉热更目录里的文件即回落。"""
        if not HOT_STATIC or not os.path.isdir(HOT_STATIC):
            return self._send(200, {"ok": True, "removed": False})
        for fn in ("index.html", "app.js", "style.css", "sw.js"):
            fp = os.path.join(HOT_STATIC, fn)
            if os.path.isfile(fp):
                try:
                    os.remove(fp)
                except OSError:
                    pass
        return self._send(200, {"ok": True, "removed": True, "ver": app_ver()})

    def api_progress_pull_pc(self, p):
        """从电脑（局域网）拉一份进度快照，存为对端缓存 —— 之后照常手动合并。"""
        base = (p.get("base") or "").strip().rstrip("/") or pc_base()
        if not base.startswith("http"):
            return self._send(400, {"error": "base 必须形如 http://192.168.1.10:8300"})
        try:
            with urllib.request.urlopen(base + "/api/progress/export_lan", timeout=30) as r:
                j = json.loads(r.read().decode("utf-8") or "{}")
        except Exception as e:
            return self._send(200, {"ok": False, "error": "连不上电脑：%s" % e})
        snap = j.get("snapshot")
        if not snap:
            return self._send(200, {"ok": False, "error": "电脑返回里没有 snapshot"})
        try:
            info = progress_sync.import_peer(db(), snap, now())
        except (ValueError, TypeError) as e:
            return self._send(200, {"ok": False, "error": "快照格式不对：%s" % e})
        return self._send(200, dict(ok=True, peers=progress_sync.list_peers(db()), **info))

    # ---------- v2：题目导入 ----------
    # ---------- v2：题目导入 ----------
    def api_import_blob(self, path, query):
        """文件 / 图片原始字节 → 抽文本 → 切题草稿（只返回，不写库）。

        POST /api/import/file?name=xx.docx    POST /api/import/ocr?name=xx.png
        不要求 token：抽题是纯读取，写库才在 /api/import/save 校验身份。
        """
        qs = urllib.parse.parse_qs(query)
        name = (qs.get("name") or [""])[0] or ("photo.png" if path.endswith("/ocr") else "upload.txt")
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return self._send(400, {"error": "空文件"})
        if n > 40 * 1024 * 1024:
            return self._send(413, {"error": "文件超过 40MB"})
        data = self.rfile.read(n)
        try:
            r = import_qa.extract_text(name, data, OCRBIN)
        except (ValueError, RuntimeError) as e:
            return self._send(200, {"ok": False, "error": str(e)})
        except Exception as e:
            return self._send(200, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
        text = r.get("text") or ""
        hint, items = import_qa.split_questions_ex(text)
        return self._send(200, {"ok": True, "kind": r.get("kind"), "name": name,
                                "chars": len(text), "text": text[:20000],
                                "warning": r.get("warning") or "",
                                "paper_hint": hint,
                                "count": len(items), "items": items})

    def api_import_save(self, p):
        """导入草稿 → 入库（origin='mine'，source='自建'）。items 里可覆盖题干/选项/答案/解析。"""
        need_uid(p.get("token"))
        items = p.get("items")
        if not isinstance(items, list) or not items:
            return self._send(400, {"error": "items 不能为空"})
        meta = {k: (p.get(k) or "") for k in
                ("module", "category", "kadian", "region", "year", "paper")}
        ids, skipped = [], []
        with _LOCK:
            for i, it in enumerate(items[:300]):
                try:
                    stem = (it.get("stem") or "").strip()
                    if not stem:
                        skipped.append({"i": i, "why": "题干为空"})
                        continue
                    opts = [{"key": str(o.get("key") or "").upper()[:1],
                             "label": plain_text(o.get("html") or o.get("label") or ""),
                             "html": o.get("html") or o.get("label") or "",
                             "is_answer": False}
                            for o in (it.get("options") or []) if o.get("key")]
                    vals = dict(meta)
                    vals["stem"] = stem
                    for k in ("answer", "analysis", "material"):
                        if it.get(k) is not None:
                            vals[k] = it.get(k) or ""
                    vals["answer"] = re.sub(r"[^A-F]", "", (vals.get("answer") or "").upper())
                    qt = (it.get("qtype") or "single").lower()
                    if qt not in ("single", "multi", "judge"):
                        qt = "single"
                    new_id, qid = insert_mine(vals, opts, qt)
                    ids.append({"id": new_id, "qid": qid})
                except Exception as e:
                    skipped.append({"i": i, "why": "%s: %s" % (type(e).__name__, e)})
        return self._send(200, {"ok": True, "inserted": len(ids), "skipped": skipped,
                                "items": ids, "paper": meta.get("paper", "")})

    def api_import_mine(self, g):
        """我上传的题目列表（支持关键词 / 模块 / 试卷筛选）。"""
        page = max(1, _int(g("page"), 1))
        size = max(1, min(100, _int(g("size"), 30)))
        uid = need_uid(g("token"))
        cond, args = ["q.origin='mine'"], []
        if g("module"):
            cond.append("q.module=?"); args.append(g("module"))
        if g("paper"):
            cond.append("q.paper=?"); args.append(g("paper"))
        kw = (g("q") or "").strip()
        if kw:
            cond.append("(q.stem LIKE ? OR q.qid LIKE ?)"); args += ["%" + kw + "%"] * 2
        w = " AND ".join(cond)
        total = q_one("SELECT COUNT(*) n FROM qdb.questions q WHERE " + w, tuple(args))["n"]
        rows = q_all("SELECT q.id,q.qid,q.module,q.category,q.kadian,q.region,q.year,q.paper,"
                     "q.answer,q.qtype,q.has_image,q.created_at,"
                     "IFNULL(s.status,'new') status FROM qdb.questions q "
                     "LEFT JOIN srs s ON s.qid=q.qid AND s.user_id=? WHERE " + w +
                     " ORDER BY q.id DESC LIMIT ? OFFSET ?",
                     (uid, *args, size, (page - 1) * size))
        papers = q_all("SELECT paper, COUNT(*) n FROM qdb.questions WHERE origin='mine' "
                       "AND paper!='' GROUP BY paper ORDER BY n DESC LIMIT 50")
        return self._send(200, {"total": total, "page": page, "size": size,
                                "rows": rows, "papers": papers})


    # ---------- 平板同步：题库（整库）+ 学习状态（JSON） ----------
    def api_sync_info(self):
        """给平板探路：题库版本、大小、题数。不带 token —— 题库本身是公开数据。"""
        st = os.stat(DB_PATH)
        return self._send(200, {
            "ok": True, "bank_size": st.st_size, "bank_mtime": int(st.st_mtime),
            "questions": q_total(), "with_image": q_one(
                "SELECT COUNT(*) n FROM qdb.questions WHERE has_image=1")["n"],
            "app_ver": app_ver(), "generated_at": now(),
            # 平板要挑一个账号同步进度，顺带把账号列表给它（按已学题数排序）
            "users": q_all("""SELECT u.id,u.name,u.username,
                                     (SELECT COUNT(*) FROM srs s WHERE s.user_id=u.id AND s.status!='new') n
                              FROM users u ORDER BY n DESC"""),
        })

    def api_sync_bank(self):
        """整库下发（147MB）：流式写，不整块读进内存。"""
        try:
            f = open(DB_PATH, "rb")
            size = os.fstat(f.fileno()).st_size
        except Exception as e:
            return self._send(500, {"error": str(e)})
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", 'attachment; filename="kaogong.db"')
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            shutil.copyfileobj(f, self.wfile, 1024 * 256)
        except Exception:
            pass
        finally:
            f.close()

    def _is_private(self):
        """局域网 / 回环判定：平板同步走这条，不用在平板上配 token。"""
        ip = self.client_address[0]
        return (ip in ("127.0.0.1", "::1") or ip.startswith("192.168.")
                or ip.startswith("10.") or re.match(r"^172\.(1[6-9]|2\d|3[01])\.", ip) is not None)

    def api_sync_state(self, g):
        """该账号的全部学习数据（srs/reviews/notes/favorites/…），平板导入后即可接着学。
        局域网内可用 ?uid= 直接取（个人局域网工具）；跨网段则必须带 token。"""
        uid = (g("uid") or "").strip()
        if uid and self._is_private():
            if not q_one("SELECT 1 FROM users WHERE id=?", (uid,)):
                return self._send(404, {"error": "no such user"})
        else:
            uid = need_uid(g("token"))
        u = q_one("SELECT id,name,username FROM users WHERE id=?", (uid,))
        return self._send(200, {"ok": True, "uid": uid, "user": u,
                                "data": export_data(uid), "exported_at": now()})

    # ---------- v4：题目管理 / 解析多版本 / 拍照上传 / AI 解析流水线 ----------
    def _is_local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def api_upload(self, query):
        """图片原始字节直传：POST /api/upload?name=xx.jpg，body=<bytes>。
        不走 multipart（标准库解析 multipart 又长又脆），浏览器 fetch(body: file) 即可。"""
        qs = urllib.parse.parse_qs(query)
        name = (qs.get("name") or [""])[0]
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return self._send(400, {"error": "空文件"})
        if n > MAX_UPLOAD:
            return self._send(413, {"error": "图片超过 20MB"})
        data = self.rfile.read(n)
        ext = next((e for magic, e in IMG_MAGIC if data.startswith(magic)), "")
        if not ext:
            return self._send(400, {"error": "只接受 png / jpg / webp / gif"})
        sub = datetime.date.today().strftime("%Y%m")
        dst_dir = os.path.join(IMG_ROOT, UPLOAD_SUB, sub)
        os.makedirs(dst_dir, exist_ok=True)
        fn = hashlib.sha1(data).hexdigest()[:16] + ext
        with open(os.path.join(dst_dir, fn), "wb") as f:
            f.write(data)
        rel = "/90-图片/%s/%s/%s" % (UPLOAD_SUB, sub, fn)
        return self._send(200, {"ok": True, "path": rel, "name": name,
                                "url": urllib.parse.quote(rel)})

    def api_ocr(self, p):
        """对已上传图片跑 macOS Vision OCR，返回原文 + 题干/选项/答案草稿。"""
        path = (p.get("path") or "").strip()
        if not path.startswith("/90-图片/"):
            return self._send(400, {"error": "path 必须以 /90-图片/ 开头"})
        fp = os.path.normpath(os.path.join(IMG_ROOT, path[len("/90-图片/"):]))
        if not fp.startswith(os.path.normpath(IMG_ROOT)):
            return self._send(400, {"error": "路径越界"})
        if not os.path.exists(OCRBIN):
            return self._send(200, {"ok": False, "error": "ocr-unavailable",
                                    "hint": "在 GongkaoNaoku 目录运行 bash build_ocr.sh"})
        try:
            r = subprocess.run([OCRBIN, fp], capture_output=True, text=True, timeout=90)
            out = json.loads(r.stdout or "{}")
        except Exception as e:
            return self._send(200, {"ok": False, "error": "ocr-failed", "detail": str(e)})
        if not out.get("ok"):
            return self._send(200, {"ok": False, "error": out.get("error") or "ocr-failed"})
        text = out.get("text") or ""
        return self._send(200, {"ok": True, "text": text, "lines": out.get("lines") or 0,
                                "draft": draft_from_ocr(text)})

    def api_manage_list(self, g):
        need_uid(g("token"))
        page = max(1, _int(g("page"), 1)); size = max(1, min(100, _int(g("size"), 20)))
        kw = (g("q") or "").strip(); origin = (g("origin") or "").strip()
        cond, args = [], []
        if origin:
            cond.append("IFNULL(q.origin,'bank')=?"); args.append(origin)
        if kw:
            cond.append("(q.qid LIKE ? OR q.stem LIKE ? OR q.kadian LIKE ?)")
            args += ["%" + kw + "%"] * 3
        if g("missing_ai"):
            cond.append("NOT EXISTS (SELECT 1 FROM analysis_versions a WHERE a.qid=q.qid AND a.kind='ai')")
        w = (" AND " + " AND ".join(cond)) if cond else ""
        total = q_one("SELECT COUNT(*) n FROM qdb.questions q WHERE 1=1" + w, tuple(args))["n"]
        rows = q_all("""SELECT q.id,q.qid,q.module,q.category,q.kadian,q.region,q.year,q.answer,
                               IFNULL(q.origin,'bank') origin,q.has_image,
                               substr(replace(replace(IFNULL(q.stem,''),'<p>',''),'</p>',' '),1,80) stem,
                               (SELECT COUNT(*) FROM analysis_versions a WHERE a.qid=q.qid) nver,
                               (SELECT COUNT(*) FROM analysis_versions a WHERE a.qid=q.qid AND a.kind='ai') nai
                        FROM qdb.questions q WHERE 1=1""" + w +
                     " ORDER BY q.id DESC LIMIT ? OFFSET ?",
                     tuple(args) + (size, (page - 1) * size))
        return self._send(200, {"total": total, "page": page, "size": size, "rows": rows})

    def api_manage_get(self, g):
        need_uid(g("token"))
        r = q_one("SELECT * FROM qdb.questions WHERE id=?", (_int(g("id"), 0),))
        if not r:
            return self._send(404, {"error": "no such question"})
        return self._send(200, {"row": r, "versions": av_list(r["qid"])})

    def api_manage_save(self, p):
        """无 id = 新建自建题（origin='mine'）；有 id = 修改既有题。
        题库原题只允许改字段，不允许删（删走 api_manage_delete 的 origin 校验）。"""
        need_uid(p.get("token"))
        qid_int = _int(p.get("id"), 0)
        fields = [f for f in ("module", "category", "kadian", "region", "year", "paper",
                              "ask_model", "reasoning", "fastest", "pitfalls", "mother",
                              "stem", "answer", "analysis", "material") if f in p]
        vals = {f: (p.get(f) or "") for f in fields}
        if "answer" in vals:
            vals["answer"] = re.sub(r"[^A-Fa-f,]", "", vals["answer"]).upper()
        opts = None
        if "options" in p:
            opts = p.get("options")
            if isinstance(opts, str):
                try:
                    opts = json.loads(opts)
                except Exception:
                    opts = []
            opts = [{"key": (o.get("key") or "").upper()[:1],
                     "label": plain_text(o.get("html") or o.get("label") or ""),
                     "html": o.get("html") or o.get("label") or "",
                     "is_answer": False} for o in (opts or []) if o.get("key")]
        with _LOCK:
            if qid_int:
                r = q_one("SELECT qid FROM qdb.questions WHERE id=?", (qid_int,))
                if not r:
                    return self._send(404, {"error": "no such question"})
                sets = ["%s=?" % f for f in fields]
                args = [vals[f] for f in fields]
                if opts is not None:
                    sets.append("options=?"); args.append(json.dumps(opts, ensure_ascii=False))
                if "stem" in vals:
                    refs = extract_imgs(vals["stem"])
                    sets.append("img_refs=?"); args.append(refs)
                    sets.append("has_image=?"); args.append(1 if refs else 0)
                sets.append("updated_at=?"); args.append(now())
                args.append(qid_int)
                db().execute("UPDATE qdb.questions SET " + ",".join(sets) + " WHERE id=?", tuple(args))
                db().commit()
                return self._send(200, {"ok": True, "id": qid_int, "qid": r["qid"]})
            new_id, qid = insert_mine(vals, opts)
        return self._send(200, {"ok": True, "id": new_id, "qid": qid})

    def api_manage_delete(self, p):
        need_uid(p.get("token"))
        qid_int = _int(p.get("id"), 0)
        r = q_one("SELECT qid,IFNULL(origin,'bank') origin FROM qdb.questions WHERE id=?", (qid_int,))
        if not r:
            return self._send(404, {"error": "no such question"})
        if r["origin"] != "mine":
            return self._send(403, {"error": "题库原题不可删除；答案有误请用「解析版本」覆盖"})
        with _LOCK:
            db().execute("DELETE FROM qdb.questions WHERE id=?", (qid_int,))
            db().execute("DELETE FROM analysis_versions WHERE qid=?", (r["qid"],))
            for t in ("srs", "reviews", "notes", "favorites", "doubt_status"):
                db().execute("DELETE FROM %s WHERE qid=?" % t, (r["qid"],))
            db().commit()
        return self._send(200, {"ok": True, "qid": r["qid"]})

    def api_analysis_save(self, p):
        """新增/更新一份解析版本。同 (qid,kind,title) 视为同一份 → 覆盖，不堆叠。"""
        need_uid(p.get("token"))
        qid = (p.get("qid") or "").strip() or (resolve_qid(_int(p.get("id"), 0)) or "")
        if not qid:
            return self._send(400, {"error": "qid required"})
        kind = (p.get("kind") or "manual").strip()
        if kind not in ("official", "ai", "manual"):
            kind = "manual"
        content = p.get("content") or ""
        imgs = p.get("imgs") or ""
        if not content.strip() and not imgs.strip():
            return self._send(400, {"error": "解析内容为空"})
        title = (p.get("title") or "").strip()[:60] or \
            {"ai": "AI 解析", "official": "官方解析", "manual": "我的解析"}[kind]
        answer = re.sub(r"[^A-Fa-f,]", "", (p.get("answer") or "")).upper()
        source = (p.get("source") or "").strip()[:80]
        vid = _int(p.get("vid"), 0)
        with _LOCK:
            if vid:
                db().execute("""UPDATE analysis_versions SET kind=?,title=?,content=?,imgs=?,answer=?,
                                source=?,updated_at=? WHERE id=?""",
                             (kind, title, content, imgs, answer, source, now(), vid))
            else:
                db().execute("""INSERT INTO analysis_versions
                    (qid,kind,title,content,imgs,answer,source,created_at,updated_at,is_primary)
                    VALUES(?,?,?,?,?,?,?,?,?,0)
                    ON CONFLICT(qid,kind,title) DO UPDATE SET
                      content=excluded.content, imgs=excluded.imgs, answer=excluded.answer,
                      source=excluded.source, updated_at=excluded.updated_at""",
                             (qid, kind, title, content, imgs, answer, source, now(), now()))
            if p.get("set_primary"):
                db().execute("UPDATE analysis_versions SET is_primary=0 WHERE qid=?", (qid,))
                db().execute("UPDATE analysis_versions SET is_primary=1 WHERE qid=? AND kind=? AND title=?",
                             (qid, kind, title))
            db().commit()
            vs = av_list(qid)
        return self._send(200, {"ok": True, "versions": vs})

    def api_analysis_delete(self, p):
        need_uid(p.get("token"))
        vid = _int(p.get("vid"), 0)
        with _LOCK:
            r = q_one("SELECT qid FROM analysis_versions WHERE id=?", (vid,))
            if not r:
                return self._send(404, {"error": "no such version"})
            db().execute("DELETE FROM analysis_versions WHERE id=?", (vid,))
            db().commit()
            vs = av_list(r["qid"])
        return self._send(200, {"ok": True, "versions": vs})

    def api_analysis_primary(self, p):
        need_uid(p.get("token"))
        vid = _int(p.get("vid"), 0)
        with _LOCK:
            r = q_one("SELECT qid FROM analysis_versions WHERE id=?", (vid,))
            if not r:
                return self._send(404, {"error": "no such version"})
            db().execute("UPDATE analysis_versions SET is_primary=0 WHERE qid=?", (r["qid"],))
            db().execute("UPDATE analysis_versions SET is_primary=1 WHERE id=?", (vid,))
            db().commit()
            vs = av_list(r["qid"])
        return self._send(200, {"ok": True, "versions": vs})

    def api_ai_export(self, g):
        """给本机跑批 agent 的「待生成解析」清单。仅回环可调。"""
        if not self._is_local():
            return self._send(403, {"error": "仅本机可用"})
        limit = max(1, min(500, _int(g("limit"), 50)))
        offset = max(0, _int(g("offset"), 0))
        cond = "NOT EXISTS (SELECT 1 FROM analysis_versions a WHERE a.qid=q.qid AND a.kind='ai')"
        args = []
        if g("module"):
            cond += " AND q.module=?"; args.append(g("module"))
        if g("qid"):
            cond += " AND q.qid=?"; args.append(g("qid"))
        total = q_one("SELECT COUNT(*) n FROM qdb.questions q WHERE " + cond, tuple(args))["n"]
        rows = q_all("""SELECT q.qid,q.module,q.category,q.kadian,q.region,q.year,q.stem,q.options,
                               q.answer,q.analysis,q.qtype
                        FROM qdb.questions q WHERE """ + cond +
                     " ORDER BY q.id LIMIT ? OFFSET ?", tuple(args) + (limit, offset))
        out = []
        for r in rows:
            try:
                opts = json.loads(r["options"] or "[]")
            except Exception:
                opts = []
            out.append({
                "qid": r["qid"], "module": r["module"], "category": r["category"],
                "kadian": r["kadian"], "region": r["region"], "year": r["year"],
                "qtype": r["qtype"] or "single",
                "stem": plain_text(r["stem"], 4000),
                "options": [{"key": o.get("key"), "text": plain_text(o.get("html") or o.get("label"))}
                            for o in opts],
                "answer": r["answer"],
                "official_analysis": plain_text(r["analysis"], 4000),
            })
        return self._send(200, {"total": total, "limit": limit, "offset": offset, "rows": out})

    def api_ai_import(self, p):
        """{rows:[{qid, content, title?, source?, answer?, imgs?}]} → kind='ai' 版本。仅回环可调。"""
        if not self._is_local():
            return self._send(403, {"error": "仅本机可用"})
        rows = p.get("rows") or []
        if not isinstance(rows, list):
            return self._send(400, {"error": "rows 必须是数组"})
        n = 0
        with _LOCK:
            for r in rows:
                qid = str(r.get("qid") or "").strip()
                content = r.get("content") or r.get("analysis") or ""
                if not qid or not content:
                    continue
                if not q_one("SELECT 1 FROM qdb.questions WHERE qid=?", (qid,)):
                    continue
                title = (r.get("title") or r.get("source") or "AI 解析").strip()[:60] or "AI 解析"
                db().execute("""INSERT INTO analysis_versions
                    (qid,kind,title,content,imgs,answer,source,created_at,updated_at,is_primary)
                    VALUES(?,?,?,?,?,?,?,?,?,0)
                    ON CONFLICT(qid,kind,title) DO UPDATE SET
                      content=excluded.content, imgs=excluded.imgs, answer=excluded.answer,
                      source=excluded.source, updated_at=excluded.updated_at""",
                             (qid, "ai", title, content, r.get("imgs") or "",
                              re.sub(r"[^A-Fa-f,]", "", (r.get("answer") or "")).upper(),
                              (r.get("source") or "agent")[:80], now(), now()))
                n += 1
            db().commit()
        return self._send(200, {"ok": True, "imported": n, "skipped": len(rows) - n})

    def api_note(self, p):
        eqid = resolve_qid(int(p.get("id", 0)))
        if not eqid:
            return self._send(404, {"error": "no question"})
        uid = need_uid(p.get("token"))
        text = (p.get("text") or "").strip()
        with _LOCK:
            if text:
                db().execute("INSERT OR REPLACE INTO notes(qid,user_id,text,updated) VALUES(?,?,?,?)",
                             (eqid, uid, text, now()))
            else:
                db().execute("DELETE FROM notes WHERE qid=? AND user_id=?", (eqid, uid))
            db().commit()
        return self._send(200, {"ok": True, "text": text})

    def api_fav(self, p):
        eqid = resolve_qid(int(p.get("id", 0)))
        if not eqid:
            return self._send(404, {"error": "no question"})
        uid = need_uid(p.get("token"))
        on = bool(p.get("on"))
        ensure_srs_rows(uid, [eqid])   # 没进度行就补一条，保证后续评分/错题本可用
        with _LOCK:
            if on:
                db().execute("INSERT OR IGNORE INTO favorites(qid,user_id,added) VALUES(?,?,?)", (eqid, uid, now()))
            else:
                db().execute("DELETE FROM favorites WHERE qid=? AND user_id=?", (eqid, uid))
            db().commit()
        return self._send(200, {"ok": True, "on": on})

    def api_goal(self, p):
        v = max(1, min(500, int(p.get("value", 20) or 20)))
        with _LOCK:
            db().execute("INSERT OR REPLACE INTO settings(key,value) VALUES('daily_goal',?)", (str(v),))
            db().commit()
        return self._send(200, {"ok": True, "goal": v})

    def api_doubt(self, p):
        eqid = resolve_qid(int(p.get("id", 0)))
        if not eqid:
            return self._send(404, {"error": "no question"})
        uid = need_uid(p.get("token"))
        status = (p.get("status") or "").strip()
        note = (p.get("note") or "").strip()
        with _LOCK:
            if status or note:
                db().execute("INSERT OR REPLACE INTO doubt_status(qid,user_id,status,note,updated) VALUES(?,?,?,?,?)",
                             (eqid, uid, status, note, now()))
            else:
                db().execute("DELETE FROM doubt_status WHERE qid=? AND user_id=?", (eqid, uid))
            db().commit()
        return self._send(200, {"ok": True, "status": status})

    def api_exam_submit(self, p):
        items = p.get("items") or []
        title = (p.get("title") or "模拟考试").strip()[:40]
        duration = int(p.get("duration") or 0)
        uid = need_uid(p.get("token"))
        total = len(items); correct = 0
        eqids = [resolve_qid(int(it.get("id", 0) or 0)) for it in items]
        ensure_srs_rows(uid, [q for q in eqids if q])   # 交卷前统一补行（一次写）
        with _LOCK:
            for it, eqid in zip(items, eqids):
                if not eqid:
                    continue
                ok = bool(it.get("correct"))
                if ok:
                    correct += 1
                self._apply_grade(eqid, 4 if ok else 1, uid, 1 if it.get("timeout") else 0)
            score = round(correct / total * 100, 1) if total else 0
            db().execute("""INSERT INTO exam_history(title,total,correct,score,duration,ts,user_id)
                            VALUES(?,?,?,?,?,?,?)""", (title, total, correct, score, duration, now(), uid))
            db().commit()
        return self._send(200, {"ok": True, "total": total, "correct": correct, "score": score})


    # ---------- 账号：注册 / 登录 / 退出 / 密码 ----------
    def _new_uid(self):
        """生成新账号 id（不限制账号数量）。"""
        return "u" + secrets.token_hex(8)

    def _issue(self, uid):
        """签发新 token 并返回账号公开信息。"""
        tok = new_token()
        try:
            db().execute("UPDATE users SET token=? WHERE id=?", (tok, uid))
            db().commit()
        except Exception:
            db().rollback()
            raise
        r = q_one("SELECT id,name,username,anon FROM users WHERE id=?", (uid,))
        return {"ok": True, "token": tok, "user": {"id": r["id"], "name": r["name"], "username": r["username"], "anon": bool(r["anon"])}}

    def api_auth_register(self, p):
        username = (p.get("username") or "").strip()
        name = (p.get("name") or username).strip()[:12]
        pw = p.get("password") or ""
        if len(username) < 2 or len(username) > 20:
            return self._send(400, {"error": "用户名需 2-20 个字符"})
        if not re.fullmatch(r"[\w一-龥\-]+", username):
            return self._send(400, {"error": "用户名仅支持中文、字母、数字、下划线、连字符"})
        if len(pw) < 6:
            return self._send(400, {"error": "密码至少 6 位"})
        if q_one("SELECT 1 FROM users WHERE username=?", (username,)):
            return self._send(400, {"error": "该用户名已被注册，换一个试试"})
        uid = self._new_uid()
        with _LOCK:
            try:
                db().execute("INSERT INTO users(id,name,username,pw_hash,token,created) VALUES(?,?,?,?,?,?)",
                             (uid, name or username, username, pw_hash(pw), "", now()))
                init_user_srs(uid)      # 新账号初始化一套空白进度
                db().commit()
            except Exception:
                db().rollback()     # 失败整体回滚，不留半截账号
                raise
        return self._send(200, self._issue(uid))

    def api_auth_login(self, p):
        username = (p.get("username") or "").strip()
        pw = p.get("password") or ""
        r = q_one("SELECT * FROM users WHERE username=?", (username,))
        if not r:
            return self._send(401, {"error": "用户名或密码错误"})
        if not r["pw_hash"]:
            # 老账号尚未设置密码：提示前端进入「补设密码」流程
            return self._send(200, {"ok": False, "need_password": True, "username": username})
        if not pw_verify(pw, r["pw_hash"]):
            return self._send(401, {"error": "用户名或密码错误"})
        return self._send(200, self._issue(r["id"]))

    def api_auth_logout(self, p):
        tok = (p.get("token") or "").strip()
        if tok:
            with _LOCK:
                u = q_one("SELECT id,anon FROM users WHERE token=?", (tok,))
                if u and u["anon"]:
                    # 游客账号：退出即彻底清除，不留痕迹
                    for t in ("srs", "reviews", "notes", "favorites", "doubt_status", "exam_history"):
                        db().execute(f"DELETE FROM {t} WHERE user_id=?", (u["id"],))
                    db().execute("DELETE FROM users WHERE id=?", (u["id"],))
                else:
                    db().execute("UPDATE users SET token='' WHERE token=?", (tok,))
                db().commit()
        return self._send(200, {"ok": True})

    def api_auth_guest(self, p):
        """游客模式（匿名）：免注册，自动生成仅本浏览器可见的云端身份。
        数据落服务端但与该 token 绑定；换浏览器/清缓存即新身份，彼此隔离。"""
        uid = self._new_uid()
        suffix = ''.join(secrets.choice("0123456789") for _ in range(4))
        username = "游客" + suffix
        while q_one("SELECT 1 FROM users WHERE username=?", (username,)):
            suffix = ''.join(secrets.choice("0123456789") for _ in range(4))
            username = "游客" + suffix
        with _LOCK:
            try:
                db().execute("INSERT INTO users(id,name,username,pw_hash,token,created,anon) VALUES(?,?,?,?,?,?,1)",
                             (uid, username, username, None, "", now()))
                init_user_srs(uid)
                db().commit()
            except Exception:
                db().rollback()
                raise
        return self._send(200, self._issue(uid))

    def api_auth_upgrade(self, p):
        """游客账号升级为正式账号：设定用户名 + 密码，解除匿名。"""
        uid = need_uid(p.get("token"))
        r = q_one("SELECT * FROM users WHERE id=?", (uid,))
        if not r["anon"]:
            return self._send(400, {"error": "该账号已是正式账号"})
        username = (p.get("username") or "").strip()
        pw = p.get("password") or ""
        if len(username) < 2 or len(username) > 20:
            return self._send(400, {"error": "用户名需 2-20 个字符"})
        if not re.fullmatch(r"[\w一-龥\-]+", username):
            return self._send(400, {"error": "用户名仅支持中文、字母、数字、下划线、连字符"})
        if len(pw) < 6:
            return self._send(400, {"error": "密码至少 6 位"})
        if q_one("SELECT 1 FROM users WHERE username=?", (username,)):
            return self._send(400, {"error": "该用户名已被占用，换一个试试"})
        with _LOCK:
            db().execute("UPDATE users SET username=?, name=?, pw_hash=?, anon=0 WHERE id=?",
                         (username, username, pw_hash(pw), uid))
            db().commit()
        return self._send(200, self._issue(uid))

    def api_auth_password(self, p):
        """修改密码（需已登录）；也用于老账号首次补设密码。"""
        uid = auth_uid(p.get("token"))
        old = p.get("old_password")
        newpw = p.get("password") or ""
        if len(newpw) < 6:
            return self._send(400, {"error": "新密码至少 6 位"})
        if not uid:
            # 未登录 → 走老账号补设：凭用户名 + 该账号当前无密码
            username = (p.get("username") or "").strip()
            r = q_one("SELECT * FROM users WHERE username=?", (username,))
            if not r or r["pw_hash"]:
                return self._send(401, {"error": "请重新登录后再修改密码"})
            uid = r["id"]
        else:
            r = q_one("SELECT * FROM users WHERE id=?", (uid,))
            if r["pw_hash"] and not pw_verify(old or "", r["pw_hash"]):
                return self._send(400, {"error": "原密码不正确"})
        with _LOCK:
            db().execute("UPDATE users SET pw_hash=? WHERE id=?", (pw_hash(newpw), uid))
            db().commit()
        return self._send(200, self._issue(uid))

    def api_auth_claim(self, p):
        """老账号首次补设密码：仅当该账号尚无密码时可用（一次性）。"""
        username = (p.get("username") or "").strip()
        pw = p.get("password") or ""
        legacy_id = (p.get("legacy_id") or "").strip()
        if len(pw) < 6:
            return self._send(400, {"error": "密码至少 6 位"})
        r = q_one("SELECT * FROM users WHERE username=?", (username,))
        if not r:
            return self._send(400, {"error": "账号不存在"})
        if r["pw_hash"]:
            return self._send(400, {"error": "该账号已设置密码，请直接登录"})
        # 必须携带本机此前保存的账号标识，避免陌生人抢注他人老账号
        if legacy_id and legacy_id != r["id"]:
            return self._send(400, {"error": "账号标识不匹配"})
        with _LOCK:
            db().execute("UPDATE users SET pw_hash=? WHERE id=?", (pw_hash(pw), r["id"]))
            db().commit()
        return self._send(200, self._issue(r["id"]))

    def api_users_rename(self, p):
        uid = need_uid(p.get("token"))
        name = (p.get("name") or "").strip()[:12]
        if not name:
            return self._send(400, {"error": "昵称不能为空"})
        with _LOCK:
            db().execute("UPDATE users SET name=? WHERE id=?", (name, uid))
            db().commit()
        return self._send(200, {"ok": True, "name": name})

    def api_users_delete(self, p):
        """删除当前登录账号及其全部学习数据（需再次输入密码确认）。"""
        uid = need_uid(p.get("token"))
        r = q_one("SELECT * FROM users WHERE id=?", (uid,))
        if not pw_verify(p.get("password") or "", r["pw_hash"] or ""):
            return self._send(400, {"error": "密码不正确，删除已取消"})
        with _LOCK:
            for t in ("srs", "reviews", "notes", "favorites", "doubt_status", "exam_history"):
                db().execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
            db().execute("DELETE FROM users WHERE id=?", (uid,))
            db().commit()
        return self._send(200, {"ok": True})


def _prepare():
    """启动前自检与迁移（桌面 main 与 Android start_in_thread 共用）。"""
    if not os.path.exists(DB_PATH):
        raise RuntimeError("数据库不存在: " + DB_PATH)
    ensure_split()
    borrow()   # 启动期整段复用一个连接：建表迁移 → 题库校验
    try:
        ensure_tables()
        q_one("SELECT COUNT(*) n FROM qdb.questions")   # 兜底：ATTACH 缺文件会静默建空库
        if SINGLE_USER:   # 平板无登录：把 u1 建好，前端 /api/auth/me 直接放行
            db().execute("INSERT OR IGNORE INTO users(id,name,created,anon) VALUES(?,?,?,0)",
                         (DEFAULT_UID, "本机", now()))
            db().commit()
        _warm()      # 预热题库 → OS 页缓存（新账号播种、出题查询首次都更快）
    finally:
        unborrow()


_SRV = None


def start_in_thread(port=None, host=None):
    """给 Android / 嵌入式宿主调用：非阻塞起服务，返回实际端口。重复调用返回同一端口。"""
    global _SRV
    if _SRV is not None:
        return _SRV.server_address[1]
    _prepare()
    _SRV = ThreadingHTTPServer((host or BIND_HOST, int(port or PORT)), Handler)
    threading.Thread(target=_SRV.serve_forever, name="kg-http", daemon=True).start()
    return _SRV.server_address[1]


def shutdown_server():
    """停掉 start_in_thread 起的服务，让库文件可以被替换（平板换题库用）。"""
    global _SRV
    if _SRV is None:
        return
    srv, _SRV = _SRV, None
    try:
        srv.shutdown()
    finally:
        srv.server_close()


def main():
    try:
        _prepare()
    except Exception as e:
        print(f"[ERR] {e}")
        sys.exit(1)
    print(f"[INFO] data   = {DATA_DIR}")
    print(f"[INFO] images = {IMG_ROOT}  exists={os.path.isdir(IMG_ROOT)}")
    print(f"[INFO] 打开浏览器访问:  http://127.0.0.1:{PORT}")
    srv = ThreadingHTTPServer((BIND_HOST, PORT), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[INFO] 已停止")


if __name__ == "__main__":
    main()
