# -*- coding: utf-8 -*-
"""Android / 嵌入式宿主入口。

必须先配环境变量、再 import server —— server 的路径常量在模块加载时就固定了。
对外只暴露 start / stop / import_state / set_remote / after_bank_swap。
"""
import json
import os

_server = None


def _load(data_dir, static_dir, remote_base=""):
    global _server
    os.environ["KG_DATA_DIR"] = data_dir
    os.environ["KG_STATIC"] = static_dir
    os.environ["KG_BIND"] = "127.0.0.1"
    os.environ["KG_SINGLE_USER"] = "1"
    os.environ["KG_REMOTE_BASE"] = (remote_base or "").rstrip("/")
    import server
    _server = server
    return server


def start(data_dir, static_dir, remote_base="", port=8300):
    """非阻塞起服务，返回实际端口。重复调用返回同一端口。"""
    s = _server or _load(data_dir, static_dir, remote_base)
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
