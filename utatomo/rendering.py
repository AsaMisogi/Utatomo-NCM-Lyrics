"""WebEngine 启动策略。这里不导入 Qt；必须先拿到实例锁，再读写运行哨兵。"""

import logging
import os
import shlex
import sys

from . import __version__
from .profile import read_map, update_settings, write_map

FLAGS = "QTWEBENGINE_CHROMIUM_FLAGS"
# 区分「调用者没设」与「调用者显式设为空」。Qt 自己的渲染子进程仍需合并后的环境。
ORIGINAL_FLAGS = os.environ.get(FLAGS)
MODES = ("auto", "standard", "compat", "software")
LOG = logging.getLogger(__name__)


def clean_child_env():
    env = os.environ.copy()
    if ORIGINAL_FLAGS is None:
        env.pop(FLAGS, None)
    else:
        env[FLAGS] = ORIGINAL_FLAGS
    return env


def validate_mode(mode):
    if mode not in MODES:
        raise ValueError("请选择自动、标准、兼容或软件渲染。")
    return mode


def _switches(flags):
    # 用分词器只判断开关；绝不用分词结果重新拼用户的 Windows 路径和引号。
    lexer = shlex.shlex(flags, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = lexer.escape = ""
    try:
        return [word for word in lexer if word.startswith("--")]
    except ValueError:
        raise ValueError("QTWEBENGINE_CHROMIUM_FLAGS 引号未闭合，请检查启动参数。") from None


def decide(saved, argv, unexpected=0, failures=0, *, flags="", vsync=False):
    """返回界面可公开的决策和私有启动参数。外部显式 GPU 开关整组优先。"""
    saved = saved if saved in MODES else "auto"
    cli = next((validate_mode(arg.partition("=")[2]) for arg in reversed(argv)
                if arg.startswith("--render-mode=")), None)
    mode = cli or saved
    source = "commandLine" if cli else "settings"
    tokens = _switches(flags)
    keys = {token.partition("=")[0] for token in tokens}
    extra = []
    if "--disable-gpu" in keys:
        mode, source = "software", "environment"
    elif "--disable-gpu-rasterization" in keys:
        mode, source = "compat", "environment"
    elif keys.intersection({"--enable-gpu", "--enable-gpu-rasterization", "--force-gpu-rasterization"}):
        mode, source = "standard", "environment"
    elif mode == "auto":
        mode = "standard"
        if unexpected >= 2 or failures >= 2:
            mode, source = "compat", "autoFallback"
    if source != "environment":
        if mode == "compat":
            extra.append("--disable-gpu-rasterization")
        elif mode == "software":
            extra.append("--disable-gpu")
    unlimited = "--disable-frame-rate-limit" in keys
    if not unlimited and not vsync and mode != "software" and "--enable-frame-rate-limit" not in keys:
        extra.append("--disable-frame-rate-limit")
        unlimited = True
    if sys.platform == "win32" and "--enable-features" not in keys and not any(
        t.startswith("--disable-features=") and "FluentScrollbar" in t.split("=", 1)[1].split(",")
        for t in tokens
    ):
        extra.append("--enable-features=FluentScrollbar")
    notice = None
    if source == "autoFallback" or unexpected or failures >= 2:
        message = ("上次运行不太稳定，本次已临时使用兼容渲染。可重启恢复标准渲染。"
                   if source == "autoFallback" else "上次运行意外中断。如果再次遇到问题，可试试兼容渲染。")
        notice = dict(message=message, unexpectedExits=unexpected, rendererFailures=failures,
                      autoFallback=source == "autoFallback", dismissible=True)
    return dict(renderMode=saved, effectiveRenderMode=mode, renderSource=source,
                unlimited=unlimited, crashNotice=notice), " ".join(filter(None, [flags, *extra]))


class RenderSession:
    """退出中断只能在下次独占启动时推断。握手本身不算稳定，避免启动崩溃循环。"""

    def __init__(self, data, argv, *, smoke=False):
        self.path = None if smoke else data / "runtime-state.json"
        self.pref = data / "settings.json"
        prev = read_map(self.path, recover=True) if self.path else {}
        if prev.get("version") != __version__:
            prev = {}

        def counter(key):
            n = prev.get(key)
            return n if type(n) is int and n > 0 else 0

        exits = counter("unexpectedExits") + int(prev.get("phase") in ("starting", "running"))
        failures = counter("rendererFailures")
        saved = read_map(self.pref, recover=True).get("renderMode")
        self.info, self.flags = decide(saved, argv, exits, failures, flags=ORIGINAL_FLAGS or "",
                                       vsync=os.environ.get("UTATOMO_SYSTEM_VSYNC") == "1")
        self.state = dict(version=__version__, pid=os.getpid(), phase="starting",
                          effectiveMode=self.info["effectiveRenderMode"], unexpectedExits=exits,
                          rendererFailures=failures, autoFallback=self.info["renderSource"] == "autoFallback")
        if self.path:
            write_map(self.path, self.state)

    def install(self):
        os.environ[FLAGS] = self.flags

    def save(self, mode):
        update_settings(self.pref, renderMode=validate_mode(mode))
        self.info["renderMode"] = mode  # 实际模式要等下次启动才变。

    def _write(self):
        if self.path:
            try:
                write_map(self.path, self.state)
            except OSError:
                # 启动之后磁盘可能变满或短暂被占用；记录失败不能中断握手、重载或退出。
                LOG.exception("无法更新运行状态")

    def running(self):
        self.state["phase"] = "running"
        self._write()

    def renderer_failed(self):
        self.state["rendererFailures"] += 1
        self._write()

    def stable(self):
        if self.state["phase"] == "running":
            self.state.update(unexpectedExits=0, rendererFailures=0)
            self._write()

    def clean(self):
        # 主程序正常退出不算崩溃；若页面反复崩溃且尚未稳定，给下一次自动启动留一次信号。
        failures = self.state["rendererFailures"]
        self.state.update(phase="clean", unexpectedExits=0,
                          rendererFailures=failures if failures >= 2 and not self.state["autoFallback"] else 0)
        self._write()
