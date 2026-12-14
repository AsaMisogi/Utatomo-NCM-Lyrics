"""直连和 Windows GSMTC 共用一个事件循环；WinRT 对象不跨线程使用。"""

from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import logging
import threading
import time
from collections import deque

from .client import ClientConnection

LOG = logging.getLogger(__name__)


def target(state):
    """指令绑定到用户看到的那次连接和那首歌，不能到执行时再猜用哪个播放器。"""
    return state.get("transport"), state.get("connection_id"), state.get("identity")


def _identity(media):
    return f"{media.title}|{media.artist}|{media.album_title}"


class CloudMedia:
    def __init__(self, emit):
        self.emit = emit
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name="netease-media", daemon=True)
        self.session = None
        self.session_id = 0
        self.state = {}
        self.stopping = False
        self.commands = deque()
        self.worker = self.watcher = None
        self.client = ClientConnection()
        # WebSocket 的收发始终串行；探测端口时事件循环仍可独立采集 SMTC。
        self.client_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="cloud-client")
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.command_lock = asyncio.Lock()
        initialized = False
        try:
            try:
                from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
                init_apartment(ApartmentType.MULTI_THREADED)
                initialized = True
            except (ImportError, OSError, RuntimeError):
                LOG.exception("WinRT 初始化失败，仍尝试直连。")
            self.watcher = self.loop.create_task(self._watch(initialized))
            self.loop.run_until_complete(self.watcher)
        except asyncio.CancelledError:
            pass
        finally:
            pending = asyncio.all_tasks(self.loop)
            for task in pending:
                task.cancel()
            self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self.session = None
            self.loop.close()
            if initialized:
                try:
                    uninit_apartment()
                except (OSError, RuntimeError):
                    LOG.exception("WinRT 释放失败")

    def _publish(self, state):
        if target(state) != target(self.state):
            self.commands.clear()
        self.state = state
        if not self.stopping:
            self.emit("cloud", state)

    async def _watch(self, initialized):
        manager = None
        if initialized:
            try:
                from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
                manager = await Manager.request_async()
            except Exception:
                LOG.exception("Windows 媒体会话不可用")
        probe = None
        last_error = ""
        while not self.stopping:
            try:
                if probe is None and time.monotonic() >= self.client.retry_after:
                    probe = self.loop.run_in_executor(self.client_pool, self.client.poll)
                if probe is not None:
                    # 仅已建立的直连可以等一整帧响应，初次/重连探测不能卡住 SMTC。
                    await asyncio.wait([probe], timeout=.4 if self.state.get("transport") == "client" else .02)
                    if probe.done():
                        direct, probe = probe.result(), None
                        if direct:
                            self.session = None
                            self._publish(direct)
                            await asyncio.sleep(.1)
                            continue
                self._publish(await self._smtc(manager))
                last_error = ""
            except Exception as exc:
                if str(exc) != last_error:
                    LOG.warning("网易云媒体会话：%s", exc)
                    last_error = str(exc)
                self.session = None
                self._publish(dict(connected=False, message="网易云媒体会话暂时不可用，正在重新连接。"))
            await asyncio.sleep(.25)

    async def _smtc(self, manager):
        sessions = manager.get_sessions() if manager else []
        session = next((s for s in sessions if any(name in s.source_app_user_model_id.lower()
                        for name in ("cloudmusic", "netease", "orpheus"))), None)
        if session is None:
            self.session = None
            return dict(connected=False, message="未发现网易云媒体会话。请在网易云播放歌曲，并开启系统媒体控制（SMTC）。")
        if session != self.session:
            self.session_id += 1
        self.session = session
        media = await session.try_get_media_properties_async()
        timeline = session.get_timeline_properties()
        info = session.get_playback_info()
        playing = int(info.playback_status) == 4
        position = timeline.position.total_seconds() * 1000
        duration = timeline.end_time.total_seconds() * 1000
        rate = info.playback_rate or 1.0
        has_timeline = duration > 0 and timeline.last_updated_time.year > 2000
        if playing and has_timeline:
            elapsed = (dt.datetime.now(dt.timezone.utc) - timeline.last_updated_time).total_seconds()
            position += max(0, elapsed) * 1000 * rate
        position = max(0, min(position, duration) if duration > 0 else position)
        controls = info.controls
        return dict(connected=True, title=media.title, artist=media.artist, album=media.album_title,
                    identity=_identity(media), position=round(position), duration=round(duration), playing=playing,
                    canSeek=controls.is_playback_position_enabled, canPlay=controls.is_play_pause_toggle_enabled,
                    canRate=controls.is_playback_rate_enabled, hasTimeline=has_timeline, rate=rate,
                    sample=time.monotonic(), transport="smtc", connection_id=self.session_id)

    def command(self, command, value=0, *, source=None, loop_request=None):
        if self.stopping or not self.loop.is_running():
            self.emit("error", {"message": "网易云媒体会话尚未连接。"})
            return
        expected = target(self.state if source is None else source)
        self.loop.call_soon_threadsafe(self._enqueue, command, value, expected, loop_request)

    def clear_commands(self):
        """用户切去本地来源时，远端本身可能没切歌，也必须清掉尚未发送的拖动。"""
        if not self.stopping and self.loop.is_running():
            self.loop.call_soon_threadsafe(self.commands.clear)

    def play_song(self, song_id, source):
        """由曲库启动线程等待派发结果。已直连时复用当前页面，不能再选另一张播放页。"""
        if self.stopping or not self.loop.is_running():
            raise ValueError("客户端连接已断开，请重新连接。")
        future = asyncio.run_coroutine_threadsafe(self._command("playSong", song_id, target(source)), self.loop)
        try:
            sent = future.result(timeout=5)
        except TimeoutError as exc:
            future.cancel()
            raise ValueError("网易云未及时回应切歌，请检查客户端连接。") from exc
        if not sent:
            raise ValueError("客户端或歌曲已经切换，请重试。")

    def _enqueue(self, name, value, expected, loop_request=None):
        if self.stopping or target(self.state) != expected:
            return
        # 只有相邻、同源、尚未执行的普通拖动可以合并。播放意图和循环确认都是边界。
        if name == "seek" and loop_request is None and self.commands:
            last = self.commands[-1]
            if last[0] == "seek" and last[2:] == (expected, None):
                self.commands.pop()
        self.commands.append((name, value, expected, loop_request))
        if self.worker is None or self.worker.done():
            self.worker = self.loop.create_task(self._drain())

    async def _drain(self):
        while self.commands and not self.stopping:
            name, value, expected, request = self.commands.popleft()
            try:
                await self._command(name, value, expected)
            except Exception as exc:
                if not self.stopping and target(self.state) == expected:
                    self.emit("error", dict(message=f"网易云控制失败：{exc}", loopRequest=request,
                                             target=expected))

    async def _command(self, command: str, value: float, expected=None):
        async with self.command_lock:
            if expected is not None:
                if target(self.state) != expected or self.stopping or (not expected[2] and command != "playSong"):
                    return
                if expected[0] == "client":
                    await self.loop.run_in_executor(self.client_pool, self.client.command,
                                                    command, value, expected[2], expected[1])
                    return True
                if expected[0] != "smtc" or expected[1] != self.session_id:
                    return
            session = self.session
            if session is None:
                raise ValueError("请先在网易云播放歌曲。")

            async def still_current():
                if expected is None:
                    return True
                media = await session.try_get_media_properties_async()
                return (not self.stopping and session == self.session and target(self.state) == expected
                        and _identity(media) == expected[2])

            if not await still_current():
                return
            if command == "toggle":
                success = await session.try_toggle_play_pause_async()
            elif command == "pause":
                success = await session.try_pause_async()
            elif command in ("seek", "seekAndPlay"):
                success = await session.try_change_playback_position_async(int(value * 10000))
                if success and command == "seekAndPlay" and await still_current():
                    success = await session.try_play_async()
            elif command == "rate":
                success = await session.try_change_playback_rate_async(value)
            else:
                raise ValueError("未知播放指令")
            if not success:
                raise ValueError("当前网易云版本未接受该控制，请使用本地模式进行精细练唱。")

    def diagnose(self):
        info = self.client.diagnose()
        state = self.state
        if state.get("transport") == "smtc":
            info.update({k: state[k] for k in ("transport", "connected", "connection_id", "canPlay", "canSeek", "hasTimeline")})
        return info

    def close(self):
        if self.stopping:
            return
        self.stopping = True
        if self.watcher and self.loop.is_running():
            self.loop.call_soon_threadsafe(self.watcher.cancel)
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            LOG.warning("媒体线程未及时退出")
        self.client_pool.submit(self.client.close)
        self.client_pool.submit(self.client.http.close)
        self.client_pool.shutdown(wait=False)
