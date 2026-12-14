"""假会话、可控时钟与回调次序；禁止接触真实播放器、用户曲库和网络。"""

import asyncio
import json
import sys
from collections import deque
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from utatomo.app import Bridge, QMediaPlayer
from utatomo.media import CloudMedia, target


def cloud_state(**changes):
    return dict({"transport": "client", "connection_id": 1, "identity": "song", "connected": True,
                 "canSeek": True, "duration": 40000, "adapter": "react3"}, **changes)


def fake_bridge():
    # 使用实际方法，但不创建播放器、文件或线程。
    b = Bridge.__new__(Bridge)
    b.closing = False
    b.mode, b.cloud_state, b.cloud = "cloud", cloud_state(), Mock()
    b.send, b._work, b.player = Mock(), Mock(), Mock()
    b.loop_region = b.loop_pending = None
    b.last_loop_seek = b.loop_request = b.loop_failures = 0
    b.generation = 1
    b.identity = "song"
    b.metadata = dict(title="曲目", artist="歌手", duration=40000, songId="123")
    b.network_pool, b.services, b._load_text = Mock(), Mock(), Mock()
    b.practice = {}
    b.auto_candidates = []
    return b


class MediaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.media = m = CloudMedia.__new__(CloudMedia)
        m.state = cloud_state()
        m.emit, m.session, m.client = Mock(), Mock(), Mock()
        m.stopping = False
        m.commands, m.worker = deque(), None
        m.command_lock = asyncio.Lock()
        m.session_id = 1

    async def test_adjacent_seeks_merge_but_play_intent_is_a_barrier(self):
        m = self.media
        m.loop = asyncio.get_running_loop()
        m._command = AsyncMock()
        current = target(m.state)
        for name, value in (("seek", 1), ("seek", 2), ("seekAndPlay", 3), ("seek", 4), ("seek", 5)):
            m._enqueue(name, value, current)
        await m.worker
        self.assertEqual([c.args[:2] for c in m._command.await_args_list],
                         [("seek", 2), ("seekAndPlay", 3), ("seek", 5)])

    async def test_disconnect_never_falls_back_for_queued_direct_command(self):
        m = self.media
        m.loop = asyncio.get_running_loop()
        old = target(m.state)
        m._enqueue("seek", 42, old)
        m._publish(cloud_state(transport="smtc"))
        self.assertFalse(m.commands)
        await m.worker
        await m._command("toggle", 0, old)
        m.session.try_toggle_play_pause_async.assert_not_called()
        m.client.command.assert_not_called()

    async def test_play_song_reuses_the_bound_connection(self):
        m = self.media
        m.loop = asyncio.get_running_loop()
        m.client_pool = None
        await asyncio.to_thread(m.play_song, "123", dict(m.state))
        m.client.command.assert_called_once_with("playSong", "123", "song", 1)
        with self.assertRaisesRegex(ValueError, "已.*切换"):
            await asyncio.to_thread(m.play_song, "456", cloud_state(connection_id=8))
        self.assertEqual(m.client.command.call_count, 1)

    async def test_generation_and_song_are_checked_at_execution(self):
        m = self.media
        old = target(m.state)
        for state in (cloud_state(connection_id=2), cloud_state(identity="another")):
            m._publish(state)
            await m._command("seek", 100, old)
        m.client.command.assert_not_called()

    async def test_smtc_second_stage_refuses_changed_song(self):
        m = self.media
        m.state = cloud_state(transport="smtc", identity="歌|歌手|专辑")
        m.session.try_get_media_properties_async = AsyncMock(side_effect=[
            SimpleNamespace(title=t, artist="歌手", album_title="专辑") for t in ("歌", "新歌")])
        m.session.try_change_playback_position_async = AsyncMock(return_value=True)
        await m._command("seekAndPlay", 1500, target(m.state))
        m.session.try_change_playback_position_async.assert_awaited_once_with(15000000)
        m.session.try_play_async.assert_not_called()

    async def test_slow_probe_does_not_block_smtc(self):
        m = self.media
        m.loop = asyncio.get_running_loop()
        m.client.retry_after = 0
        m.client_pool = Mock()
        m._smtc = AsyncMock(return_value=cloud_state(transport="smtc"))
        pending = m.loop.create_future()
        m.emit.side_effect = lambda *_: setattr(m, "stopping", True)
        with patch.object(m.loop, "run_in_executor", return_value=pending):
            await asyncio.wait_for(m._watch(False), timeout=1)
        self.assertFalse(pending.done())
        self.assertEqual(m.state["transport"], "smtc")
        pending.cancel()


class PlaybackTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows WinRT")
    def test_winrt_only_uninitializes_successful_apartment(self):
        for failure in (None, OSError("fixture")):
            m = CloudMedia.__new__(CloudMedia)
            m.loop = asyncio.new_event_loop()
            m._watch = AsyncMock()
            with patch("winrt.runtime.init_apartment", side_effect=failure), \
                    patch("winrt.runtime.uninit_apartment") as uninit, patch("utatomo.media.LOG"):
                m._run()
            asyncio.set_event_loop(None)
            self.assertTrue(m.loop.is_closed())
            self.assertEqual(uninit.call_count, int(failure is None))
            m._watch.assert_awaited_once_with(failure is None)

    def test_minimum_per_source_and_wire_error(self):
        b = fake_bridge()
        for mode, adapter, minimum in (("local", None, 100), ("cloud", "react3", 800),
                                       ("cloud", "desktop2", 1200), ("cloud", None, 800)):
            b.mode, b.cloud_state["adapter"] = mode, adapter
            self.assertEqual(b._loop_minimum(), minimum)
            with self.assertRaisesRegex(ValueError, str(minimum)):
                b._action("loop", [1, minimum])
            b.player.duration.return_value = 2000
            b._action("loop", [0, minimum])
            self.assertEqual(b.loop_region, (0, minimum))
            wire = SimpleNamespace(ready=True, closing=False, event=Mock(), _loop_minimum=b._loop_minimum)
            Bridge.send(wire, "error", {"operation": "loop"})
            self.assertEqual(json.loads(wire.event.emit.call_args.args[1])["loopMinMs"], minimum)

    def test_loop_waits_for_fresh_sample_and_cancels_on_three_timeouts(self):
        b = fake_bridge()
        b.loop_region = (1000, 2500)
        with patch("utatomo.app.time.monotonic") as clock:
            for retry in range(3):
                clock.return_value = 10 + retry * 2
                b._check_loop(2600)
                b._check_loop(2700)
                self.assertEqual(b.cloud.command.call_count, retry + 1)
                clock.return_value += 1.7
                b._check_loop(2800)
        self.assertIsNone(b.loop_region)
        self.assertEqual(b.send.call_args.args[0], "error")
        self.assertIn("三次", b.send.call_args.args[1]["message"])

    def test_loop_confirmation_resets_streak_and_ignores_previous_failure(self):
        b = fake_bridge()
        b.loop_region = (1000, 2500)
        b.loop_failures = 2
        b._check_loop(2550)
        old = b.loop_request
        b._check_loop(1050)
        b._receive("error", {"loopRequest": old})
        self.assertEqual(b.loop_failures, 0)
        self.assertIsNone(b.loop_pending)
        self.assertIsNotNone(b.loop_region)

    def test_local_end_of_media_is_deferred_and_generation_safe(self):
        b = fake_bridge()
        b.mode, b.loop_region = "local", (100, 500)
        with patch("utatomo.app.QTimer.singleShot") as later:
            b._media_status(QMediaPlayer.MediaStatus.EndOfMedia)
            b.player.play.assert_not_called()
            b.generation += 1
            later.call_args.args[1]()
            b.player.play.assert_not_called()
            b._media_status(QMediaPlayer.MediaStatus.EndOfMedia)
            later.call_args.args[1]()
            b.player.setPosition.assert_called_once_with(100)
            b.player.play.assert_called_once()

    def test_no_wait_for_unsupported_play_song(self):
        b = fake_bridge()
        b.library = Mock()
        b.library.track.return_value = {"source": "cloud", "songId": "321"}
        b.cloud_state.update(adapter="desktop2", canPlaySong=False)
        b.cloud_play_request = None
        with self.assertRaisesRegex(ValueError, "旧版网易云"):
            b._library_action("libraryPlay", {"key": "fixture"})
        b._work.assert_not_called()
        self.assertIsNone(b.cloud_play_request)

    def test_known_song_downloads_first_and_joins_search_in_both_orders(self):
        for search_first in (True, False):
            b = fake_bridge()
            b._start_cloud_lyrics()
            jobs = b._work.call_args_list
            self.assertEqual([c.args[1] for c in jobs], ["downloaded", "directCandidates", "cover"])
            jobs[0].args[2]()
            self.assertEqual(b.services.lyric_options.call_args.args[0], "123")
            original = dict(id="yrc", label="逐字", text="原谱", translation="", timingIssues=[1])
            other = dict(original, id="lrc", label="逐行")
            direct = {"kind": "downloaded", "generation": b.generation, "data": [original, other],
                      "extra": jobs[0].args[4]}
            search = {"kind": "directCandidates", "generation": None, "extra": jobs[1].kwargs["extra"],
                      "data": [dict(id="42", title="曲目", artist="歌手", duration=40000)]}
            for payload in ([search, direct] if search_first else [direct, search]):
                b._receive("result", payload)
            self.assertEqual(b._work.call_args.args[1], "verifiedLyrics")
            b._work.call_args.args[2]()
            self.assertEqual(len(b.services.lyric_options.call_args.args[1]), 2)
            b._action("selectVersion", "lrc")
            b._receive("result", {"kind": "verifiedLyrics", "generation": None, "extra": search["extra"],
                                  "data": [dict(original, id="42:lrc"), original, other]})
            self.assertEqual(b.selected_version, "lrc")
            self.assertEqual(b.versions[0]["id"], "42:lrc")

    def test_known_song_failure_still_tries_next_match(self):
        b = fake_bridge()
        b._start_cloud_lyrics()
        jobs = b._work.call_args_list
        b._receive("result", {"kind": "failure", "data": {"task": "downloaded"}, "generation": b.generation,
                               "extra": jobs[0].args[4]})
        b._receive("result", {"kind": "directCandidates", "generation": None, "extra": jobs[1].kwargs["extra"],
                              "data": [dict(id="42", title="曲目", artist="歌手", duration=40000)]})
        self.assertEqual(b.song_id, "42")
