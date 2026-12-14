"""网易云本机 CDP 通道。只连接固定回环地址的 orpheus 播放页面。"""

import json
import logging
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
import websocket

LOG = logging.getLogger(__name__)
PORT = 9222
SCRIPT = Path(__file__).with_name("client_bridge.js").read_text(encoding="utf-8")
SNAPSHOT = "window.__utatomoClient?.snapshot()"
UNSUPPORTED = "旧版网易云暂不支持从曲库切歌，请在网易云中选择歌曲，咏伴会继续同步。"
PROBE_KEYS = ("react3Matched", "desktop2Matched", "hasPlayer", "hasTimeline", "canSeek", "canPlay", "canPlaySong")


def candidate_pages(pages, confirmed=""):
    """按页面而非列表下标选择。地址必须整体匹配，拒绝用户信息、相似主机和其它端口。"""
    ranked = {}
    for page in pages:
        if not isinstance(page, dict) or page.get("type") != "page":
            continue
        url, address = page.get("url"), page.get("webSocketDebuggerUrl")
        if not isinstance(url, str) or not isinstance(address, str):
            continue
        if not url.startswith("orpheus://orpheus/pub/") or not address.startswith(
            (f"ws://127.0.0.1:{PORT}/", f"ws://localhost:{PORT}/")
        ):
            continue
        if any(c.isspace() for c in address) or "#" in address:
            continue
        path = urlsplit(url).path
        if ".." in path.split("/"):
            continue
        ranked[address] = 0 if address == confirmed else 1 if path == "/pub/app.html" else 2
    return sorted(ranked, key=ranked.get)


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("网易云客户端响应超时。")
    return left


class ClientConnection:
    def __init__(self):
        self.ws = None
        self.sequence = self.connection_id = 0
        self.retry_after = 0
        self.empty_snapshots = self.candidate_count = 0
        self.confirmed = ""
        self.state = None
        self.probe = {}
        self.http = requests.Session()
        self.http.trust_env = False

    def evaluate(self, expression, deadline=None):
        deadline = deadline or time.monotonic() + 2
        self.sequence += 1
        self.ws.settimeout(_remaining(deadline))
        self.ws.send(json.dumps({"id": self.sequence, "method": "Runtime.evaluate",
                                 "params": {"expression": expression, "returnByValue": True,
                                            "awaitPromise": True}}))
        while True:
            self.ws.settimeout(_remaining(deadline))
            message = json.loads(self.ws.recv())
            if message.get("id") != self.sequence:
                continue
            result = message.get("result", {})
            if message.get("error") or result.get("exceptionDetails"):
                raise ValueError("网易云客户端未接受操作，可能已切换歌曲或客户端接口已变化。")
            return result.get("result", {}).get("value")

    def _sample(self, state):
        if not isinstance(state, dict) or not state.get("connected"):
            return None
        self.empty_snapshots = 0
        self.state = dict(state, sample=time.monotonic(), connection_id=self.connection_id)
        return self.state

    def connect(self):
        # 整轮共用截止时间，不让每个候选、每条无关的 CDP 消息重新获得一份超时预算。
        deadline = time.monotonic() + .75
        response = self.http.get(f"http://127.0.0.1:{PORT}/json", timeout=.18, allow_redirects=False)
        if response.status_code != 200:
            raise ValueError("本机端口未提供网易云页面。")
        pages = candidate_pages(response.json(), self.confirmed)
        self.candidate_count = len(pages)
        self.probe = {}
        for address in pages[:4]:
            if time.monotonic() >= deadline:
                break
            limit = min(deadline, time.monotonic() + .25)
            try:
                self.ws = websocket.create_connection(address, timeout=_remaining(limit), suppress_origin=True,
                                                      redirect_limit=0, http_no_proxy=["localhost", "127.0.0.1"])
                state = self.evaluate(SCRIPT, limit)
                probe = self.evaluate("window.__utatomoClient.probe()", limit)
                if isinstance(probe, dict):
                    self.probe = {k: probe.get(k) is True for k in PROBE_KEYS}
                if isinstance(state, dict) and state.get("connected"):
                    self.confirmed = address
                    self.connection_id += 1
                    return self._sample(state)
            except (OSError, ValueError, websocket.WebSocketException) as exc:
                LOG.debug("跳过不可用播放页：%s", type(exc).__name__)
            self.close()
        self.confirmed = ""
        raise ValueError("本机端口未提供可用的网易云播放器。")

    def poll(self):
        if not self.ws and time.monotonic() < self.retry_after:
            return None
        try:
            if not self.ws:
                return self.connect()
            deadline = time.monotonic() + .35
            state = self.evaluate(SNAPSHOT, deadline)
            if not state and not self.empty_snapshots:
                state = self.evaluate(SCRIPT, deadline)  # 刷新后仅尝试重新安装一次。
            if isinstance(state, dict) and state.get("connected"):
                if not self.state or state.get("adapter") != self.state.get("adapter"):
                    self.connection_id += 1
                return self._sample(state)
            self.state = None
            self.empty_snapshots += 1
            if self.empty_snapshots >= 2:
                self.confirmed = ""
                self.close()
                self.retry_after = time.monotonic() + .3
            return None
        except Exception as exc:
            if self.ws:
                LOG.info("客户端通道断开：%s", type(exc).__name__)
            self.close()
            self.retry_after = time.monotonic() + 3
            return None

    def command(self, name, value=0, identity="", connection_id=None):
        state = self.state
        if not self.ws or not state or (connection_id is not None and connection_id != self.connection_id):
            raise ValueError("客户端连接已改变，请重试。")
        if name == "playSong" and state.get("canPlaySong") is False:
            raise ValueError(UNSUPPORTED)
        expected = identity or state.get("identity", "")
        if expected != state.get("identity") or (not expected and name != "playSong"):
            raise ValueError("歌曲已切换，请重试操作。")
        args = ",".join(json.dumps(v, ensure_ascii=False) for v in (name, value, expected, state.get("adapter")))
        result = self.evaluate(f"window.__utatomoClient.command({args})")
        if result is not True:
            raise ValueError("网易云没有确认此播放指令。")

    def diagnose(self):
        # 供 UI 线程读取最后的探测结果；不能在轮询之外从另一个线程操作同一 WebSocket。
        state = self.state or {}
        result = {key: state.get(key, self.probe.get(key)) is True for key in PROBE_KEYS}
        adapter, precision = state.get("adapter"), state.get("precision")
        return dict(result, connected=bool(state), idle=state.get("idle") is True,
                    adapter=adapter if adapter in ("react3", "desktop2") else None,
                    precision=precision if precision in ("exact", "approx") else None,
                    transport="client" if state else None, connection_id=self.connection_id,
                    emptySnapshots=self.empty_snapshots, candidateCount=self.candidate_count)

    def close(self):
        if self.ws:
            self.ws.shutdown()  # 不再等远端关闭握手，避免拖慢页面重选。
        self.ws = self.state = None
