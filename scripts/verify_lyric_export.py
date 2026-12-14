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
from utatomo.ruby_ink import lyric_cells
from PySide6.QtCore import Qt, QUrl, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEngineProfile
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu


def main():
    app = QApplication([])
    output = ROOT / "output"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as directory, patch.object(runtime, "DATA", Path(directory)), \
            patch.object(runtime, "CloudMedia"), patch.object(runtime.QFileDialog, "getSaveFileName") as picker:
        win = QMainWindow()
        win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        win.resize(960, 700)
        view = runtime.PracticeWebView(win)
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

        def right_click(selector):
            """给真实渲染控件发鼠标右键的按下/放开，让 Chromium 命中行或文本输入框。"""
            x,y = json.loads(js(f"""JSON.stringify((()=>{{const el=document.querySelector({json.dumps(selector)});
                el.scrollIntoView({{block:"nearest"}});const r=el.getBoundingClientRect();
                return [Math.floor(r.left+Math.min(30,r.width/2)),Math.floor(r.top+r.height/2)]}})())"""))
            target = view.focusProxy()
            pos = QPoint(x,y)
            QTest.mouseClick(target,Qt.MouseButton.RightButton,pos=pos)

        try:
            wait(lambda: bridge.ready)
            assert js("$('exportOpen').disabled")
            bridge._open_audio(ROOT / "samples/practice.wav")
            wait(lambda: js("state.lines.length === 8"))
            js("lyricRows[2].querySelector('.edit-line').click()")
            wait(lambda: js("$('segmentDialog').open"))
            js("""$('lineTextTab').click();$('segmentOriginal').value='君と/歌おう'; $('segmentKana').value='きみと/うたおう';
                  $('segmentRoman').value='kimi to/utaou'; $('segmentForm').requestSubmit()""")
            wait(lambda: js("!$('segmentDialog').open && state.lines[2].text==='君と歌おう'"))
            # 实际通过校正接口保存一个词，确认导出的不是另一次词典推测。
            js("""action('correct',{...state.lines[1].tokens[0],reading:'あらた'})""")
            wait(lambda: js("state.lines[1].tokens[0].reading==='あらた'"))
            right_click('.lyric-line[data-index="1"] .lyric-original')
            wait(lambda: js("$('lineMenu').matches(':popover-open')"))
            QTest.mouseClick(view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(7, 9))
            wait(lambda: js("!$('lineMenu').matches(':popover-open')"))
            right_click('.lyric-line[data-index="1"] .lyric-original')
            wait(lambda: js("$('lineMenu').matches(':popover-open')"))
            js("""document.querySelector('[data-line-action="notes"]').click()""")
            wait(lambda: js("$('segmentDialog').open && !$('lineNoteFields').hidden && $('segmentLine').value==='1'"))
            QTest.qWait(180)
            right_click("#noteInput")
            wait(lambda: isinstance(app.activePopupWidget(), QMenu))
            popup = app.activePopupWidget()
            native = [a.text() for a in popup.actions()]
            popup.close()
            assert native == ["撤销","重做","剪切","复制","粘贴","全选"]
            js("""$('noteInput').value='主歌换气';$('noteAdd').click();
                  $('noteInput').value='尾音轻收';$('segmentForm').requestSubmit()""")
            wait(lambda: js("!$('segmentDialog').open && lyricRows[1].querySelectorAll('.note-chip').length===2"))
            assert js("state.lines[1].tokens[0].reading==='あらた'")
            right_click('.lyric-line[data-index="1"] .lyric-original')
            wait(lambda: js("$('lineMenu').matches(':popover-open')"))
            QTest.qWait(150)
            view.grab().save(str(output / "line-menu.png"))
            # 剪贴板替身只记录复制内容，不触碰用户现有剪贴板。
            with patch.object(runtime.QApplication,"clipboard") as clipboard:
                js("""document.querySelector('[data-line-action="copy"]').click()""")
                wait(lambda: clipboard.return_value.setText.called)
                clipboard.return_value.setText.assert_called_once_with(bridge.lines[1]["text"])
            js("""$('compactNotes').click();$('notePosition').value='above';$('notePosition').onchange();
                  lyricRows[1].querySelector('.line-notes').focus()""")
            assert js("""$('noteTip').matches(':popover-open') && $('noteTip').textContent.includes('尾音轻收') &&
                      lyricRows[1].firstElementChild.matches('.line-notes') && !lyricRows[1].querySelector('.note-chip').offsetWidth""")
            js("""setDictionary(true);lyricRows[1].querySelector('.token').click();$('correctButton').click()""")
            wait(lambda: js("$('segmentDialog').open && $('segmentLine').value==='1'"))
            assert js("!$('lineWordFields').hidden && $('correctReading').value==='あらた'")
            assert js("document.activeElement===$('correctReading') && $('correctReading').selectionStart===0 && $('correctReading').selectionEnd===3")
            js("""$('lineNotesTab').click();document.querySelector('#noteDraft button').click();$('noteInput').value='轻唱';$('segmentForm').requestSubmit()""")
            wait(lambda: js("!$('segmentDialog').open && state.lines[1].segments.notes.join(',')==='尾音轻收,轻唱'"))
            js("openLineEditor(5)")
            wait(lambda: js("$('segmentDialog').open"))
            js("$('lineTextTab').click();$('segmentOriginal').value='';$('segmentForm').requestSubmit()")
            wait(lambda: js("!$('segmentDialog').open && state.lines[5].text===''"))
            assert js("state.lines[5].start===25000 && lyricRows[5].querySelector('.lyric-original').textContent==='· · ·'")
            # 重开同一音轨验证按歌曲、源行加载；恢复显示偏好另外用真实页面重载检查。
            bridge._open_audio(ROOT / "samples/practice.wav")
            wait(lambda: js("state.lines[1]?.segments?.notes?.includes('轻唱')"))
            js("window.beforeLineReload=true")
            view.reload()
            wait(lambda: js("!window.beforeLineReload && typeof state!=='undefined' && state.lines[1]?.segments?.notes?.includes('轻唱') && $('compactNotes').checked && $('notePosition').value==='above'"))
            assert js("state.lines[5].text===''")
            js("openLineEditor(5)")
            wait(lambda: js("$('segmentDialog').open"))
            js("$('resetSentence').click();$('segmentForm').requestSubmit()")
            wait(lambda: js("!$('segmentDialog').open && state.lines[5].text==='Every little step begins'"))
            js("$('compactNotes').click();setDictionary(false)")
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
            assert Path(picker.call_args.args[2]).parent == ROOT / "samples"
            picker.return_value = (str(output / "lyric-export-sample.png"), "")
            js("$('exportSave').click()")
            wait(lambda: js("!$('exportDialog').open"))
            js("$('exportOpen').click()")
            wait(lambda: js("$('exportDialog').open"))
            assert Path(js("$('exportDir').textContent")) == output
            js("$('resetExportDir').click()")
            wait(lambda: js("$('resetExportDir').hidden"))
            assert Path(js("$('exportDir').textContent")) == ROOT / "samples"
            js("""$('exportFormat').value='json'; $('exportReading').value='both'; $('exportExcerpt').click();
                  $('exportFirst').value='2'; $('exportLast').value='3';$('exportNotes').click()""")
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
            assert a["notes"] == ["尾音轻收","轻唱"] and "notes" not in b
            # 在真实编辑器中从本地字典回填另一种「明日」的读法。先验证只是草稿，
            # 再重读磁盘和原始歌词；不能靠残留的前端对象假装持久化成功。
            sample = ROOT / "samples/practice.wav"
            bridge._open_audio(sample)
            wait(lambda: js("state.lines[3]?.tokens?.[0]?.text==='明日'"))
            before = bridge.lines[3]["tokens"][0]["reading"]
            expected = "あした" if before != "あした" else "あす"
            js("""lyricRows[3].querySelector('rt').dispatchEvent(new MouseEvent('click',{altKey:true,bubbles:true}))""")
            wait(lambda: js("$('segmentDialog').open && !$('lineWordFields').hidden"))
            assert js("""$('wordText').value==='明日' && document.activeElement===$('correctReading') &&
                $('readingCandidates').textContent.includes(state.lines[3].tokens[0].readingCandidates[0].romaji)""")
            js("$('lookupWord').click()")
            wait(lambda: js("$('kanjiDialog').open && document.querySelector('.kanji-term')?.textContent==='明日'"))
            js(f"""[...document.querySelectorAll('.kanji-meaning button')]
                    .find(b=>b.textContent==='{expected}').click()""")
            assert js(f"""!$('kanjiDialog').open && $('segmentDialog').open &&
                        $('correctReading').value==='{expected}'""")
            assert bridge.lines[3]["tokens"][0]["reading"] == before
            QTest.qWait(240)
            view.grab().save(str(output / "line-words.png"))
            js("$('saveReading').click()")
            wait(lambda: js("!$('segmentDialog').open"))
            bridge.practice = json.loads((Path(directory) / "practice.json").read_text(encoding="utf8"))
            generation = bridge.score_generation
            bridge._open_audio(sample)
            wait(lambda: bridge.score_generation > generation and len(bridge.lines) == 8 and
                 js(f"state.scoreGeneration==={bridge.score_generation} && lyricRows[3]?.querySelector('rt')?.textContent==='{expected}'"))
            line = bridge.lines[3]
            assert lyric_cells(line)[0][0] == ("明日", expected)
            roman = "ashita" if expected == "あした" else "asu"
            assert lyric_cells(line, roman=True)[0][0] == ("明日", roman)
            js("$('exportOpen').click()")
            wait(lambda: js("$('exportDialog').open"))
            target = Path(directory) / "字典回填.json"
            picker.return_value = (str(target), "")
            js("""$('exportFormat').value='json';$('exportReading').value='both';
                  $('exportExcerpt').click();$('exportFirst').value='4';$('exportLast').value='4';
                  $('exportSave').click()""")
            wait(lambda: target.is_file())
            exported = json.loads(target.read_text(encoding="utf8"))["lines"][0]
            assert exported["tokens"][0] == dict(text="明日", reading=expected, roman=roman)
            assert [t["text"] for t in exported["tokens"]] == [t["text"] for t in line["tokens"]]
            assert js("!window.__errors.length")
            print("实际窗口通过：右键、整句修正、笔记、清空与恢复、字典回填、重开歌曲、浮窗读音与导出。")
        finally:
            bridge.close()
            win.close()


if __name__ == "__main__":
    main()
