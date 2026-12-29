"""桌面窗口、播放控制和后台任务协调。

GUI 线程只处理窗口和 QMediaPlayer；词法分析在单独线程串行执行，
网络任务使用独立线程池。每次换歌增加 generation，旧请求返回时自动
丢弃，防止快速切歌时将上一首歌词绘制到当前歌曲上。
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import logging.handlers
import os
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import psutil
import shiboken6

from . import diagnostics
from .rendering import RenderSession, validate_mode
from .windows_job import install_job, start_independent
from .client import UNSUPPORTED

from PySide6.QtCore import QObject, QTimer, QUrl, Signal, Slot, QLockFile, Qt, QSaveFile, QIODevice
from PySide6.QtGui import QDesktopServices, QIcon, QFontDatabase
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow as QMainWindow, QMessageBox

from .line_edits import apply_text, annotate_edit, edit_fields
from .lyric_export import FORMATS, capture_score, build_export
from .desktop import MainWindow, Desktop, startup
from .portable_updates import PortableUpdates
from .profile import apply_pending, export_backup, stage_backup, read_map, write_map, probe_writable, update_settings
from .language import Annotator
from .lyrics import align_translation, align_pronunciation, parse_lyrics, read_text
from .media import CloudMedia, target
from .services import Services
from .matching import rank_songs, normalize
from . import __version__
from .updates import check_update, REPOSITORY_URL, RELEASES_URL
from .client_launcher import ClientSettings, client_executable, prepare_client, launch_client, play_cloud_song
from .library import LibraryStore, local_track, cloud_track

ROOT = Path(__file__).resolve().parent.parent
WRITABLE_ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else ROOT
DATA = WRITABLE_ROOT / "data"
LOG = logging.getLogger(__name__)


def __getattr__(name):
    # 既有离线验收脚本仍可 from utatomo.app import LocalPage, PracticeWebView。
    # 单独导入 Bridge 不会触碰 WebEngine，也不会污染启动者的 Chromium 参数。
    if name in ("LocalPage", "PracticeWebView"):
        from . import scroll_input
        return getattr(scroll_input, name)
    raise AttributeError(name)


class Bridge(QObject):
    event = Signal(str, str)
    incoming = Signal(str, object)

    def __init__(self, window, render_session=None):
        super().__init__(window)
        self.window = window
        self.render_session = render_session
        self.recovery = None
        self.restart_child = None
        self.lyric_info = {}
        self.direct_search = None
        self.mode = "cloud"
        self.generation = 0
        self.score_generation = 0
        self.score_context = None
        self.lines = []
        self.export_score = None
        self.lyric_credit = ("练唱谱", "", 0)
        self.metadata = {
            "title": "等待音乐响起",
            "artist": "在网易云播放歌曲，或打开本地音频",
        }
        self.identity = ""
        self.cloud_sample_time = time.monotonic()
        self.cloud_state = {"connected": False}
        self.ready = False
        self.loop_region = None
        self.last_loop_seek = 0
        self.loop_pending = None
        self.loop_failures = self.loop_request = 0
        self.lyric_offset = 0
        self.audio_path = None
        self.last_history_key = ""
        self.library_query = {"view": "recent", "source": "all"}
        self.library_error = ""
        self.cloud_play_request = None
        try:
            self.library = LibraryStore(DATA)
        except (OSError, ValueError, sqlite3.Error) as exc:
            # 曲库损坏或目录只读时不创建空库覆盖它，本地练唱及同步仍可继续。
            self.library = None
            self.library_error = f"曲库无法打开：{exc}。请退出后备份 data/library.sqlite3 并检查目录权限。"
            LOG.exception("曲库打开失败")
        self.song_id = None
        self.candidates = []
        self.versions = []
        self.selected_version = ""
        self.auto_candidates = []
        self.language_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="reading"
        )
        self.network_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=3, thread_name_prefix="network"
        )
        self.launch_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="client-launch"
        )
        # 更新属于应用级任务，使用独立队列，不受切歌取消和歌词请求拥塞影响。
        self.update_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="update"
        )
        self.portable = (PortableUpdates(self, WRITABLE_ROOT, DATA, __version__)
                         if getattr(sys, "frozen", False) else None)
        self.update_started = False
        self.update_busy = False
        self.update_manual = False
        self.update_url = ""
        self.closing = False
        self.practice = read_map(DATA / "practice.json", recover=True)
        self.desktop = None
        self.annotator = None
        self.pending = []
        self.services = Services(DATA)
        self.client_settings = ClientSettings(DATA)
        self.client_busy = False
        self.client_confirmation = None
        self.client_deadline = 0
        self.client_timer = QTimer(self)
        self.client_timer.setInterval(500)
        self.client_timer.timeout.connect(self._check_client_connection)
        self.incoming.connect(self._receive)
        self.chime_player = None
        self.chime_audio = None
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.8)
        self.player.setAudioOutput(self.audio)
        self.player.errorOccurred.connect(
            lambda error, message: self.send(
                "error", {"message": "音频播放失败：" + message}
            )
        )
        self.player.mediaStatusChanged.connect(self._media_status)
        # 验收只播临时本地示例，完全不探测用户客户端。
        self.cloud = None if "--smoke-test" in sys.argv else CloudMedia(self._incoming)
        self.timer = QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self.last_state_time = 0
        self.last_local_sample = None

    def _incoming(self, kind, data):
        if not self.closing:
            self.incoming.emit(kind, data)

    def send(self, kind: str, data):
        if self.ready and not self.closing:
            if kind in ("loop", "mode", "cloud", "playback") or (kind == "error" and data.get("operation") == "loop"):
                data = dict(data, loopMinMs=self._loop_minimum())
            if kind == "cloud":
                data["clientVersion"] = self.client_settings.version
            if kind in ("lyrics", "segmentsSaved"):
                self.score_generation = self.generation
                data = dict(data, generation=self.generation)
            if kind == "lyrics":
                # 手选的歌词可能与正在播放的音频不同；署名随可见谱面一起更新。
                data["lyricCredit"] = self.lyric_credit
            self.event.emit(kind, json.dumps(data, ensure_ascii=False))

    def _work(self, pool, kind, function, generation=None, extra=None):
        """工作线程只产出数据；Qt 信号将处理重新送回主线程。"""
        future = pool.submit(function)
        # 客户端启动不属于歌曲请求；切歌不能取消尚在排队的启动或重启。
        if pool not in (self.launch_pool, self.update_pool) and not kind.startswith("library") and kind != "lyricExport":
            self.pending = [item for item in self.pending if not item.done()]
            self.pending.append(future)

        def completed(task):
            if getattr(self, "closing", False):
                return
            try:
                self.incoming.emit(
                    "result",
                    {
                        "kind": kind,
                        "data": task.result(),
                        "generation": generation,
                        "extra": extra,
                    },
                )
            except concurrent.futures.CancelledError:
                pass
            except Exception as exc:
                LOG.exception("%s 任务失败", kind)
                self.incoming.emit(
                    "result",
                    {
                        "kind": "failure",
                        "data": {"message": str(exc), "task": kind},
                        "generation": generation,
                        "extra": extra,
                    },
                )

        future.add_done_callback(completed)

    def _reading_scope(self):
        if self.song_id:
            return "netease:" + str(self.song_id)
        if self.mode == "local":
            return "local:" + str(self.audio_path or "")
        return "cloud:" + self.identity

    def _enrich(self, lines, scope=""):
        if self.annotator is None:
            self.annotator = Annotator(DATA)
        return self.annotator.enrich(lines, scope)

    @Slot(bool, str, str)
    def setFrameTheme(self, dark, background, text):
        """网页和原生标题栏使用同一色板，不写第二份主题配置。"""
        if self.closing:
            return
        from .window_frame import apply_frame_theme
        apply_frame_theme(self.window, dark, background, text)

    @Slot()
    def initialize(self):
        if getattr(self, "closing", False):
            return
        self.ready = True
        if getattr(self, "recovery", None):
            self.recovery.ready()
        self.last_local_sample = None
        if getattr(self,"desktop",None):
            self.desktop.report()
        if (DATA/"restored-display.json").exists():
            restored=read_map(DATA/"restored-display.json", recover=True)
            if type(restored.get("startup")) is bool: startup(restored.pop("startup"))
            self.send("restoreDisplay", restored)
        self.send("mode", {"mode": self.mode})
        self.send("track", self.metadata)
        self.send("cloud", self.cloud_state)
        self._send_client_settings(setup=not self.client_settings.confirmed and "--smoke-test" not in sys.argv)
        self.send("clientStatus", {"busy": self.client_busy})
        self._send_versions()
        if self.lines:
            self.send("lyrics", {"lines": self.lines, **self.lyric_info})
        if getattr(self, "render_session", None):
            self.report_display()
            self.send("loop", dict(enabled=self.loop_region is not None, region=self.loop_region))
            self.send("practiceState", dict(lyricOffset=self.lyric_offset, lyricCredit=self.lyric_credit,
                                            loopRegion=self.loop_region, loopMinMs=self._loop_minimum()))
            if self.mode == "local":
                self.send("playback", self._local_sample())
            if self.client_confirmation:
                self._confirm_client_restart(self.client_confirmation)
        LOG.info("界面已连接；数据目录：%s", DATA)
        self.send("appVersion", {"version": __version__})
        if getattr(self, "portable", None):
            self.portable.report()
            # 只有新版页面完成 WebChannel 握手才给助手回执；文件名只允许本目录的更新任务。
            ack = update_receipt()
            if ack and not ack.exists():
                temp = ack.with_suffix(".tmp")
                temp.write_text(__version__, encoding="utf8")
                temp.replace(ack)
        # Qt 提供本机可用字体族，前端不扫描文件或请求联网字体。
        self.send("lyricFonts", {"families": QFontDatabase.families()})
        self._send_library()
        # WebChannel 已就绪再检查，保证结果可以送达；一个进程只自动检查一次。
        if not self.update_started and "--smoke-test" not in sys.argv:
            self.update_started = True
            self._check_update(manual=False)

    def _display_info(self):
        handle = self.window.windowHandle()
        screen = handle.screen() if handle else None
        rate = screen.refreshRate() if screen else 60
        return dict(self.render_session.info, refreshRate=round(rate or 60, 2))

    def report_display(self, *_):
        self.send("displayInfo", self._display_info())

    def _restart(self, mode=None):
        if self.restart_child or self.closing:
            return
        args = [a for a in sys.argv[1:] if not a.startswith("--render-mode=") and a != "--wait-for-lock"]
        if mode is not None:
            args.append("--render-mode=" + validate_mode(mode))
        entry = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(ROOT / "main.py")]
        # 新实例先等待本实例正常收尾释放锁；启动失败则原实例连同锁一起保留。
        child = start_independent([*entry, *args, "--wait-for-lock"], cwd=WRITABLE_ROOT, restart=True)
        if child.poll() is not None:
            raise ValueError("新实例未能启动，已保留当前窗口。")
        self.restart_child = child
        QApplication.exit(0)

    def _check_update(self, manual=True):
        """合并重复点击；手动加入启动检查时，仍显示这次检查的完整结果。"""
        if self.closing:
            return
        if getattr(self, "portable", None):
            self.portable.check(manual)
            return
        self.update_manual = self.update_manual or manual
        if self.update_busy:
            return
        self.update_busy = True
        self.send("updateStatus", {"busy": True})
        self._work(self.update_pool, "update", check_update)

    def _finish_update(self, data):
        if self.closing:
            return
        self.update_busy = False
        manual, self.update_manual = self.update_manual, False
        self.update_url = data.get("url", "") if data["status"] == "available" else ""
        self.send("updateStatus", {"busy": False})
        if data["status"] == "error":
            LOG.warning("检查更新：%s", data["message"])
        # 自动检查只在发现更新时打扰用户；手动检查始终给出成功或失败反馈。
        if manual or data["status"] == "available":
            self.send("updateResult", {**data, "manual": manual})

    @Slot(str, str)
    def action(self, name, raw):
        if self.closing:
            return
        try:
            value = json.loads(raw or "null")
            self._action(name, value)
        except Exception as exc:
            LOG.exception("操作失败：%s", name)
            kind = (
                "clientPathError"
                if name == "saveClientPath"
                else "libraryError"
                if name.startswith("library")
                else "error"
            )
            self.send(kind, {"message": str(exc), "operation": name})

    def _action(self, name, value):
        if name == "setRenderMode":
            self.render_session.save(value)
            self.report_display()
            self.send("renderModeSaved", {"renderMode": value, "restartRequired": True})
        elif name == "restartApp":
            self._restart(value)
        elif name == "openLogsDir":
            open_logs()
        elif name == "jsError":
            diagnostics.js_error(value)
        elif name in ("getDiagnostics", "exportDiagnostics"):
            report = diagnostics.report({**self._display_info(), **self.render_session.state},
                                        self.cloud.diagnose() if self.cloud else {}, self.client_settings.version)
            if name == "getDiagnostics":
                self.send("diagnostics", report)
            else:
                path, _ = QFileDialog.getSaveFileName(self.window, "导出脱敏诊断", "Utatomo-diagnostics.json", "JSON (*.json)")
                if path:
                    write_map(Path(path), report)
                    self.send("notice", {"message": "已导出脱敏诊断。", "operation": name})
        elif name == "desktopOption":
            try:
                self.desktop.change(value[0], value[1])
            except Exception:
                # 保存失败时把控件恢复到最后一次成功状态。
                self.desktop.report()
                raise
        elif name == "displayRestored":
            (DATA / "restored-display.json").unlink(missing_ok=True)
        elif name == "desktopLine":
            if self.desktop and self.lines and self.lines[0]["start"] is None:
                self.desktop.manual = max(0, min(len(self.lines) - 1, int(value)))
                self.desktop.tick()
        elif name == "saveSegments":
            idx = int(value["index"])
            if not 0 <= idx < len(self.lines) or value["generation"] != self.generation:
                raise ValueError("歌词已改变，请重新选择。")
            line = self.lines[idx]
            fields = edit_fields(line, value)
            key = self._segment_key(line, idx)
            edited = apply_text(line, fields)
            self.generation += 1
            scope = self._reading_scope()

            # 只在语言线程生成改写后的注音；回到 GUI 线程验证歌曲仍一致后才提交。
            self._work(
                self.language_pool,
                "lineEdited",
                lambda: annotate_edit(self.annotator, edited, scope),
                self.generation,
                {"index": idx, "key": key, "fields": fields, "picked": value.get("picked")},
            )
        elif name == "editSegments":
            # 右键命中的是当时屏幕上的行；切歌或换版本后不把同一行号解释为新歌词。
            target = value if isinstance(value, dict) else {}
            if target and (target.get("generation") != self.score_generation or
                           self.score_context != (self._reading_scope(), self.selected_version)):
                raise ValueError("歌词已改变，请重新选择要编辑的句子。")
            self.send(
                "segmentEditor",
                dict(
                    generation=self.generation,
                    index=target.get("index", value if isinstance(value, int) else None),
                    tab=target.get("tab", "words"),
                    picked=target.get("picked"),
                ),
            )
        elif name == "copyLyric":
            if value.get("generation") != self.score_generation or not 0 <= value["index"] < len(self.lines):
                raise ValueError("歌词已改变，请重新选择。")
            QApplication.clipboard().setText(self.lines[value["index"]]["text"])
            self.send("notice", {"message": "已复制本句原文。"})
        elif name == "openLyricExport":
            # 从当前可见的行取快照，导出不依赖文件、网络或正在播放的客户端。
            title, artist, duration = self.lyric_credit
            score = capture_score(self.lines, title, artist, duration or (
                self.player.duration() if self.mode == "local" else 0))
            self.export_score = score
            self.send("exportOpened", {**self._export_location(),
                                       "title": score.title, "lines": [r["text"] for r in score.lines],
                                       "hasNotes": any(r["segments"].get("notes") for r in score.lines),
                                       "timed": all(r["start"] is not None for r in score.lines)})
        elif name == "resetExportDir":
            update_settings(DATA / "settings.json", exportDir="")
            self.send("exportLocation", self._export_location())
        elif name == "closeLyricExport":
            self.export_score = None
        elif name == "saveLyricExport":
            score = self.export_score
            if score is None:
                raise ValueError("请重新打开歌词导出窗口。")
            # 图片排版和压缩可能较久。任务只读取快照，不占用播放或注音线程。
            self._work(self.network_pool, "lyricExport", lambda: build_export(score, value),
                       extra={"score": score})
        elif name in ("backupExport", "backupImport"):
            if name == "backupExport":
                if not self.library:
                    raise ValueError(self.library_error)
                path, _ = QFileDialog.getSaveFileName(
                    self.window, "导出咏伴备份", "咏伴备份.zip", "备份 (*.zip)"
                )
                if path:
                    export_backup(
                        Path(path),
                        DATA,
                        self.library.db,
                        dict(value, startup=startup()),
                    )
                    self.send("backupNotice", {"message": "备份已导出。"})
            else:
                path, _ = QFileDialog.getOpenFileName(
                    self.window, "导入咏伴备份", "", "备份 (*.zip)"
                )
                if (
                    path
                    and QMessageBox.question(
                        self.window,
                        "恢复备份",
                        "替换设置、曲库、歌词和注音修正（包括开机启动设置），并退出咏伴？下次打开即完成恢复。",
                        QMessageBox.Yes | QMessageBox.No,
                        QMessageBox.No,
                    )
                    == QMessageBox.Yes
                ):
                    stage_backup(Path(path), DATA)
                    QApplication.quit()
        elif name == 'pasteLyrics':
            self._import_text(str(value),'粘贴的歌词')
            self.send('pasteAccepted',{})
        elif name.startswith("library"):
            self._library_action(name, value)
        elif name == "mode":
            if value not in ("local", "cloud") or value == self.mode:
                return
            if self.mode == "local":
                self.player.pause()
            elif self.cloud:
                self.cloud.clear_commands()
            self.cloud_play_request = None
            self.mode = value
            self._clear_track()
            self.identity = ""
            self.metadata = {
                "title": "等待网易云播放" if value == "cloud" else "打开一首喜欢的歌",
                "artist": "支持 MP3 · FLAC · WAV · M4A · OGG"
                if value == "local"
                else "自动识别当前歌曲与歌词",
            }
            self.send("track", self.metadata)
            self.send("mode", {"mode": value})
            self._send_library()
            if value == "local" and self.audio_path:
                self._open_audio(self.audio_path)
            elif self._saved_versions():
                self.versions=self._saved_versions()
                self._select_version(self.versions[0]["id"])
        elif name == "openAudio":
            path, _ = QFileDialog.getOpenFileName(
                self.window,
                "选择本地歌曲",
                str(ROOT),
                "音频 (*.mp3 *.flac *.wav *.m4a *.ogg *.opus *.aac *.wma);;所有文件 (*)",
            )
            if path:
                self._open_audio(Path(path))
        elif name in ("openLyrics", "openTranslation"):
            path, _ = QFileDialog.getOpenFileName(
                self.window,
                "选择中文译文" if name == "openTranslation" else "选择歌词",
                str(self.audio_path.parent if self.audio_path else ROOT),
                "歌词 (*.lrc *.yrc *.txt);;所有文件 (*)",
            )
            if path:
                text = read_text(Path(path))
                if name == "openTranslation":
                    if not self.lines:
                        raise ValueError("请先加载原文歌词。")
                    self.generation += 1
                    align_translation(self.lines, text)
                    for version in self.versions:
                        if version["id"] == self.selected_version:
                            version["translation"] = text
                    selected=next((v for v in self.versions if v['id']==self.selected_version),None)
                    if selected: self._remember_import(dict(selected))
                    if self.desktop: self.desktop.last=None
                    self.send(
                        "lyrics", {"lines": self.lines, "source": "导入的中文译文"}
                    )
                else:
                    self._import_text(text, Path(path).name)
        elif name == "chime":
            self._play_chime()
        elif name == "toggle":
            if self.mode == "cloud":
                self.cloud.command("toggle", source=self.cloud_state)
            elif self.player.source().isEmpty():
                raise ValueError("请先打开本地音频。")
            elif self.player.isPlaying():
                self.player.pause()
            else:
                self.player.play()
        elif name in ("seek", "seekAndPlay"):
            position = max(0, int(value))
            if (
                self.loop_region
                and not self.loop_region[0] <= position < self.loop_region[1]
            ):
                self.loop_region = None
                self.send("loop", {"enabled": False})
            self._seek(position, play=name == "seekAndPlay")
        elif name == "rate":
            rate = float(value)
            if not 0.5 <= rate <= 1.5:
                raise ValueError("播放速度范围为 0.5–1.5 倍。")
            if self.mode == "cloud":
                self.cloud.command("rate", rate, source=self.cloud_state)
            else:
                self.player.setPlaybackRate(rate)
        elif name == "playerVolume":
            # 来源在一次拖动期间可能改变。不得把旧滑块写入新播放器。
            if value["mode"] != self.mode:
                return
            amount = value.get("percent")
            if amount is not None and (type(amount) is not int or not 0 <= amount <= 100):
                raise ValueError("音量范围为 0–100%。")
            context = {"mode":self.mode,"request":value["request"]}
            if self.mode == "local":
                if amount is not None: self.audio.setVolume(amount/100)
                self.send("playerVolume",{**context,"percent":round(self.audio.volume()*100)})
            else:
                from .mixer import cloud_level
                directory=self.client_settings.directory
                target=value.get("target")
                if amount is not None and not target: raise ValueError("请重新打开音量。")
                self._work(self.launch_pool,"playerVolume",lambda:cloud_level(directory,target,amount),extra=context)
        elif name == "volume":
            self.audio.setVolume(max(0, min(1, float(value))))
        elif name == "loop":
            if value is None:
                self.loop_region = self.loop_pending = None
            else:
                start, end = int(value[0]), int(value[1])
                minimum = self._loop_minimum()
                if start < 0 or end - start < minimum:
                    raise ValueError(f"当前播放来源循环至少为 {minimum} 毫秒。")
                if self.mode == "cloud" and not self.cloud_state.get("canSeek"):
                    raise ValueError("网易云没有开放跳转，请使用本地模式进行循环。")
                self._seek(start)
                self.loop_region = (start, end)
                self.loop_pending = None
                self.loop_failures = 0
                self.last_loop_seek = time.monotonic()
            self.send("loop", {"enabled": self.loop_region is not None, "region": self.loop_region})
        elif name == "search":
            query = str(value).strip()
            if not query:
                return
            match = re.search(r"(?:[?&]id=|^)(\d{1,20})(?:\D|$)", query)
            if match:
                self._fetch_lyrics(match[1])
            else:
                self.send("busy", {"message": "正在搜索歌曲…"})
                self._work(
                    self.network_pool,
                    "search",
                    lambda: self.services.search(query),
                    self.generation,
                )
        elif name == "selectSong":
            self.auto_candidates = []
            self._fetch_lyrics(str(value["id"]))
        elif name == "selectVersion":
            self._select_version(str(value))
        elif name == "practice":
            # 同步练唱直接使用客户端正在播放的音轨，与歌词候选 ID 无关。
            # 仅当客户端明确给出普通本地文件时，才可转入独立播放器。
            local = self.cloud_state.get("localAudio", "")
            if local and Path(local).is_file() and Path(local).suffix.lower() in (".mp3", ".flac", ".wav", ".m4a", ".ogg", ".aac"):
                lines, metadata, credit = self.lines, dict(self.metadata), self.lyric_credit
                position = self.cloud_state.get("position", 0)
                self._open_audio(Path(local))
                # _open_audio 可能触发同名歌词注音，作废该任务，保留用户当前版本。
                self.generation += 1
                # 切到独立播放器会清空曲目信息。恢复同一份谱面的署名和来源，
                # 否则导出或渲染进程重载后会把手选版本误写成“练唱谱”。
                self.lines, self.metadata, self.lyric_credit = lines, metadata, credit
                self.lyric_info = {"source": "客户端本地音频"}
                self.score_context = (self._reading_scope(), self.selected_version)
                self.player.setPosition(int(position))
                self.send("track", metadata)
                self.send("lyrics", {"lines": lines, **self.lyric_info})
            else:
                self.send("notice", {"message": "当前音频由网易云直接播放，可在下方播放、暂停、跳转和循环。独立变速练唱可打开本地音频。"})
        elif name == "connectCloud":
            self._launch_cloud()
        elif name == "confirmClientRestart":
            # 前端只能确认当前待处理请求，不能构造任意路径的重启操作。
            directory = self.client_confirmation
            if directory is None:
                return
            self.client_confirmation = None
            if value is not True:
                self._finish_client_connection()
                return
            self.send("busy", {"message": "正在关闭并重新启动网易云…"})
            self._work(self.launch_pool, "clientLaunch", lambda: launch_client(directory, restart=True))
        elif name == "saveClientPath":
            if self.client_busy:
                raise ValueError("客户端正在连接，请稍后修改路径。")
            if not isinstance(value, str):
                raise ValueError("请选择有效的网易云安装目录。")
            self.client_settings.save(value)
            self._send_client_settings(saved=True)
            self.send("notice", {"message": "网易云路径已保存，下次连接时使用。"})
        elif name == "chooseClientPath":
            if self.client_busy:
                return
            # 选择目录只修改输入框，点击保存后才更改持久配置。
            directory = QFileDialog.getExistingDirectory(
                self.window, "选择包含 cloudmusic.exe 的网易云音乐文件夹",
                self.client_settings.directory or str(WRITABLE_ROOT),
            )
            if directory:
                self.send("clientPathSelected", {"directory": directory})
        elif name == "copyKana":
            # 只允许本地字典复制一个平假名读音，不开放 WebEngine 的系统剪贴板权限。
            if not isinstance(value, str) or not re.fullmatch(r"[ぁ-ゖー]{1,128}", value):
                raise ValueError("请选择字典中的一个读音。")
            QApplication.clipboard().setText(value)
            self.send("kanaCopied", {"kana": value})
        elif name == "dictionary":
            if value.get("language") == "zh":
                self.send("dictionary", {"token": value, "source": "离线粤语读音",
                    "definitions": ["数字 1–6 表示粤语声调。特殊唱法可点击下方按钮修正；留空恢复词典读法。"]})
                return
            word, language = str(value["lemma"] or value["text"]), value["language"]
            self._work(
                self.network_pool,
                "dictionary",
                lambda: self.services.dictionary(word, language),
                extra=value,
            )
        elif name == "correct":
            # 兼容旧单词入口。和整句共用一份练唱稿，不能为改一个音而重新分词整首歌。
            if value.get("scope") != self._reading_scope():
                raise ValueError("歌词已切换，请重新选择需要修正的词。")
            for i, line in enumerate(self.lines):
                tokens = line.get("cantoneseTokens", line["tokens"])
                for j, token in enumerate(tokens):
                    if (all(token.get(k) == value.get(k) for k in ("lineKey", "tokenStart", "text"))
                            and token.get("readingSystem", "default") == value.get("readingSystem", "default")):
                        parts = list(line.get("segments", {}).get("parts") or
                                     [dict(text=t["text"], origin=n) for n, t in enumerate(tokens)])
                        parts[j] = dict(parts[j], reading=value["reading"])
                        return self._action("saveSegments", dict(
                            index=i, generation=self.generation, parts=parts, cuts=line.get("breaks", []),
                            readingSystem="jyutping" if "cantoneseTokens" in line else "default", picked=j))
            raise ValueError("歌词已切换，请重新选择需要修正的词。")
        elif name == "translate":
            if not self.lines:
                raise ValueError("请先加载歌词。")
            self.generation += 1
            snapshot = json.loads(json.dumps(self.lines))
            self.send("busy", {"message": "正在补充中文机译；首次请求需要联网…"})

            def translate():
                missing = [
                    line
                    for line in snapshot
                    if line["text"] and not line.get("translation")
                ]
                for start in range(0, len(missing), 12):
                    chunk = missing[start : start + 12]
                    translated = self.services.translate(
                        "\n".join(line["text"] for line in chunk)
                    ).splitlines()
                    if len(translated) != len(chunk):
                        translated = [
                            self.services.translate(line["text"]) for line in chunk
                        ]
                    for line, translation in zip(chunk, translated):
                        line["translation"] = translation
                        line["machineTranslation"] = True
                return snapshot

            self._work(self.network_pool, "translated", translate, self.generation)
        elif name == "offset":
            self.lyric_offset = max(-10000, min(10000, int(value)))
        elif name == "demo":
            self._open_audio(ROOT / "samples" / "practice.wav")
        elif name == "author":
            self._open_project_url("https://space.bilibili.com/315312")
        elif name == "website":
            self._open_project_url("https://utatomo.asogi.fun/")
        elif name == "android":
            self._open_project_url("https://github.com/AsaMisogi/Utatomo-Lyrics-Android")
        elif name == "github":
            self._open_project_url(REPOSITORY_URL)
        elif name == "checkUpdate":
            self._check_update()
        elif name == "updateSource" and self.portable:
            self.portable.set_source(value)
        elif name == "downloadPortable" and self.portable:
            self.portable.download()
        elif name == "restartUpdated" and self.portable:
            self.portable.restart()
        elif name == "updateBaidu":
            self._open_project_url("https://pan.baidu.com/s/1ZKFEDhp-ZP8Tc7GGMzRvMg?pwd=kzx8")
        elif name == "openUpdate":
            # 不接受前端传来的 URL，只打开本次检查得到的项目 Release。
            self._open_project_url(self.update_url or RELEASES_URL)
        elif name == "releases":
            self._open_project_url(RELEASES_URL)
        elif name == "dictionaryWeb":
            from urllib.parse import quote

            QDesktopServices.openUrl(
                QUrl(
                    "https://www.youdao.com/result?word="
                    + quote(str(value))
                    + "&lang=ja"
                )
            )
        elif name == "retry":
            self.identity = ""
        else:
            raise ValueError("未知操作：" + name)

    def _clear_track(self):
        self.last_local_sample = None
        for future in self.pending:
            future.cancel()  # 取消尚未开始的旧歌曲任务；已在途请求由 generation 隔离。
        self.generation += 1
        self.last_history_key = ""
        self.direct_search = None
        self.lyric_info = {}
        self.lyric_credit = ("练唱谱", "", 0)
        self.loop_pending = None
        self.lines = []
        self.loop_region = None
        self.lyric_offset = 0
        self.song_id = None
        self.candidates = []
        self.versions = []
        self.selected_version = ""
        self.auto_candidates = []
        self._send_versions()
        self.send("lyrics", {"lines": []})
        self.send("loop", {"enabled": False})
        self.send("reset", {})

    def _export_location(self):
        """目录可能来自另一台电脑的备份，或位于已拔出的移动盘。只在导出时检查。"""
        saved = read_map(DATA / "settings.json", recover=True).get("exportDir")
        choices = []
        if isinstance(saved, str) and saved and Path(saved).is_absolute():
            choices.append(Path(saved))
        if self.mode == "local" and self.audio_path:
            choices.append(self.audio_path.parent)
        for directory in choices:
            try:
                if directory.is_dir():
                    return {"exportDir": str(directory), "hasExportDir": bool(saved)}
            except (ValueError, OSError):
                continue  # 不可访问的旧目录不应妨碍本次另存为。
        return {"exportDir": str(WRITABLE_ROOT), "hasExportDir": bool(saved)}

    def _save_export(self, result):
        """保存窗口由用户决定目的地；取消可继续调选项，写入不完整时保留原文件。"""
        ext, stem, content = result
        label = "分页 PNG 图片压缩包" if ext == "zip" else FORMATS[ext]
        suggested = Path(self._export_location()["exportDir"]) / (stem + "." + ext)
        path, _ = QFileDialog.getSaveFileName(self.window, "保存" + label, str(suggested),
                                               f"{label} (*.{ext})")
        if not path:
            self.send("exportCancelled", {})
            return
        dest = QSaveFile(path)
        if not dest.open(QIODevice.OpenModeFlag.WriteOnly) or dest.write(content) != len(content) or not dest.commit():
            self.send("error", {"operation": "saveLyricExport", "message": "未能保存：" + dest.errorString()})
            return
        # 只有文件原子提交成功才改变偏好。此时即使偏好写入失败也不能报“导出失败”。
        result = {"name": Path(path).name}
        try:
            update_settings(DATA / "settings.json", exportDir=str(Path(path).absolute().parent))
        except OSError:
            LOG.warning("导出成功，但无法保存导出目录", exc_info=True)
            result["warning"] = "未能记住导出目录"
        self.send("exportSaved", result)

    def _current_library_track(self):
        """永远取音频的身份，不使用 self.song_id（它可能只是手选歌词版本）。"""
        if self.mode == "local" and self.audio_path:
            return local_track(self.audio_path, self.metadata.get("title", ""),
                               self.metadata.get("artist", ""), self.player.duration())
        if self.mode == "cloud" and self.identity and self.metadata.get("title"):
            return cloud_track(self.metadata)
        return None

    def _send_library(self):
        if self.library is None:
            self.send("libraryUnavailable", {"message": self.library_error})
            return
        try:
            result = self.library.query(self.library_query)
            current = self._current_library_track()
            if current:
                try:
                    current["favorite"] = bool(self.library.track(current["key"])["favorite"])
                except ValueError:
                    current["favorite"] = False
            self.send("library", {**result, "current": current, "options": self.library_query})
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.send("libraryError", {"message": "曲库读取失败：" + str(exc)})

    def _record_played(self):
        if self.library is None:
            return
        track = self._current_library_track()
        if not track or track["key"] == self.last_history_key:
            return
        # 每次进入一首歌只写一次，不把 10 Hz 快照、暂停/恢复及循环记成新播放。
        self.last_history_key = track["key"]
        try:
            self.library.played(track)
            self._send_library()
        except (OSError, sqlite3.Error) as exc:
            LOG.exception("保存最近播放失败")
            self.send("libraryError", {"message": "最近播放保存失败，请检查数据目录权限：" + str(exc)})

    def _library_action(self, name, value):
        if self.library is None:
            raise ValueError(self.library_error)
        value = value or {}
        if name == "libraryQuery":
            self.library_query = {k: value[k] for k in ("view", "source", "playlistId", "query", "page") if k in value}
        elif name == "libraryImport":
            playlist_id = str(value.get("playlistId") or "")
            paths, _ = QFileDialog.getOpenFileNames(self.window, "添加本地歌曲到曲库（可多选）",
                str(self.audio_path.parent if self.audio_path else WRITABLE_ROOT),
                "音频 (*.mp3 *.flac *.wav *.m4a *.ogg *.opus *.aac *.wma)")
            if not paths:
                return
            tracks = [local_track(Path(path)) for path in paths if Path(path).is_file()]
            self.library.add(tracks, playlist_id)
            self.send("libraryNotice", {"message": f"已添加 {len(tracks)} 首本地歌曲；重复曲目会自动合并。"})
        elif name == "librarySearch":
            query = str(value.get("query") or "").strip()
            if not query:
                raise ValueError("请输入歌名、歌曲 ID 或网易云歌曲链接。")
            # 歌曲 URL 仅提取数字；既不请求用户提供的地址，也不执行 URI 文本。
            match = re.fullmatch(r"\d{1,20}", query) or re.search(r"(?:[?&]id=|/song/)([1-9]\d{0,19})(?:[/?&#]|$)", query)
            if match:
                song_id = match[1] if match.lastindex else match[0]
                self._work(self.network_pool, "librarySearch", lambda: [self.services.song_detail(song_id)],
                           extra={"query": query})
            else:
                self._work(self.network_pool, "librarySearch", lambda: self.services.search(query),
                           extra={"query": query})
            return
        elif name == "libraryAddCloud":
            # 搜索结果回传只作为 ID，标题/歌手由服务重新确认，失败保留弹窗供重试。
            song_id = str(value.get("songId") or "")
            self._work(self.network_pool, "libraryResolve", lambda: self.services.song_detail(song_id),
                       extra={"playlistId": str(value.get("playlistId") or "")})
            return
        elif name == "libraryFavorite":
            key = str(value.get("key") or "")
            if not key:
                current = self._current_library_track()
                if current is None:
                    raise ValueError("请先打开或播放一首歌曲。")
                self.library.add([current])
                self.library.favorite(current["key"], value.get("enabled") is True)
            else:
                self.library.favorite(key, value.get("enabled") is True)
        elif name == "libraryCreatePlaylist":
            playlist_id = self.library.create_playlist(value.get("name", ""))
            if value.get("select") is True:
                self.library_query = {"view": "playlist", "playlistId": playlist_id,
                                      "source": self.library_query.get("source", "all")}
            self.send("playlistCreated", {"id": playlist_id})
        elif name == "libraryRenamePlaylist":
            self.library.rename_playlist(str(value.get("id")), value.get("name", ""))
        elif name == "libraryDeletePlaylist":
            self.library.delete_playlist(str(value.get("id")))
            if self.library_query.get("playlistId") == value.get("id"):
                self.library_query = {"view": "favorites", "source": self.library_query.get("source", "all")}
        elif name == "libraryMembership":
            if value.get("current") is True:
                current = self._current_library_track()
                if current is None or current["key"] != value.get("key"):
                    raise ValueError("当前歌曲已改变，请关闭选择器后重新加入歌单。")
                # 未播放过的本地音频也可加入，导入和成员关系在同一事务提交。
                self.library.add([current], str(value.get("playlistId")))
            else:
                self.library.membership(str(value.get("playlistId")), str(value.get("key")), value.get("enabled") is True)
        elif name == "libraryRemove":
            self.library.remove(str(value.get("key")), value.get("historyOnly") is True)
        elif name == "libraryClearHistory":
            self.library.clear_history(value.get("source", "all"))
        elif name == "libraryRelink":
            key = str(value.get("key"))
            old = self.library.track(key)
            path, _ = QFileDialog.getOpenFileName(self.window, "重新定位音频文件", str(Path(old["path"]).parent),
                "音频 (*.mp3 *.flac *.wav *.m4a *.ogg *.opus *.aac *.wma)")
            if not path:
                return
            self.library.relink(key, Path(path))
        elif name == "libraryPlay":
            track = self.library.track(str(value.get("key")))
            if track["source"] == "local":
                if not Path(track["path"]).is_file():
                    raise ValueError("文件已移动或不存在，请点击「重新定位」关联新位置。")
                self._open_audio(Path(track["path"]))
                self.player.play()
            else:
                if self.cloud_state.get("transport") == "client" and self.cloud_state.get("canPlaySong") is False:
                    raise ValueError(UNSUPPORTED)
                if not track["songId"]:
                    raise ValueError("这条媒体记录没有歌曲 ID。请直连网易云后播放一次，或通过歌曲链接加入收藏。")
                if not self.client_settings.confirmed:
                    self._send_client_settings(setup=True)
                    raise ValueError("请先确认网易云音乐路径，再重试切歌。")
                if self.client_busy:
                    raise ValueError("网易云正在连接，请等待连接完成后切歌。")
                self.cloud_play_request = {"songId": track["songId"], "title": track["title"],
                                           "artist": track["artist"], "deadline": time.monotonic() + 15}
                directory = self.client_settings.directory
                source = self.cloud_state

                def play():
                    if self.closing:
                        return
                    if source.get("transport") == "client":
                        client_executable(directory)
                        self.cloud.play_song(track["songId"], source)
                    else:
                        # 仍允许 0.12 的按需短连接：用户可能刚刚打开直连，还没收到第一帧。
                        play_cloud_song(directory, track["songId"])

                self._work(self.launch_pool, "libraryPlay", play,
                           extra={"songId": track["songId"]})
                self.send("libraryNotice", {"message": "正在请求网易云播放：" + track["title"]})
                return
        else:
            raise ValueError("未知曲库操作。")
        self._send_library()
        if name != "libraryQuery":
            self.send("librarySaved", {"operation": name})

    def _launch_cloud(self):
        """串行处理一次连接请求；运行中的客户端必须等用户确认后再重启。"""
        if self.client_busy:
            return
        if self.cloud_state.get("transport") == "client":
            self.send("notice", {"message": "已连接客户端，可直接使用下方播放控制。"})
            return
        if not self.client_settings.confirmed:
            self._send_client_settings(setup=True)
            return
        self.client_busy = True
        self.send("clientStatus", {"busy": True})
        self.send("busy", {"message": "正在检查网易云客户端…"})
        directory = self.client_settings.directory
        self._work(self.launch_pool, "clientPrepare", lambda: prepare_client(directory))

    def _send_client_settings(self, setup=False, saved=False):
        self.send("clientSettings", {"directory": self.client_settings.directory,
                                     "clientVersion": self.client_settings.version,
                                     "setup": setup, "saved": saved})

    def _confirm_client_restart(self, directory):
        self.client_confirmation = directory
        self.send("clientRestartRequired", {"directory": directory})

    def _finish_client_connection(self):
        self.client_timer.stop()
        self.client_busy = False
        self.client_confirmation = None
        self.client_deadline = 0
        self.send("clientStatus", {"busy": False})

    def _check_client_connection(self):
        # 接收到真实播放器快照才宣告成功；启动进程成功不等于已经双向同步。
        if self.cloud_state.get("transport") == "client":
            self._finish_client_connection()
            self.send("notice", {"message": "已连接网易云客户端，可以双向同步播放进度。"})
        elif time.monotonic() >= self.client_deadline:
            self._finish_client_connection()
            self.send("error", {"message": "网易云已启动，但尚未收到直连播放信息。请在网易云播放一首歌；若仍无法同步，请检查路径、客户端版本或 9222 端口是否被占用。工具会继续自动尝试连接。"})

    def _open_audio(self, path: Path):
        if not path.is_file():
            raise ValueError("音频文件不存在。")
        self.cloud_play_request = None
        if self.mode == "cloud" and self.cloud:
            self.cloud.clear_commands()
        if self.mode == "cloud" and self.cloud_state.get("playing"):
            # 避免两个播放器同时发声；只在用户实际打开音频时暂停网易云。
            self.cloud.command("pause", source=self.cloud_state)
        self.mode = "local"
        self._clear_track()
        self.audio_path = path
        self.player.stop()
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.player.setPlaybackRate(1.0)
        self.metadata = {
            "title": "晴れた日のうた · 功能示例"
            if path.name == "practice.wav"
            else path.stem,
            "artist": "原创提示音轨 · 用于体验跳转与循环"
            if path.name == "practice.wav"
            else "本地音频 · " + path.suffix.upper().lstrip("."),
        }
        self.send("mode", {"mode": "local"})
        self.send("track", self.metadata)
        self._send_library()
        lyric_files = [
            path.with_suffix(ext)
            for ext in (".yrc", ".lrc", ".txt")
            if path.with_suffix(ext).is_file()
        ]
        if lyric_files:
            translation = next(
                (
                    path.with_name(path.stem + ext)
                    for ext in (".zh.lrc", ".trans.lrc")
                    if path.with_name(path.stem + ext).is_file()
                ),
                None,
            )
            translated = read_text(translation) if translation else ""
            self.versions = [
                {
                    "id": str(lyric),
                    "label": lyric.name,
                    "source": lyric.name,
                    "text": read_text(lyric),
                    "translation": translated,
                }
                for lyric in lyric_files
            ]
        saved = self._saved_versions()
        self.versions = saved + [
            v for v in self.versions if all(v["id"] != item["id"] for item in saved)
        ]
        if self.versions:
            self._select_version(self.versions[0]["id"])
        LOG.info("加载本地歌曲：%s", path)

    def _save_practice(self, group, values):
        # 写入成功才更新内存，避免界面声称已保存但重启后丢失。
        updated = {**self.practice, group: values}
        write_map(DATA / "practice.json", updated)
        self.practice = updated

    def _segment_key(self, line, index):
        return json.dumps(
            [
                self._reading_scope(),
                line["start"],
                line.get("editSource",line)["text"],
                index if line["start"] is None else None,
            ],
            ensure_ascii=False,
        )

    def _remember_import(self, item):
        # 保留同一首歌的其他导入版本。最近使用的版本排首位，重开时离线可用。
        items = [item] + [v for v in self._saved_versions() if v["id"] != item["id"]]
        self._save_practice(
            "imports",
            {**self.practice.get("imports", {}), self._reading_scope(): items},
        )

    def _import_text(self, text, label):
        if len(text.encode("utf-8")) > 4 * 1024**2:
            raise ValueError("歌词超过 4 MB。")
        parsed = parse_lyrics(text)
        if not 1 <= len(parsed) <= 3000:
            raise ValueError("请导入 1–3000 行歌词。")
        item = dict(
            id="import:" + str(time.time_ns()),
            label=label,
            source=label,
            text=text,
            translation="",
        )
        self._remember_import(item)
        self.versions = [item] + self.versions
        self._select_version(self.versions[0]["id"])

    def _saved_versions(self):
        item = self.practice.get("imports", {}).get(self._reading_scope())
        return item or []

    def _load_text(
        self,
        text,
        translated="",
        source="",
        pronunciation="",
        references=None,
        issues=None,
    ):
        lines = parse_lyrics(text)
        if not lines:
            raise ValueError("歌词文件中没有可用文本。")
        if len(lines) > 3000:
            raise ValueError("歌词超过 3000 行，请缩小文件。")
        if translated:
            align_translation(lines, translated)
        if pronunciation:
            align_pronunciation(lines, pronunciation)
        for line in lines:
            line["readingReferences"] = [
                item
                for item in (references or [])
                if normalize(item["text"]) == normalize(line["text"])
            ]
        scope = self._reading_scope()
        changes = [self.practice.get("segments", {}).get(self._segment_key(line,i), {}) for i,line in enumerate(lines)]

        def prepare():
            # 保留在整首歌语境中生成的源行，恢复练唱稿时不丢熟字训、粤拼或逐字时间。
            annotated=self._enrich(lines,scope)
            for i,fields in enumerate(changes):
                if not fields: continue
                edited=apply_text(annotated[i],fields)
                annotated[i]=annotate_edit(self.annotator,edited,scope)
            return annotated
        self.send("busy", {"message": "正在生成离线注音…"})
        # 候选曲目与正在播放的音频可能不同。让署名随这批歌词一起生效；
        # 即使下一版还在下载，导出眼前的旧谱也不会冠上新歌名。
        track = next((s for s in self.candidates if self.song_id and str(s["id"]) == str(self.song_id)),
                     self.metadata if self.audio_path and self.mode == "local" or self.identity else {})
        credit = (track.get("title") or "练唱谱", track.get("artist") or "", track.get("duration") or 0)
        self._work(
            self.language_pool,
            "annotated",
            prepare,
            self.generation,
            {"source": source, "timingIssues": issues or [], "credit": credit},
        )

    def _start_cloud_lyrics(self):
        meta = dict(self.metadata)
        song_id = str(meta.get("songId") or "")
        if not re.fullmatch(r"[1-9]\d{0,19}", song_id):
            self._work(self.network_pool, "autoSearch", lambda: self._identify(meta), self.generation, meta)
            return

        # 直连 ID 已足够读缓存，不让队列或网络搜索挡在歌词之前。两个回调可能任意先后到达。
        direct = dict(meta, id=song_id, fromQueue=True)
        self.candidates = [direct]
        ticket = self.direct_search = dict(song=direct)
        self._fetch_lyrics(song_id, automatic=True, ticket=ticket)
        self._work(self.network_pool, "directCandidates", lambda: self._identify(meta), extra=ticket)
        self._work(self.network_pool, "cover", lambda: self.services.cover(song_id),
                   extra={"identity": self.identity})

    def _complete_direct(self, ticket):
        if ticket is not self.direct_search or "candidates" not in ticket:
            return
        if "failure" in ticket:
            if self.auto_candidates and not self.selected_version:
                self._fetch_lyrics(str(self.auto_candidates.pop(0)["id"]), automatic=True)
            elif not self.selected_version:
                self.send("error", ticket["failure"])
        elif "loaded" in ticket and ticket["loaded"] and len(ticket["candidates"]) > 1:
            # 复用原有同录音、文本相似度、时间戳和读音核对；只对有疑点的原谱二次读取缓存。
            song = ticket["song"]
            self._work(self.network_pool, "verifiedLyrics",
                       lambda: self.services.lyric_options(song["id"], ticket["candidates"], song), extra=ticket)

    def _fetch_lyrics(self, song_id, automatic=False, ticket=None):
        self.direct_search = ticket
        self.generation += 1
        self.song_id = song_id
        self.versions = []
        self.selected_version = ""
        self._send_versions()
        self.send("busy", {"message": "正在读取网易云歌词…"})
        if self._saved_versions():
            self.versions=self._saved_versions()
            self._select_version(self.versions[0]['id'])
        candidates = [dict(song) for song in self.candidates]
        selected = next((song for song in candidates if str(song["id"]) == str(song_id)),
                        dict(self.metadata) if str(self.metadata.get("songId")) == str(song_id) else {})
        self._work(
            self.network_pool,
            "downloaded",
            lambda: self.services.lyric_options(song_id, candidates, selected),
            self.generation,
            {"source": "网易云 · " + song_id, "automatic": automatic, "ticket": ticket},
        )

    def _send_versions(self):
        self.send("versions", {"songs": self.candidates, "songId": self.song_id,
                              "versions": [{"id": v["id"], "label": v["label"] + (" · 时间疑似异常" if v.get("timingIssues") else "")} for v in self.versions],
                              "selected": self.selected_version})

    def _select_version(self, version):
        item = next((v for v in self.versions if v["id"] == version), None)
        if item is None:
            raise ValueError("这份歌词版本已不可用，请重新选择。")
        # 切换原文后旧的翻译、注音、循环范围均不应覆盖新版本。
        self.generation += 1
        self.loop_region = None
        self.send("loop", {"enabled": False})
        self.selected_version = version
        self._send_versions()
        self._load_text(item["text"], item["translation"],
                        item.get("source", f"网易云 · {self.song_id} · {item['label']}"),
                        item.get("pronunciation", ""), item.get("readingReferences"), item.get("timingIssues"))

    @Slot(str, object)
    def _receive(self, kind, payload):
        if getattr(self, "closing", False):
            return
        if kind == "cloud":
            changed = target(self.cloud_state) != target(payload)
            self.cloud_state = payload
            if self.mode == "cloud" and changed and self.loop_region:
                self.loop_region = self.loop_pending = None
                self.send("loop", {"enabled": False})
            self.cloud_sample_time = time.monotonic()
            request = self.cloud_play_request
            if request and self.mode == "cloud" and payload.get("playing"):
                matched = str(payload.get("songId") or "") == request["songId"] if payload.get("songId") else (
                    normalize(payload.get("title", "")) == normalize(request["title"])
                    and normalize(payload.get("artist", "")) == normalize(request["artist"]))
                if matched:
                    self.cloud_play_request = None
                    self.send("libraryNotice", {"message": "网易云正在播放：" + payload["title"]})
            if self.mode == "cloud":
                self.send("cloud", payload)
                if payload.get("connected"):
                    if payload.get("idle") and self.identity:
                        self.identity = ""
                        self._clear_track()
                        self.metadata = {"title": "等待网易云播放", "artist": "已连接客户端"}
                        self.send("track", self.metadata)
                        self._send_library()
                    if payload.get("identity") != self.identity and payload.get("title"):
                        self.identity = payload["identity"]
                        self._clear_track()
                        self.metadata = {
                            "title": payload["title"],
                            "artist": payload["artist"],
                            "album": payload.get("album", ""),
                            "duration": payload.get("duration", 0),
                            "songId": payload.get("songId"),
                        }
                        self.send("track", self.metadata)
                        self._send_library()
                        self._start_cloud_lyrics()
                    if payload.get("playing"):
                        self._record_played()
                        self._check_loop(payload["position"])
        elif kind == "error":
            if payload.get("target") and (self.mode != "cloud" or target(self.cloud_state) != payload["target"]):
                return
            if payload.get("loopRequest") is not None:
                if self.loop_region and self.loop_pending and payload["loopRequest"] == self.loop_pending[0]:
                    self._loop_failed()
                return
            self.send(kind, {"message": payload["message"]})
        elif kind == "result":
            if (
                payload["generation"] is not None
                and payload["generation"] != self.generation
            ):
                return
            task, data, extra = payload["kind"], payload["data"], payload["extra"] or {}
            if task == "directCandidates":
                if extra is not self.direct_search:
                    return
                song = extra["song"]
                self.candidates = rank_songs([song, *data], song["title"], song["artist"],
                                             song.get("album", ""), song.get("duration", 0))
                self.candidates.sort(key=lambda s: str(s["id"]) != song["id"])
                extra["candidates"] = self.candidates
                self.auto_candidates = self.candidates[1:3]
                self._send_versions()
                self._complete_direct(extra)
            elif task == "verifiedLyrics":
                if extra is not self.direct_search:
                    return
                saved = self._saved_versions()
                self.versions = saved + [v for v in data if all(v["id"] != row["id"] for row in saved)]
                # 歌词手选、编辑、翻译都会推进 generation。只补列表，不打断用户已经开始的练唱。
                if (self.versions and self.generation == extra["generation"] and not self.loop_region
                        and self.selected_version != self.versions[0]["id"]):
                    self._select_version(self.versions[0]["id"])
                else:
                    self._send_versions()
            elif task == "librarySearch":
                self.send("librarySearch", {"songs": data, "query": extra.get("query", "")})
            elif task == "libraryResolve":
                try:
                    self.library.add([cloud_track(data)], extra.get("playlistId", ""))
                    self._send_library()
                    self.send("libraryAdded", {"message": "已加入曲库收藏。"})
                except (OSError, ValueError, sqlite3.Error) as exc:
                    self.send("libraryError", {"message": str(exc)})
            elif task == "libraryPlay":
                if self.cloud_play_request and extra.get("songId") == self.cloud_play_request["songId"]:
                    # 请求已发出才离开本地播放器；后续真实快照决定曲名和成功状态。
                    if self.mode == "local":
                        self.player.pause()
                    self.mode = "cloud"
                    self._clear_track()
                    self.identity = ""
                    self.send("mode", {"mode": "cloud"})
                    self._send_library()
                    self.send("libraryNotice", {"message": "已向网易云发送播放请求，等待客户端确认…"})
            elif task == "update":
                self._finish_update(data)
            elif task == "lyricExport":
                if self.export_score is extra["score"]:
                    self._save_export(data)
            elif task == "playerVolume":
                if extra["mode"] == self.mode: self.send("playerVolume",{**extra,**data})
            elif task == "clientPrepare":
                directory = str(data["exe"].parent)
                if data["running"]:
                    self._confirm_client_restart(directory)
                else:
                    self.send("busy", {"message": "正在启动网易云客户端…"})
                    self._work(self.launch_pool, "clientLaunch", lambda: launch_client(directory))
            elif task == "clientLaunch":
                if data["confirmation"]:
                    self._confirm_client_restart(data["directory"])
                else:
                    self.client_deadline = time.monotonic() + 30
                    self.client_timer.start()
                    self.send("busy", {"message": "网易云已启动，正在等待直连…请在客户端播放一首歌。"})
            elif task == "cover":
                if self.mode == "cloud" and extra.get("identity") == self.identity:
                    self.metadata["cover"] = data
                    self.send("cover", {"cover": data})
            elif task == "failure":
                if data.get("task") == "verifiedLyrics":
                    return  # 已展示原谱，不因后台候选不可用而报整首加载失败。
                if data.get("task") == "downloaded" and extra.get("ticket") is not None:
                    ticket = extra["ticket"]
                    ticket["failure"] = data
                    self._complete_direct(ticket)
                    return
                if data.get("task") == "lyricExport":
                    if self.export_score is extra["score"]:
                        self.send("error", dict(data, operation="saveLyricExport"))
                    return
                if data.get("task")=="playerVolume":
                    if extra["mode"]==self.mode:
                        self.send("playerVolume",{**extra,"message":"未能读取应用音量，请重新打开音量面板。"})
                    return
                if data.get("task", "").startswith("library"):
                    if data.get("task") == "libraryPlay":
                        if not self.cloud_play_request or extra.get("songId") != self.cloud_play_request["songId"]:
                            return
                        self.cloud_play_request = None
                    self.send("libraryError", data)
                    return
                if data.get("task") == "lineEdited":
                    self.send("error",dict(data,operation="saveSegments",retryGeneration=self.generation))
                    return
                if data.get("task") == "update":
                    self._finish_update({"status": "error", "message": "检查更新未完成，请稍后重试。"})
                    return
                if data.get("task") in ("clientPrepare", "clientLaunch"):
                    self._finish_client_connection()
                if data.get("task") == "downloaded" and extra.get("automatic") and self.auto_candidates:
                    self._fetch_lyrics(str(self.auto_candidates.pop(0)["id"]), automatic=True)
                    return
                if data.get("task") == "dictionary":
                    self.send(
                        "dictionary",
                        {
                            "token": extra,
                            "definitions": [data["message"]],
                            "source": "查询未完成",
                        },
                    )
                else:
                    self.send("error", data)
            elif task == "lineEdited":
                saved=dict(self.practice.get("segments",{}))
                if any(extra["fields"].values()): saved[extra["key"]]=extra["fields"]
                else: saved.pop(extra["key"],None)
                try:
                    self._save_practice("segments",saved)
                except OSError as exc:
                    self.send("error",{"message":str(exc),"operation":"saveSegments","retryGeneration":self.generation})
                    return
                self.lines[extra["index"]]=data
                if self.desktop: self.desktop.last=None
                self.send("segmentsSaved",dict(index=extra["index"],line=data,picked=extra.get("picked")))
            elif task in ("annotated", "translated"):
                if task == "annotated":
                    self.lyric_credit = extra["credit"]
                    self.score_context = (self._reading_scope(), self.selected_version)
                for i,line in enumerate(data):
                    line["segments"]=self.practice.get("segments",{}).get(self._segment_key(line,i),{})
                self.lines = data
                self.lyric_info = dict(source=extra.get("source", "中文机译" if task == "translated" else ""),
                                       timingIssues=extra.get("timingIssues", []))
                self.send("lyrics", {"lines": data, **self.lyric_info})
                self.send("notice", {"message": f"已加载 {len(data)} 行歌词"})
            elif task == "downloaded":
                saved=self._saved_versions()
                self.versions=saved+[v for v in data if all(v["id"]!=item["id"] for item in saved)]
                if self.versions:
                    self._select_version(self.versions[0]["id"])
                else:
                    self.send("error", {"message": "这份歌词没有可用文本，请切换其他歌曲版本。"})
                ticket = extra.get("ticket")
                if ticket is not None:
                    ticket.update(loaded=bool(data and data[0].get("timingIssues")), generation=self.generation)
                    self._complete_direct(ticket)
            elif task == "autoSearch":
                if extra.get("songId"):
                    # 客户端当前 ID 比搜索评分更可靠，歌词切换不能改变真实播放身份。
                    direct = {"id": extra["songId"], "title": extra["title"], "artist": extra["artist"],
                              "album": extra.get("album", ""), "duration": extra.get("duration", 0), "fromQueue": True}
                    data = [direct] + data
                self.candidates = rank_songs(data, extra["title"], extra["artist"],
                                             extra.get("album", ""), extra.get("duration", 0))
                if extra.get("songId"):
                    self.candidates.sort(key=lambda s: str(s["id"]) != str(extra["songId"]))
                else:
                    # SMTC 缺少 ID 时，只接受本机队列中唯一且元数据完全相符的项。
                    # 网络搜索评分及用户手选的歌词 ID 都不能改变音频的收藏身份。
                    exact = [song for song in self.candidates if song.get("fromQueue")
                             and normalize(song["title"]) == normalize(extra["title"])
                             and normalize(song["artist"]) == normalize(extra["artist"])
                             and (not extra.get("album") or normalize(song.get("album", "")) == normalize(extra["album"]))]
                    if len(exact) == 1:
                        self.metadata["songId"] = str(exact[0]["id"])
                        if self.cloud_state.get("playing"):
                            self._record_played()
                        self._send_library()
                self._send_versions()
                if self.candidates:
                    if not extra.get("songId"):
                        # Windows 媒体会话没有 ID 时，采用自动匹配的当前歌曲；手动切歌词不换封面。
                        self._work(self.network_pool, "cover",
                                   lambda song_id=str(self.candidates[0]["id"]): self.services.cover(song_id),
                                   extra={"identity": self.identity})
                    self.auto_candidates = self.candidates[1:3]
                    self._fetch_lyrics(str(self.candidates[0]["id"]), automatic=True)
                else:
                    self.send("notice", {"message": "没有匹配到歌词，可搜索歌曲或导入歌词。"})
            elif task == "search":
                self.candidates = data
                self._send_versions()
                self.send("search", {"songs": data, "automatic": False})
            elif task == "dictionary":
                self.send("dictionary", {**data, "token": extra})

    def _seek(self, position, play=False, loop_request=None):
        """歌词点击可请求跳转并播放；微调、循环和进度拖动保持原播放状态。"""
        LOG.info("%s 跳转 %.3f 秒", self.mode, position / 1000)
        if self.mode == "cloud":
            if not self.cloud_state.get("canSeek"):
                raise ValueError("网易云当前未开放进度跳转。可在本地模式使用精细跳转。")
            self.cloud.command(
                "seekAndPlay" if play else "seek", min(position, self.cloud_state.get("duration") or position),
                source=self.cloud_state, loop_request=loop_request,
            )
        else:
            if not self.player.isSeekable():
                raise ValueError("音频尚未就绪，或该文件不支持跳转。")
            self.player.setPosition(min(position, self.player.duration()))
            if play:
                self.player.play()

    def _identify(self, metadata):
        try:
            return self.services.identify(metadata["title"], metadata["artist"])
        except Exception:
            # 客户端 ID 已知时无需依赖搜索服务是否在线，仍可读取缓存歌词。
            if metadata.get("songId"):
                return []
            raise

    def _loop_minimum(self):
        if self.mode == "local":
            return 100
        return 1200 if self.cloud_state.get("adapter") == "desktop2" else 800

    def _loop_failed(self):
        self.loop_pending = None
        self.loop_failures += 1
        if self.loop_failures >= 3:
            self.loop_region = None
            self.send("loop", {"enabled": False})
            self.send("error", {"operation": "loop", "message": "网易云连续三次未确认回跳，已停止循环。可改用本地音频。"})

    def _check_loop(self, position):
        if not self.loop_region:
            return
        start, end = self.loop_region
        now = time.monotonic()
        if self.mode == "local":
            if position >= end and now - self.last_loop_seek > .02:
                self.last_loop_seek = now
                self._seek(start)
            return
        if self.loop_pending:
            # 指令被客户端接受不等于真的跳回了 A 点。只相信之后的播放快照。
            if start - 500 <= position < end:
                self.loop_pending = None
                self.loop_failures = 0
            elif now >= self.loop_pending[1]:
                self._loop_failed()
            return
        if position >= end and now - self.last_loop_seek >= .65:
            self.last_loop_seek = now
            self.loop_request += 1
            self.loop_pending = (self.loop_request, now + 1.6)
            try:
                self._seek(start, loop_request=self.loop_request)
            except ValueError:
                self._loop_failed()

    def _media_status(self, status):
        if (status == QMediaPlayer.MediaStatus.EndOfMedia and self.loop_region
                and self.mode == "local" and not self.closing):
            generation, region = self.generation, self.loop_region

            def replay():
                if (not self.closing and self.mode == "local" and self.generation == generation
                        and self.loop_region == region):
                    self.player.setPosition(region[0])
                    self.player.play()

            QTimer.singleShot(0, replay)

    def _local_sample(self):
        return dict(position=self.player.position(), duration=self.player.duration(),
                    playing=self.player.isPlaying(), rate=self.player.playbackRate(),
                    canSeek=self.player.isSeekable(), canRate=True)

    def _tick(self):
        if self.desktop and not self.desktop.animation.isActive(): self.desktop.tick()
        if self.cloud_play_request and time.monotonic() >= self.cloud_play_request["deadline"]:
            self.cloud_play_request = None
            self.send("libraryError", {"message": "网易云尚未确认切歌。请检查客户端是否可播放此曲（登录、VIP 或网盘权限），也可在客户端手动播放后重试。"})
        if self.mode == "local":
            if self.player.isPlaying():
                self._record_played()
                self._check_loop(self.player.position())
            if time.monotonic() - self.last_state_time > 0.08:
                self.last_state_time = time.monotonic()
                sample = self._local_sample()
                # 暂停位置不变时不重复跨进程送同一包；恢复页面 / 切换来源会重发第一包。
                if sample != self.last_local_sample:
                    self.last_local_sample = sample
                    self.send("playback",sample)
        interval = 20 if self.mode=="local" and self.player.isPlaying() else 90
        if self.timer.interval()!=interval:
            self.timer.setInterval(interval)

    def _play_chime(self):
        """按需创建独立音效播放器，不接入歌曲进度、模式、循环或播放状态。

        音效使用随包资源路径，源码和 PyInstaller 均无需依赖导出目录。
        每次先停止再播放，从头重播且最多一个实例；退出时显式停止。
        """
        if self.chime_player is None:
            self.chime_audio = QAudioOutput(self)
            self.chime_audio.setVolume(0.8)
            self.chime_audio.setMuted("--smoke-test" in sys.argv)
            self.chime_player = QMediaPlayer(self)
            self.chime_player.setAudioOutput(self.chime_audio)
            self.chime_player.errorOccurred.connect(
                lambda error, message: self.send("error", {"message": "音效播放失败：" + message})
            )
            self.chime_player.setSource(QUrl.fromLocalFile(str(ROOT / "assets" / "chime.wav")))
        self.chime_player.stop()
        self.chime_player.play()

    def _open_project_url(self, url):
        """系统浏览器启动失败时保留可理解的反馈，不将网页载入歌词窗口。"""
        if not QDesktopServices.openUrl(QUrl(url)):
            self.send("error", {"message": "无法打开系统浏览器，请手动访问：" + url})

    def close(self):
        if self.closing:
            return
        self.closing = True
        self.ready = False
        self.timer.stop()
        self.client_timer.stop()
        self.player.stop()
        if self.chime_player is not None:
            self.chime_player.stop()
        if self.desktop:
            self.desktop.close()
        if self.cloud:
            self.cloud.close()
        self.language_pool.shutdown(wait=False, cancel_futures=True)
        self.network_pool.shutdown(wait=False, cancel_futures=True)
        if self.portable:
            self.portable.close()
        self.update_pool.shutdown(wait=False, cancel_futures=True)
        # 已确认重启必须完成「关闭 → 启动」，不能因主程序退出只执行前半步。
        self.launch_pool.shutdown(wait=True, cancel_futures=False)
        if self.recovery:
            self.recovery.close()
        if self.library is not None:
            self.library.close()


def update_receipt():
    """旧版更新助手只认可专用工作目录内、版本相符的 started 文件。"""
    if "--updated" in sys.argv:
        args = sys.argv[sys.argv.index("--updated") + 1:]
        if args and re.fullmatch(r"\.utatomo-update-[a-zA-Z0-9_-]+", args[0]):
            job = WRITABLE_ROOT / args[0]
            if (job / "version").is_file() and (job / "version").read_text(encoding="utf8") == __version__:
                return job / "started"
    return None


def open_logs():
    if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(DATA / "logs"))):
        raise ValueError("无法打开日志目录：" + str(DATA / "logs"))


class PageRecovery:
    """页面重载不重建播放器。一次运行最多自动重载两次，之后把选择权交还用户。"""

    def __init__(self, bridge, page, profile, channel, smoke):
        self.bridge, self.page, self.profile, self.channel = bridge, page, profile, channel
        self.smoke, self.dialog, self.reloading = smoke, None, False
        self.retries = 0
        self.timeout, self.stable = QTimer(bridge), QTimer(bridge)
        self.timeout.setSingleShot(True)
        self.stable.setSingleShot(True)
        self.timeout.timeout.connect(lambda: self.failed("handshake"))
        self.stable.timeout.connect(bridge.render_session.stable)
        page.renderProcessTerminated.connect(self.terminated)
        page.loadStarted.connect(self.loading)
        page.loadFinished.connect(self.loaded)
        self.loading()

    def loading(self):
        if self.bridge.closing:
            return
        self.bridge.ready = False
        self.stable.stop()
        if not self.smoke:
            self.timeout.start(15000)

    def ready(self):
        self.timeout.stop()
        if self.dialog:
            self.dialog.done(0)  # 慢机器可能在原生弹窗出现后才完成握手。
        self.bridge.render_session.running()
        self.stable.start(30000)

    def loaded(self, ok):
        if not ok:
            # 同一轮崩溃可能也收到 loadFinished(False)，先让 terminated 安排重载。
            QTimer.singleShot(150, lambda: self.failed("load"))

    def terminated(self, status, code):
        if self.bridge.closing or status == self.page.RenderProcessTerminationStatus.NormalTerminationStatus:
            return
        LOG.error("网页渲染进程异常退出：%s，代码 %s", status, code)
        diagnostics.record("renderer", code)
        self.bridge.ready = False
        self.timeout.stop()
        self.stable.stop()
        self.bridge.render_session.renderer_failed()
        if self.retries >= 2:
            self.failed("renderer")
            return
        self.retries += 1
        self.reloading = True
        QTimer.singleShot(350, self.reload)

    def reload(self):
        self.reloading = False
        if not self.bridge.closing and not self.bridge.ready:
            self.loading()
            self.page.triggerAction(self.page.WebAction.Reload)

    def failed(self, reason):
        if self.bridge.closing or self.bridge.ready or self.reloading or self.dialog or self.smoke:
            return
        self.timeout.stop()
        LOG.error("练唱页面未就绪：%s", reason)
        if reason != "renderer":
            diagnostics.record(reason)
        self.dialog = box = QMessageBox(self.bridge.window)
        box.setWindowTitle("咏伴 · 界面未能加载")
        box.setText("练唱界面没有响应。可以试试兼容渲染，已保存的设置不会改变。")
        restart = box.addButton("以兼容渲染重启", QMessageBox.AcceptRole)
        logs = box.addButton("打开日志目录", QMessageBox.ActionRole)
        box.addButton("退出", QMessageBox.RejectRole)
        while not self.bridge.ready and not self.bridge.closing:
            box.exec()
            if self.bridge.ready or self.bridge.closing:
                break
            try:
                if box.clickedButton() == logs:
                    open_logs()
                    continue
                if box.clickedButton() == restart:
                    self.bridge._restart("compat")
                else:
                    QApplication.exit(1)
                break
            except (OSError, ValueError) as exc:
                box.setInformativeText(str(exc))
        self.dialog = None

    def close(self):
        self.timeout.stop()
        self.stable.stop()
        # profile 必须活得比所有使用它的 page 更久。退出事件循环后 deleteLater 不再可靠。
        self.page.setWebChannel(None)
        self.channel.deregisterObject(self.bridge)
        shiboken6.delete(self.page)
        shiboken6.delete(self.profile)


def acquire_lock(lock, wait=False):
    lock.setStaleLockTime(0)
    if lock.tryLock(30000 if wait else 100):
        return True
    if lock.error() == QLockFile.LockError.LockFailedError:
        pid, host, name = lock.getLockInfo()
        # 老锁可能来自另一台机器或权限不同的会话。无法核实身份时宁可保留，不按时间删锁。
        import socket
        stale = False
        if pid > 0 and host.casefold() == socket.gethostname().casefold():
            try:
                actual = psutil.Process(pid).name()
                stale = bool(name and actual and Path(name).stem.casefold() != Path(actual).stem.casefold())
            except psutil.NoSuchProcess:
                stale = True
            except psutil.AccessDenied:
                pass
        if stale and lock.removeStaleLockFile():
            if lock.tryLock(100):
                return True
        if lock.error() == QLockFile.LockError.LockFailedError:
            return False
    raise PermissionError("无法写入实例锁，请检查 data 目录的权限。")


def startup_warning(message, *, directory=False):
    # 此路径不能依赖日志或 WebEngine。保持对话框打开，方便先复制再打开目录。
    app = QApplication.instance() or QApplication(sys.argv)
    if not directory:
        QMessageBox.information(None, "咏伴 · Utatomo", message)
        return
    box = QMessageBox()
    box.setWindowTitle("咏伴 · 无法写入便携目录")
    box.setText(r"请将整个咏伴文件夹移至可写目录（例如 D:\Utatomo），保留原有 data 文件夹，然后重新打开。")
    box.setInformativeText(f"{WRITABLE_ROOT}\n{message}")
    folder = box.addButton("打开目录", QMessageBox.ActionRole)
    copy = box.addButton("复制路径", QMessageBox.ActionRole)
    box.addButton("退出", QMessageBox.RejectRole)
    while True:
        box.exec()
        if box.clickedButton() == folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(WRITABLE_ROOT)))
        elif box.clickedButton() == copy:
            app.clipboard().setText(str(WRITABLE_ROOT))
        else:
            return


def main():
    global DATA
    smoke_data = tempfile.TemporaryDirectory(prefix="utatomo-smoke-") if "--smoke-test" in sys.argv else None
    if smoke_data:
        DATA = Path(smoke_data.name)
    lock = QLockFile(str(DATA / "instance.lock"))
    hooks = render = None
    result = 1
    clean = False
    restart_child = ack = None
    try:
        probe_writable(DATA)
        if not acquire_lock(lock, "--wait-for-lock" in sys.argv):
            startup_warning("咏伴已经在运行，请查看任务栏或系统托盘。")
            return 1
        (DATA / "logs").mkdir(exist_ok=True)
        hooks = start_logging()
        apply_pending(DATA)
        install_job()
        render = RenderSession(DATA, sys.argv, smoke=smoke_data is not None)
        render.install()
        result, restart_child = run_app(render, smoke_data)
        clean = True
        if restart_child:
            ack = update_receipt()
    except (OSError, ValueError, KeyError) as exc:
        clean = True
        if hooks:
            LOG.exception("未能启动咏伴")
        if not smoke_data:
            startup_warning(str(exc), directory=isinstance(exc, OSError))
    except Exception:
        # 未预料到的启动异常要保留 starting/running 供下一次判断，不能在 finally 里伪装为正常退出。
        LOG.exception("启动异常")
        if not smoke_data:
            startup_warning("咏伴未能正常启动，请查看 data/logs 中的日志。")
    finally:
        if hooks:
            hooks.close()
            logging.shutdown()
        if lock.isLocked():
            try:
                if render and clean:
                    render.clean()
            finally:
                lock.unlock()
        if smoke_data:
            smoke_data.cleanup()
    # 更新助手监视的是它直接拉起的进程。若新版握手前要兼容重启，旧实例先释放所有资源和锁，
    # 再等待接棒者自己写回执；早退会让助手误判并在接棒者仍运行时回滚文件。
    if ack and not ack.exists():
        while restart_child.poll() is None and not ack.exists():
            time.sleep(.1)
        if ack.exists():
            time.sleep(.3)
    os._exit(result)


def start_logging():
    log_file = logging.handlers.RotatingFileHandler(
        DATA / "logs" / "utatomo.log",
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        handlers=[log_file] + ([logging.StreamHandler(sys.stdout)] if sys.stdout else []),
    )
    LOG.info("咏伴 Utatomo %s · 作者 @朝禊ASOGI", __version__)
    return diagnostics.Hooks(DATA / "logs")


def run_app(render, smoke_data):
    # 锁、恢复、图形决策均已完成，此时才允许导入 WebEngine。
    from PySide6.QtWebEngineCore import QWebEngineSettings, QWebEngineProfile
    from .scroll_input import LocalPage, PracticeWebView

    if sys.platform == "win32":
        # 独立的任务栏身份配合窗口图标，源码启动也不会使用 Python 默认图标。
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ASOGI.Utatomo")
    app = QApplication(sys.argv)
    app.setApplicationName("Utatomo")
    app.setOrganizationName("ASOGI")
    app.setWindowIcon(QIcon(str(ROOT / "assets" / "icon.ico")))
    window = MainWindow()
    if "--smoke-test" in sys.argv and "--headless" in sys.argv:
        # 使用 Windows 字体与渲染后端验收，但窗口绝不映射到用户桌面。
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.setWindowTitle("咏伴 · Utatomo")
    window.resize(1360, 900)
    window.setMinimumSize(960, 700)
    view = PracticeWebView(window)
    # 验收使用临时 profile，避免示例中的词典开关、字号等覆盖用户偏好。
    if "--smoke-test" in sys.argv:
        profile = QWebEngineProfile(view)
    else:
        profile = QWebEngineProfile("utatomo", view)
        profile.setPersistentStoragePath(str(DATA / "webview"))
        profile.setCachePath(str(DATA / "webview-cache"))
    page = LocalPage(profile, view)
    view.setPage(page)
    page.settings().setAttribute(
        QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False
    )
    channel = QWebChannel(page)
    bridge = Bridge(window, render)
    if bridge._saved_versions():
        bridge.versions=bridge._saved_versions()
        bridge._select_version(bridge.versions[0]["id"])
    window.desktop = bridge.desktop = Desktop(bridge,DATA/"desktop.json", smoke_data is not None)
    if smoke_data is not None:
        bridge.audio.setMuted(True)
        bridge.services.dictionary = lambda word, language: {
            "definitions": ["原创示例 · 离线播放器验收"], "source": "离线示例"}
    channel.registerObject("backend", bridge)
    page.setWebChannel(channel)
    bridge.recovery = PageRecovery(bridge, page, profile, channel, smoke_data is not None)
    window.setCentralWidget(view)
    view.setUrl(QUrl.fromLocalFile(str(ROOT / "web" / "index.html")))
    window.show()
    watched_screen = None

    def watch_screen(screen):
        nonlocal watched_screen
        if watched_screen is not None and shiboken6.isValid(watched_screen):
            watched_screen.refreshRateChanged.disconnect(bridge.report_display)
        watched_screen = screen
        if screen:
            screen.refreshRateChanged.connect(bridge.report_display)
        bridge.report_display()

    handle = window.windowHandle()
    if handle:
        handle.screenChanged.connect(watch_screen)
        watch_screen(handle.screen())
    # 自动化验证使用真实 Qt 页面与播放器；不更改用户正在播放的网易云歌曲。
    if "--smoke-test" in sys.argv:
        output = WRITABLE_ROOT / "output"
        output.mkdir(exist_ok=True)

        def smoke():
            bridge.cloud_state["playing"] = False
            bridge._open_audio(ROOT / "samples" / "practice.wav")
            QTimer.singleShot(1500, exercise)

        checks = []

        def check(label, passed):
            checks.append({"check": label, "passed": bool(passed)})
            LOG.info("验收 %s：%s", label, "通过" if passed else "失败")

        def exercise():
            check("本地音轨时长 40 秒", bridge.player.duration() == 40000)
            # 同一入口也用于便携 EXE：验证新离线词典资源和 SQLite 原生模块确实随包可用。
            try:
                # 只读枚举会话或得到无会话提示；便携包也须能加载 COM 绑定，不改动用户音量。
                from .mixer import cloud_level
                level = bridge.launch_pool.submit(cloud_level,bridge.client_settings.directory).result(timeout=6)
                check("Windows 应用音量接口可读取", "percent" in level or level.get("message")=="请先在网易云播放音乐，再打开音量。")
                pairs = Annotator._cantonese_candidates("廣東")
                check("离线粤拼词典可用", [readings[0] for text, readings in pairs] == ["gwong2", "dung1"])
                playlist = bridge.library.create_playlist("离线验收")
                bridge.library.add([cloud_track({"songId": "123", "title": "离线曲库示例"})], playlist)
                check("曲库与歌单事务可读写", bridge.library.query({"view": "playlist", "playlistId": playlist})["total"] == 1)
            except Exception:
                LOG.exception("新增随包资源验收失败")
                check("离线粤拼与曲库资源完整", False)
            check(
                "双语歌词与离线注音",
                len(bridge.lines) == 8
                and bool(bridge.lines[0].get("translation"))
                and any(token["reading"] for token in bridge.lines[0]["tokens"]),
            )
            page.runJavaScript(
                "document.querySelectorAll('.lyric-line')[1].click(); setDictionary(true);"
            )
            QTimer.singleShot(350, after_click)

        def after_click():
            check("点击歌词跳转到 5 秒并播放", 5000 <= bridge.player.position() <= 5600 and bridge.player.isPlaying())
            bridge.audio.setVolume(0)
            bridge.player.pause()
            bridge._action("rate", 0.75)
            bridge._action("loop", [5000, 5500])
            bridge._action("toggle", None)
            QTimer.singleShot(1800, after_loop)

        def after_loop():
            check("本地播放器真实播放", bridge.player.isPlaying())
            check("0.75 倍速", abs(bridge.player.playbackRate() - 0.75) < 0.001)
            check("循环保持在指定区间", 5000 <= bridge.player.position() < 5650)
            bridge._action("rate", 1.0)
            bridge._action("loop", [5000, 5100])
            QTimer.singleShot(850, after_short_loop)

        def after_short_loop():
            check("100 毫秒短区间循环", 5000 <= bridge.player.position() < 5250)
            bridge._action("loop", None)
            bridge.player.pause()
            bridge._seek(9500)
            page.runJavaScript(
                "document.getElementById('toast').hidden=true; showWord(state.lines[0].tokens.find(t=>t.text==='光'));"
            )
            QTimer.singleShot(1000, exercise_chime)

        def exercise_chime():
            # 等待音效时走一次真实的离线检索。词库按需加载，光看首页无法发现漏打包。
            page.runJavaScript("action('chime'); openKanjiDictionary('明日');")
            QTimer.singleShot(700, after_chime)

        def after_chime():
            check("独立音效真实解码并播放", bridge.chime_player is not None
                  and bridge.chime_player.duration() > 0 and bridge.chime_player.isPlaying())
            check("音效保持歌曲位置与暂停状态", abs(bridge.player.position() - 9500) <= 30
                  and not bridge.player.isPlaying() and bridge.mode == "local")
            bridge.chime_audio.setVolume(0)
            bridge._action("chime", None)
            check("重复触发音效从头播放", bridge.chime_player.position() <= 30)
            QTimer.singleShot(200, after_chime_repeat)

        def after_chime_repeat():
            check("重复音效继续播放", bridge.chime_player.isPlaying())
            bridge.chime_player.stop()

            def finish_lookup(ready):
                check("随包日语字典可查明日的多种读音", ready)
                QTimer.singleShot(200, capture)

            page.runJavaScript("""
                (() => {
                  const values = [...document.querySelectorAll('#kanjiDetails .kanji-meaning button')]
                    .map(button => button.textContent);
                  $('kanjiDialog').close();
                  return values.includes('あす') && values.includes('あした');
                })()
            """, finish_lookup)

        def capture():
            check("精细跳转 9.500 秒", abs(bridge.player.position() - 9500) <= 30)
            view.grab().save(str(output / "app-screenshot.png"))

            def report(value):
                result = {"checks": checks, "frontend": json.loads(value)}
                (output / "smoke-result.json").write_text(
                    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                print(
                    "SMOKE_RESULT=" + json.dumps(result, ensure_ascii=False), flush=True
                )
                passed = (
                    all(item["passed"] for item in checks)
                    and not result["frontend"]["errors"]
                    and result["frontend"]["bridge"]
                )
                window.resize(1024, 720)
                bridge._seek(22000)
                page.runJavaScript(
                    "showWord(state.lines[4].tokens.find(t=>t.text==='light'));"
                )

                def compact():
                    view.grab().save(str(output / "app-english-compact.png"))
                    app.exit(0 if passed else 1)

                QTimer.singleShot(1200, compact)

            page.runJavaScript(
                "JSON.stringify({title:document.title,lines:document.querySelectorAll('.lyric-line').length,errors:window.__errors||[],bridge:!!window.backend,dictionary:!document.getElementById('dictionaryPanel').hidden})",
                report,
            )

        QTimer.singleShot(3500, smoke)
        QTimer.singleShot(25000, lambda: app.exit(2))
    try:
        result = app.exec()
    finally:
        bridge.close()
    return result, bridge.restart_child
