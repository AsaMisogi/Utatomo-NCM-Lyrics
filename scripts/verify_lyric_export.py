"""在隔离的 WebEngine 中实点分段和导出。文件选择返回测试目录，不连接正在用的网易云。"""
import json
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from utatomo import app as runtime
from PySide6.QtCore import Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QMainWindow


def main():
    app = QApplication([])
    output = ROOT / "output"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as directory, patch.object(runtime, "DATA", Path(directory)), \
            patch.object(runtime, "CloudMedia"), patch.object(runtime.QFileDialog, "getSaveFileName") as picker:
        win = QMainWindow()
        win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        win.resize(960, 700)
        view = QWebEngineView(win)
        profile = QWebEngineProfile(view)
        view.setPage(runtime.LocalPage(profile, view))
        win.setCentralWidget(view)
        page = view.page()
        bridge = runtime.Bridge(win)
        bridge.client_settings.confirmed = bridge.update_started = True
        bridge.audio.setVolume(0)
        bridge.services.dictionary = lambda *args: {"definitions": ["示例"]}
        channel = QWebChannel(page)
        channel.registerObject("backend", bridge)
        page.setWebChannel(channel)
        view.setUrl(QUrl.fromLocalFile(str(ROOT / "web/index.html")))
        win.show()

        def wait(test):
            end = time.monotonic() + 20
            while time.monotonic() < end:
                app.processEvents()
                if test():
                    return
                QTest.qWait(20)
            raise AssertionError("未等到：" + str(test))

        def js(code):
            values = []
            page.runJavaScript(code, 0, values.append)
            wait(lambda: values)
            return values[0]

        try:
            wait(lambda: bridge.ready)
            assert js("$('exportOpen').disabled")
            bridge._open_audio(ROOT / "samples/practice.wav")
            wait(lambda: js("state.lines.length === 8"))
            js("lyricRows[2].querySelector('.edit-line').click()")
            wait(lambda: js("$('segmentDialog').open"))
            js("""$('segmentOriginal').value='君と/歌おう'; $('segmentKana').value='きみと/うたおう';
                  $('segmentRoman').value='kimi to/utaou'; $('segmentForm').requestSubmit()""")
            wait(lambda: js("!$('segmentDialog').open && state.lines[2].text==='君と歌おう'"))
            # 实际通过校正接口保存一个词，确认导出的不是另一次词典推测。
            js("""action('correct',{...state.lines[1].tokens[0],reading:'あらた'})""")
            wait(lambda: js("state.lines[1].tokens[0].reading==='あらた'"))
            js("$('exportOpen').click()")
            wait(lambda: js("$('exportDialog').open"))
            js("""$('exportExcerpt').click(); $('exportFirst').value='2'; $('exportFirst').dispatchEvent(new Event('change',{bubbles:true}));
                  $('exportLast').value='3'; $('exportLast').dispatchEvent(new Event('change',{bubbles:true}));
                  $('exportReading').value='both'; $('exportFormat').value='png'; $('exportFormat').dispatchEvent(new Event('change',{bubbles:true}))""")
            QTest.qWait(180)
            view.grab().save(str(output / "lyric-export-dialog.png"))
            # 原生另存为取消后，应留在原来的范围、可再次导出。
            picker.return_value = ("", "")
            js("$('exportSave').click()")
            wait(lambda: picker.called and js("!$('exportSave').disabled && $('exportDialog').open"))
            picker.return_value = (str(output / "lyric-export-sample.png"), "")
            js("$('exportSave').click()")
            wait(lambda: js("!$('exportDialog').open"))
            js("$('exportOpen').click()")
            wait(lambda: js("$('exportDialog').open"))
            js("""$('exportFormat').value='json'; $('exportReading').value='both'; $('exportExcerpt').click();
                  $('exportFirst').value='2'; $('exportLast').value='3'""")
            # 模拟播放源换歌；导出仍取打开窗口时的版本。
            bridge._clear_track()
            path = Path(directory) / "节选.json"
            picker.return_value = (str(path), "")
            js("$('exportSave').click()")
            wait(lambda: path.is_file())
            saved = json.loads(path.read_text(encoding="utf8"))
            a, b = saved["lines"]
            assert (saved["firstLine"], saved["lastLine"], a["start"], a["tokens"][0]["reading"]) == (2, 3, 5000, "あらた")
            assert b["text"] == "君と歌おう" and b["segmentedText"] == "君と/歌おう"
            assert b["readings"] == {"kana":"きみと/うたおう","roman":"kimi to/utaou"}
            assert b["translation"] and js("!window.__errors.length")
            print("实际导出通过：修正、分段、节选、切歌快照、取消保存与 PNG。")
        finally:
            bridge.close()
            win.close()


if __name__ == "__main__":
    main()
