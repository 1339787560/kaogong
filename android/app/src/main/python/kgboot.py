# -*- coding: utf-8 -*-
"""Android / 嵌入式宿主入口。

必须先配环境变量、再 import server —— server 的路径常量在模块加载时就固定了。
对外只暴露 start / stop / import_state / set_remote / after_bank_swap。
"""
import json
import os
import sys

_server = None


def _use_hot_python(py_dir):
    """让 hot/py 里的 .py 覆盖打进 APK 的 .pyc。

    只往 sys.path 里插是不够的：Chaquopy 的 app.imy 导入器注册在 sys.meta_path
    上，优先级高于 sys.path，所以必须自己造一个 finder 插到 meta_path 最前。
    """
    if py_dir in sys.path:
        sys.path.remove(py_dir)
    sys.path.insert(0, py_dir)

    class _HotFinder(object):
        def find_spec(self, fullname, path=None, target=None):
            import importlib.machinery
            return importlib.machinery.PathFinder.find_spec(fullname, [py_dir])

    if not any(type(f).__name__ == "_HotFinder" for f in sys.meta_path):
        sys.meta_path.insert(0, _HotFinder())


def _load(data_dir, static_dir, remote_base="", hot_dir=""):
    global _server
    os.environ["KG_DATA_DIR"] = data_dir
    os.environ["KG_STATIC"] = static_dir
    # 热更新目录（Android: getExternalFilesDir()/hot，adb 与 App 都能写）
    #   hot/static/ → 前端（server 侧「热更优先、内置兜底」）
    #   hot/py/     → Python 后端（插 sys.path 最前，覆盖打进 APK 的旧代码）
    os.environ["KG_HOT"] = hot_dir or ""
    py_dir = os.path.join(hot_dir, "py") if hot_dir else ""
    if py_dir and os.path.isdir(py_dir):
        _use_hot_python(py_dir)
    os.environ["KG_BIND"] = "127.0.0.1"
    os.environ["KG_SINGLE_USER"] = "1"
    os.environ["KG_REMOTE_BASE"] = (remote_base or "").rstrip("/")
    try:
        import server
    except Exception:
        # 热更的 Python 有问题 → 自动摘掉 finder 回退内置，绝不让 App 变砖。
        # 实测：把 server.py 放进 hot/py 会起不来（它用 __file__ 派生 HERE/VAULT_ROOT，
        # 从 hot/py 加载时这些路径全错）。hot/py 只适合放辅助模块。
        if not py_dir:
            raise
        sys.meta_path = [f for f in sys.meta_path if type(f).__name__ != "_HotFinder"]
        for name in [n for n, m in list(sys.modules.items())
                     if str(getattr(m, "__file__", "")).startswith(py_dir)]:
            sys.modules.pop(name, None)
        sys.path = [x for x in sys.path if x != py_dir]
        import server
    _server = server
    return server


def start(data_dir, static_dir, remote_base="", port=8300, hot_dir=""):
    """非阻塞起服务，返回实际端口。重复调用返回同一端口。"""
    s = _server or _load(data_dir, static_dir, remote_base, hot_dir)
    s.REMOTE_BASE = (remote_base or "").rstrip("/")
    return s.start_in_thread(int(port), "127.0.0.1")


def stop():
    """停服务，让 kaogong.db 可以被替换。"""
    if _server:
        _server.shutdown_server()


def set_remote(base):
    """记住电脑地址：本地没缓存的图会回源到这里。"""
    if _server:
        _server.REMOTE_BASE = (base or "").rstrip("/")


def after_bank_swap():
    """换完题库后清掉进程内缓存，否则题数还是旧的。"""
    if _server:
        _server._Q_TOTAL = None


def import_state(payload):
    """把电脑导出的状态 JSON 覆盖到本机 u1（srs / notes / favorites / …）。"""
    s = _server
    if s is None:
        raise RuntimeError("python 尚未初始化")
    data = json.loads(payload) if isinstance(payload, str) else payload
    if isinstance(data, dict) and "data" in data and isinstance(data["data"], dict):
        data = data["data"]
    with s._LOCK:
        s.borrow()
        try:
            s.import_data(s.DEFAULT_UID, data)
        finally:
            s.unborrow()
    return True


def counts():
    """自检用：返回 (题数, 已学题数)，宿主可以打印到日志。"""
    s = _server
    if s is None:
        return [0, 0]
    s.borrow()
    try:
        return [s.q_total(), s.q_one(
            "SELECT COUNT(*) n FROM srs WHERE user_id=? AND status!='new'",
            (s.DEFAULT_UID,))["n"]]
    finally:
        s.unborrow()
