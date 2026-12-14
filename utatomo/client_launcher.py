"""网易云安装路径、便携配置和经用户确认的客户端重启。

此模块不依赖 Qt，耗时的进程枚举、退出等待由控制器放到工作线程。
只处理名称与完整路径均匹配的 cloudmusic.exe，不按镜像名批量杀进程。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import os
import re
from pathlib import Path
import subprocess as subprocess  # 保留现有启动器对 Popen 的测试替换入口。
import sys

import psutil

from .profile import read_map, update_settings
from .windows_job import start_independent

LOG = logging.getLogger(__name__)


def play_cloud_song(directory: str, song_id: str) -> None:
    """经现有本机直连通道发送播放动作，不启动程序、不激活窗口。

    --webcmd 会触发客户端 app/activeWindow；CREATE_NO_WINDOW 只能隐藏
    控制台，不能阻止它唤起已有 GUI。这里不再走启动协议或事后抢回焦点。
    普通 SMTC 没有按 ID 切歌接口，须由用户通过「连接客户端」启用直连。
    独立短连接在调用方的工作线程中使用，不与媒体轮询共享 WebSocket。
    """
    if not re.fullmatch(r"[1-9]\d{0,19}", str(song_id)):
        raise ValueError("网易云歌曲 ID 无效。")
    client_executable(directory)
    from .client import ClientConnection
    connection = ClientConnection()
    try:
        try:
            connection.connect()
        except Exception as exc:
            raise ValueError("后台切歌需要直连通道，请点击「连接客户端」完成连接后重试；不会唤起窗口切歌。") from exc
        connection.command("playSong", str(song_id))
    finally:
        connection.close()
        connection.http.close()


def client_executable(value: str | Path) -> Path:
    """接受安装目录或主程序；保存前检查真实文件，统一返回绝对路径。"""
    text = str(value).strip().strip('"')
    if not text:
        raise ValueError("请选择网易云音乐所在的文件夹。")
    path = Path(os.path.expandvars(text)).expanduser()
    if path.is_dir():
        path /= "cloudmusic.exe"
    if path.name.lower() != "cloudmusic.exe" or not path.is_file():
        raise ValueError("此路径下没有 cloudmusic.exe，请选择网易云音乐安装目录或主程序。")
    return path.resolve()


def client_version(directory):
    """只读已确认主程序的固定版本块；不加载、不运行客户端，也不用版本决定适配器。"""
    if sys.platform != "win32" or not directory:
        return ""
    try:
        path = str(client_executable(directory))
        api = ctypes.WinDLL("version")
        size = api.GetFileVersionInfoSizeW(path, None)
        if not size:
            return ""
        buffer = ctypes.create_string_buffer(size)
        block = ctypes.POINTER(wintypes.DWORD)()
        length = wintypes.UINT()
        if not api.GetFileVersionInfoW(path, 0, size, buffer):
            return ""
        # 旧版的构建号可能超过 65535，优先读字符串版本，避免固定块的 16 位截断。
        if api.VerQueryValueW(buffer, r"\VarFileInfo\Translation", ctypes.byref(block), ctypes.byref(length)):
            for n in range(length.value // 4):
                key = f"{block[n] & 65535:04x}{block[n] >> 16:04x}"
                text, count = ctypes.c_wchar_p(), wintypes.UINT()
                if api.VerQueryValueW(buffer, rf"\StringFileInfo\{key}\FileVersion",
                                      ctypes.byref(text), ctypes.byref(count)):
                    version = re.sub(r",\s*", ".", (text.value or "").strip())
                    if re.fullmatch(r"\d+(?:\.\d+){1,3}", version):
                        return version
        if (api.VerQueryValueW(buffer, "\\", ctypes.byref(block), ctypes.byref(length))
                and length.value >= 16 and block[0] == 0xFEEF04BD):
            return ".".join(map(str, (block[2] >> 16, block[2] & 65535, block[3] >> 16, block[3] & 65535)))
    except (OSError, ValueError):
        LOG.info("无法读取网易云文件版本。")
    return ""


def running_clients() -> list[psutil.Process]:
    """每次重新枚举，避免 process_iter 缓存保留已被复用的 PID 身份。"""
    psutil.process_iter.cache_clear()
    return [p for p in psutil.process_iter(["name"])
            if (p.info["name"] or "").lower() == "cloudmusic.exe"]


def detect_client() -> Path | None:
    """运行中的安装优先；再查 Windows App Paths / 卸载项和常见目录。

    注册表只提供候选路径，绝不执行其中的命令。每个候选都经过文件校验，
    因此旧卸载记录、失效路径或不可读进程不会阻止用户手动选择。
    """
    candidates = []
    for process in running_clients():
        try:
            candidates.append(process.exe())
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    if sys.platform == "win32":
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                for key, field in (
                    (r"Software\Microsoft\Windows\CurrentVersion\App Paths\cloudmusic.exe", ""),
                    (r"Software\Microsoft\Windows\CurrentVersion\Uninstall\CloudMusic", "InstallLocation"),
                    (r"Software\Microsoft\Windows\CurrentVersion\Uninstall\网易云音乐", "InstallLocation"),
                ):
                    try:
                        with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                            value, _ = winreg.QueryValueEx(handle, field)
                            if isinstance(value, str):
                                candidates.append(value)
                    except OSError:
                        continue
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "ProgramW6432"):
        if os.environ.get(key):
            candidates.append(Path(os.environ[key]) / "NetEase/CloudMusic")
    for candidate in candidates:
        try:
            return client_executable(candidate)
        except (ValueError, OSError):
            continue
    return None


class ClientSettings:
    """首次引导以成功保存为完成标记；取消引导仍可使用本地练唱。

    自动发现只预填，不静默确认。已保存但失效的目录保留给用户修正，
    不擅自改用另一份安装。写入采用同目录原子替换，失败时保留旧配置。
    """

    def __init__(self, data: Path):
        self.file = data / "settings.json"
        self.values = read_map(self.file, recover=True)
        saved = self.values.get("cloudMusicDirectory")
        self.confirmed = isinstance(saved, str) and bool(saved.strip())
        detected = None if self.confirmed else detect_client()
        self.directory = saved if self.confirmed else str(detected.parent) if detected else ""
        self.version = client_version(self.directory) if self.confirmed else ""

    def save(self, value: str) -> None:
        exe = client_executable(value)
        try:
            values = update_settings(self.file, defaults=self.values, cloudMusicDirectory=str(exe.parent))
        except OSError as exc:
            raise ValueError("路径保存失败，请检查软件所在目录的写入权限。") from exc
        self.values, self.directory, self.confirmed = values, str(exe.parent), True
        self.version = client_version(self.directory)


def matching_processes(exe: Path) -> list[psutil.Process]:
    """发现另一安装实例或无读取权限时停止，避免重启到错误客户端。"""
    matches = []
    for process in running_clients():
        try:
            actual = Path(process.exe()).resolve()
            if actual != exe:
                raise ValueError(f"正在运行的网易云位于 {actual.parent}，与设置路径不同。请先在设置中选择该目录，或完整退出该客户端。")
            matches.append(process)
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            raise ValueError("无法读取网易云进程。请手动完整退出网易云后重新连接。") from exc
    return matches


def prepare_client(directory: str) -> dict:
    exe = client_executable(directory)
    return {"exe": exe, "running": bool(matching_processes(exe))}


def request_close(processes: list[psutil.Process]) -> None:
    """向该安装实例的顶层窗口请求关闭，包括隐藏的托盘窗口。

    WM_CLOSE 可能只把网易云缩到托盘，所以控制器说明会结束后台进程。
    PostMessage 是异步请求，不让无响应的客户端阻塞工作线程。
    """
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    by_pid = {p.pid: p for p in processes}

    @callback_type
    def close_window(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        process = by_pid.get(pid.value)
        if process and process.is_running():
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        return True

    user32.EnumWindows(close_window, 0)


def launch_client(directory: str, restart: bool = False) -> dict:
    """执行前再次校验路径和进程；只有明确确认过的请求允许结束进程。

    检查后才出现的实例也需要弹窗，不能因检测与启动之间的竞态跳过确认。
    psutil 的 terminate 校验进程身份，避免 PID 复用后结束无关进程。
    """
    plan = prepare_client(directory)
    exe = plan["exe"]
    processes = matching_processes(exe)
    if processes and not restart:
        return {"confirmation": True, "directory": str(exe.parent)}
    try:
        if processes:
            request_close(processes)
            _, alive = psutil.wait_procs(processes, timeout=4)
            for process in alive:
                try:
                    process.terminate()
                except psutil.NoSuchProcess:
                    pass
            _, alive = psutil.wait_procs(alive, timeout=5)
            if alive or matching_processes(exe):
                raise ValueError("网易云尚未完全退出，请从托盘完整退出后重试连接。")
        start_independent(
            [str(exe), "--remote-debugging-port=9222", "--remote-debugging-address=127.0.0.1"],
            cwd=str(exe.parent),
        )
    except psutil.AccessDenied as exc:
        raise ValueError("没有权限关闭网易云。请手动从托盘完整退出后重新连接。") from exc
    except OSError as exc:
        raise ValueError(f"网易云启动失败，请检查安装路径和执行权限：{exc}") from exc
    return {"confirmation": False}
