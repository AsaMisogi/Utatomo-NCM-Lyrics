"""本地异常记录与可分享报告分开：报告只取固定字段，绝不拼接日志原文。"""

from collections import deque
import faulthandler
import logging
import platform
import re
import sys
import threading
import time

from PySide6.QtCore import QtMsgType, qInstallMessageHandler, qVersion

from . import __version__

LOG = logging.getLogger(__name__)
CRASH_LIMIT = 2_000_000
_ERRORS = deque(maxlen=20)
_LOCK = threading.Lock()
_IN_HANDLER = threading.local()


def record(kind, code=0):
    # 不接受调用者提供的任意文字作为类别；异常文本、URL、曲名均可能含个人信息。
    if kind not in ("python", "thread", "qt", "renderer", "load", "handshake", "client",
                    "javascript", "TypeError", "ReferenceError", "SyntaxError", "RangeError"):
        kind = "other"
    with _LOCK:
        _ERRORS.append(dict(time=time.strftime("%H:%M:%S"), kind=kind, code=code if type(code) is int else 0))


def js_error(value):
    info = value if isinstance(value, dict) else {}
    name = info.get("name")
    kind = name if name in ("TypeError", "ReferenceError", "SyntaxError", "RangeError") else "javascript"
    line = info.get("line")
    line = line if type(line) is int else 0
    record(kind, line)
    LOG.error("界面脚本异常：%s，行 %d", kind, line)


def _qt_message(level, context, message):
    if getattr(_IN_HANDLER, "busy", False):
        return
    _IN_HANDLER.busy = True
    try:
        severity = {QtMsgType.QtCriticalMsg: logging.ERROR, QtMsgType.QtFatalMsg: logging.CRITICAL,
                    QtMsgType.QtWarningMsg: logging.WARNING}.get(level, logging.INFO)
        if severity >= logging.WARNING:
            record("qt", level.value)
        LOG.log(severity, "Qt：%s", message)
    finally:
        _IN_HANDLER.busy = False


def _uncaught(exc_type, value, tb):
    record("python")
    LOG.error("主线程异常", exc_info=(exc_type, value, tb))


def _thread_error(args):
    if args.exc_type is not SystemExit:
        record("thread")
        LOG.error("后台线程异常", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


class Hooks:
    def __init__(self, logs):
        path = logs / "crash.log"
        if path.exists() and path.stat().st_size >= CRASH_LIMIT:
            path.replace(logs / "crash.log.1")
        self.stream = path.open("ab")
        faulthandler.enable(self.stream, all_threads=True)
        self.python, self.thread = sys.excepthook, threading.excepthook
        sys.excepthook, threading.excepthook = _uncaught, _thread_error
        self.qt = qInstallMessageHandler(_qt_message)

    def close(self):
        if self.stream.closed:
            return
        qInstallMessageHandler(self.qt)
        sys.excepthook, threading.excepthook = self.python, self.thread
        faulthandler.disable()
        self.stream.close()


def report(render, client, version=""):
    # 白名单还要限制值类型：不要让客户端页面返回的任意字符串借同名字段混入。
    def selected(source, key, allowed):
        v = source.get(key)
        return v if v in allowed else None

    modes = ("auto", "standard", "compat", "software")
    policy = dict(renderMode=selected(render, "renderMode", modes),
                  effectiveRenderMode=selected(render, "effectiveRenderMode", modes),
                  renderSource=selected(render, "renderSource", ("settings", "commandLine", "environment", "autoFallback")),
                  unlimited=render.get("unlimited") is True)
    for key in ("unexpectedExits", "rendererFailures", "refreshRate"):
        if type(render.get(key)) in (int, float):
            policy[key] = render[key]
    connection = dict(version=version if re.fullmatch(r"\d+(?:\.\d+){1,3}", version or "") else "",
                      transport=selected(client, "transport", ("client", "smtc")),
                      adapter=selected(client, "adapter", ("react3", "desktop2")),
                      precision=selected(client, "precision", ("approx", "exact")))
    for key in ("connected", "idle", "react3Matched", "desktop2Matched", "hasPlayer",
                "hasTimeline", "canSeek", "canPlay", "canPlaySong"):
        connection[key] = client.get(key) is True
    for key in ("connection_id", "emptySnapshots", "candidateCount"):
        if type(client.get(key)) is int:
            connection[key] = client[key]
    with _LOCK:
        errors = list(_ERRORS)
    return dict(version=__version__, system=platform.system(), osVersion=platform.version(),
                qt=qVersion(), rendering=policy, client=connection, recentErrors=errors)
