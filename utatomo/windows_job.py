"""让 Windows 回收咏伴的 WebEngine 进程；外部播放器、更新和重启不属于这棵进程树。"""

import ctypes as c
import logging
import subprocess
import sys
from ctypes import wintypes as w

from .rendering import clean_child_env

LOG = logging.getLogger(__name__)
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x0800
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_job = None


class _BasicLimits(c.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", c.c_int64), ("PerJobUserTimeLimit", c.c_int64),
        ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", c.c_size_t),
        ("MaximumWorkingSetSize", c.c_size_t), ("ActiveProcessLimit", w.DWORD),
        ("Affinity", c.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD),
    ]


class _ExtendedLimits(c.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits), ("IoInfo", c.c_uint64 * 6),
        ("ProcessMemoryLimit", c.c_size_t), ("JobMemoryLimit", c.c_size_t),
        ("PeakProcessMemoryUsed", c.c_size_t), ("PeakJobMemoryUsed", c.c_size_t),
    ]


def _kernel():
    api = c.WinDLL("kernel32", use_last_error=True)
    for name, result, args in (
        ("CreateJobObjectW", w.HANDLE, [w.LPVOID, w.LPCWSTR]),
        ("SetInformationJobObject", w.BOOL, [w.HANDLE, c.c_int, w.LPVOID, w.DWORD]),
        ("GetCurrentProcess", w.HANDLE, []),
        ("AssignProcessToJobObject", w.BOOL, [w.HANDLE, w.HANDLE]),
        ("IsProcessInJob", w.BOOL, [w.HANDLE, w.HANDLE, c.POINTER(w.BOOL)]),
        ("CloseHandle", w.BOOL, [w.HANDLE]),
    ):
        function = getattr(api, name)
        function.restype, function.argtypes = result, args
    return api


def install_job():
    global _job
    if sys.platform != "win32" or _job:
        return
    api = _kernel()
    # NULL 安全属性创建的匿名句柄默认不可继承。成功后不能在清理阶段主动关闭：
    # 主进程自己也在 Job 内，最后一个句柄应由内核在进程真正退出时回收。
    handle = api.CreateJobObjectW(None, None)
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK
    if (handle and api.SetInformationJobObject(handle, 9, c.byref(limits), c.sizeof(limits))
            and api.AssignProcessToJobObject(handle, api.GetCurrentProcess())):
        _job = handle
        return
    LOG.warning("无法加入 Windows Job（错误 %s），继续使用正常退出清理。", c.get_last_error())
    if handle:
        api.CloseHandle(handle)


def _in_job():
    if _job:
        return True
    if sys.platform != "win32":
        return False
    api = _kernel()
    active = w.BOOL()
    if not api.IsProcessInJob(api.GetCurrentProcess(), None, c.byref(active)):
        raise c.WinError(c.get_last_error())
    return bool(active.value)


def independent_process_kwargs(creationflags=0):
    if _in_job():
        creationflags |= CREATE_BREAKAWAY_FROM_JOB
    return dict(creationflags=creationflags, env=clean_child_env())


def start_independent(args, *, cwd, creationflags=0, restart=False):
    options = independent_process_kwargs(creationflags)
    if restart:
        options["env"]["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        return subprocess.Popen(args, cwd=cwd, **options)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 5 or not options["creationflags"] & CREATE_BREAKAWAY_FROM_JOB:
            raise
        # 宿主的外层 Job 可能禁止逃逸。只有未安装咏伴自己的生命周期限制时，
        # 才能退回宿主原有行为；绝不能把更新助手放进即将被回收的 Job。
        if _job:
            raise PermissionError("系统未允许独立启动，请退出咏伴后从可写目录直接运行。") from exc
        LOG.warning("宿主拒绝 breakaway，未启用咏伴 Job，按宿主原有规则启动。")
        options["creationflags"] = creationflags
        return subprocess.Popen(args, cwd=cwd, **options)
