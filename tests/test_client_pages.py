"""模拟本机 CDP /json 和 WebSocket，不访问 9222 端口。"""

import json
import unittest
from unittest.mock import Mock, patch

from utatomo.client import ClientConnection, candidate_pages


def page(name, host="127.0.0.1", url=None):
    return {"type": "page", "url": url or f"orpheus://orpheus/pub/{name}.html#/test",
            "webSocketDebuggerUrl": f"ws://{host}:9222/devtools/page/{name}"}


class PageTests(unittest.TestCase):
    def setUp(self):
        self.client = ClientConnection()
        self.client.http.close()
        self.client.http = Mock()
        self.response = self.client.http.get.return_value
        self.response.status_code = 200
        self.pages = [page("other"), page("app", "localhost"), page("confirmed")]
        self.response.json.return_value = self.pages
        self.urls = [p["webSocketDebuggerUrl"] for p in self.pages]
        self.state = dict(connected=True, identity="secret", title="secret", transport="client",
                          adapter="desktop2", canPlaySong=False, precision="approx")
        ws = patch("utatomo.client.websocket.create_connection")
        self.ws = ws.start()
        self.addCleanup(ws.stop)

    def test_order_confirmed_app_other(self):
        other, app, confirmed = self.urls
        self.assertEqual(candidate_pages(self.pages, confirmed), [confirmed, app, other])
        self.assertEqual(candidate_pages(self.pages), [app, other, confirmed])

    def test_disallowed_schemes_hosts_ports_paths_and_targets(self):
        reject = [page("x", url="https://orpheus/pub/app.html"), page("x", url="orpheus://orpheus/pub/../a"),
                  page("x", url="orpheus://orpheus/public/app.html"), dict(page("x"), type="worker")]
        for address in ("wss://localhost:9222/a", "ws://localhost.evil:9222/a", "ws://localhost:9223/a",
                        "ws://127.0.0.1:9222@evil/a", "ws://user@localhost:9222/a", "ws://[::1]:9222/a"):
            reject.append(dict(page("x"), webSocketDebuggerUrl=address))
        self.assertEqual(candidate_pages(reject), [])

    def test_reselection_and_cached_sanitized_probe(self):
        self.client.evaluate = Mock(side_effect=[None, {}, self.state, {"desktop2Matched": True, "title": "secret"}])
        self.assertEqual(self.client.connect()["connection_id"], 1)
        self.assertEqual(self.client.confirmed, self.urls[0])
        self.client.http.get.assert_called_once_with("http://127.0.0.1:9222/json", timeout=.18, allow_redirects=False)
        for call in self.ws.call_args_list:
            self.assertEqual(call.kwargs["redirect_limit"], 0)
            self.assertLessEqual(call.kwargs["timeout"], .25)
        report = self.client.diagnose()
        self.assertTrue(report["desktop2Matched"])
        self.assertNotIn("secret", json.dumps(report))
        self.assertNotIn("ws://", json.dumps(report))
        self.client.evaluate.side_effect = [None, None, None]
        self.assertIsNone(self.client.poll())
        self.assertEqual(self.client.empty_snapshots, 1)
        self.assertIsNone(self.client.poll())
        self.assertIsNone(self.client.ws)
        self.assertEqual(self.client.confirmed, "")
        self.client.retry_after = 0
        self.client.evaluate.side_effect = [self.state, {}]
        self.assertEqual(self.client.poll()["connection_id"], 2)
        self.assertEqual(self.client.confirmed, self.urls[1])

    def test_backoff_and_redirect_rejection(self):
        self.response.status_code = 302
        self.assertIsNone(self.client.poll())
        self.assertIsNone(self.client.poll())
        self.assertEqual(self.client.http.get.call_count, 1)
        self.ws.assert_not_called()

    def test_whole_round_deadline_lasts_across_pages(self):
        clock = [0]
        def late(*args, **kwargs):
            clock[0] += .26
            raise TimeoutError
        self.ws.side_effect = late
        self.response.json.return_value = [page(str(i)) for i in range(20)]
        with patch("utatomo.client.time.monotonic", side_effect=lambda: clock[0]):
            self.assertIsNone(self.client.poll())
        self.assertEqual(self.ws.call_count, 3)

    def test_client_commands_validate_identity_generation_and_capability(self):
        self.client.ws = Mock()
        self.client.state = self.state
        self.client.evaluate = Mock(return_value=True)
        for args in (("seek", 100, "other", 0), ("seek", 100, "secret", 1)):
            with self.assertRaises(ValueError):
                self.client.command(*args)
        with self.assertRaisesRegex(ValueError, "旧版网易云"):
            self.client.command("playSong", "123")
        self.client.evaluate.assert_not_called()
        self.client.command("seek", 100, "secret", 0)
        self.assertIn('"secret","desktop2"', self.client.evaluate.call_args.args[0])
