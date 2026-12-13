"""在临时 WebEngine 环境验证真实谱面、播放图形和动效偏好，不连接客户端。"""

import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from utatomo import __version__
from utatomo.app import LocalPage
from utatomo.language import Annotator
from utatomo.lyrics import align_translation, parse_lyrics, read_text
from PySide6.QtCore import QEventLoop, Qt, QTimer, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWebEngineCore import QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication


def main():
    app = QApplication([])
    view = QWebEngineView()
    view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    profile = QWebEngineProfile(view)
    page = LocalPage(profile, view)
    view.setPage(page)
    view.resize(960, 700)
    view.show()
    output = ROOT / "output"
    output.mkdir(exist_ok=True)

    def js(source):
        # 例外也必须回传，否则 JavaScript 出错可能被误当成“没有返回值”。
        result, loop = [], QEventLoop()
        page.runJavaScript(
            "(() => {try {" + source + "}catch(e){window.__errors.push(e.stack)}})()",
            lambda value: (result.append(value), loop.quit()),
        )
        QTimer.singleShot(3000, loop.quit)
        loop.exec()
        assert result, "页面未响应"
        return result[0]

    def capture(name):
        QTest.qWait(340)
        status = json.loads(js("""
          const rail=document.querySelector('.sidebar');
          const hits=['openKanji','play','quickFontSize','lineLoop','nudgeForward','sidebarVersion',
                      'dictionaryToggle','exportOpen','connectCloud','volumeButton'].filter(id=>{
            const el=$(id);
            if (el.hidden) return false;
            const r=el.getBoundingClientRect();
            return !el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
          });
          const heading=document.querySelector('.score-bar h1').getBoundingClientRect();
          const switches=document.querySelector('.display-switches').getBoundingClientRect();
          if(switches.top>=heading.bottom || switches.right>$('quickFontSize').parentElement.getBoundingClientRect().left)
            hits.push('工具栏开关换行或挤压字号');
          return JSON.stringify({errors:window.__errors,hits,
            overflow:Math.max(0,rail.scrollHeight-rail.clientHeight,rail.scrollWidth-rail.clientWidth,
                              document.documentElement.scrollWidth-innerWidth,
                              document.body.scrollWidth-innerWidth),
            image:$('asako').naturalWidth, state:$('play').ariaLabel});
        """))
        print(name, status)
        assert view.grab().save(str(output / f"studio-{name}.png"))
        assert not status["errors"] and not status["hits"] and not status["overflow"], status
        assert status["image"] == 208, "动图或静态帧未解码"

    try:
        ready = []
        view.loadFinished.connect(ready.append)
        view.setUrl(QUrl.fromLocalFile(str(ROOT / "web/index.html")))
        for _ in range(100):
            if ready:
                break
            QTest.qWait(50)
        assert ready == [True]
        js(f"onEvent('appVersion',{{version:'{__version__}'}});" + """
          window.backend={action:name=>window.lastAction=name};
          onEvent('mode',{mode:'cloud'});
          onEvent('cloud',{connected:false});
        """)
        capture("welcome")
        with tempfile.TemporaryDirectory() as folder:
            lines = parse_lyrics(read_text(ROOT / "samples/practice.lrc"))
            align_translation(lines, read_text(ROOT / "samples/practice.zh.lrc"))
            Annotator(Path(folder)).enrich(lines, "sample")
        js("onEvent('lyrics',{lines:" + json.dumps(lines) + "});" + """
          onEvent('mode',{mode:'local'});
          onEvent('track',{title:'晴れた日のうた',artist:'咏伴 · 练唱示例'});
          window.song={canSeek:true,canPlay:true,canRate:true,duration:40000,position:11300};
          updatePlayback(window.song);
        """)
        capture("compact")
        view.resize(1320, 841)
        capture("breakpoint")
        view.resize(1360, 900)
        capture("score")
        # 验证播放键的真实图形：两半三角形变成有间隙的短柱，不能只改标签。
        assert js("""
          $('play').click();
          return lastAction==='toggle' && $('play').ariaLabel==='播放' &&
            $('playGlyph').firstElementChild.getBBox().width>6;
        """)
        js("updatePlayback({...song,playing:true});")
        capture("playing")
        assert js("""
          const [a,b]=[...$('playGlyph').children].map(n=>n.getBBox());
          return $('play').ariaLabel==='暂停' && a.x+a.width<b.x && Math.abs(a.width-b.width)<.1;
        """)
        js("""
          updatePlayback(song);
          $('romajiToggle').click();
          Theme.restore({id:'tide',mode:'light'});
        """)
        view.resize(1500, 880)
        capture("roman")
        assert js("""
          $('moreButton').click();
          $('companionMode').value='off';
          $('companionMode').dispatchEvent(new Event('change'));
          return $('asako').parentElement.hidden && !$('asako').hasAttribute('src')
            && JSON.parse(localStorage.getItem('utatomo-display')).companion==='off';
        """)
        assert js("""
          $('companionMode').value='auto';
          $('companionMode').dispatchEvent(new Event('change'));
          return $('asako').src.endsWith('asako-still.webp');
        """)
        js("$('toolsDialog').close();")
        QTest.qWait(100)
        assert js("""
          return $('asako').src.endsWith(reducedMotion.matches?'asako-still.webp':'asako.webp')
            && !window.__errors.length;
        """)
    finally:
        view.close()
        app.processEvents()


if __name__ == "__main__":
    main()
