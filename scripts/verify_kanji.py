"""在隔离、本地的 Qt WebEngine 里验证检索与回填；不启动播放器，不触碰系统剪贴板。"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtWebEngineCore import QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication

from utatomo.app import LocalPage


def main():
    app = QApplication([])
    view = QWebEngineView()
    view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    view.resize(960, 700)
    profile = QWebEngineProfile(view)
    page = LocalPage(profile, view)
    view.setPage(page)
    view.show()
    output = ROOT / "output"
    output.mkdir(exist_ok=True)
    timer = QTimer()
    script = r"""
    (async () => {
      const checks = [], actions = [];
      window.backend = {action: (name, raw) => actions.push([name, JSON.parse(raw)])};
      const ok = (name, passed) => {
        if (!passed) throw Error(name);
        checks.push(name);
      };
      const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
      const d = $("kanjiDialog"), l = $("kanjiList"), pane = $("kanjiDetails");
      const readings = () => [...pane.querySelectorAll(".kanji-reading")];
      const read = value => readings().find(el => el.textContent === value);
      const match = value => [...l.querySelectorAll(".kanji-item")].find(el => el.firstChild.textContent === value);
      const query = (value, scope = "") => {
        $("kanjiFilter").value = scope;
        $("kanjiSearch").value = value;
        $("kanjiSearch").dispatchEvent(new Event("input"));
      };
      const capture = async name => {
        window.kanjiCapture = name;
        await wait(320);
        window.kanjiCapture = "";
      };
      ok("启动不解析词库", !document.querySelector('script[src="kanji-data.js"]'));
      $("openKanji").click();
      for (let i=0; i<100 && !readings().length; i++) await wait(35);
      ok("无歌词也能查字：生的训读、音读和人名读法", d.open && read("い・きる") && read("セイ") && read("あさ"));
      ok("同形字词置顶", l.children[0].textContent === "生汉字" && l.children[1].textContent === "生词语");
      ok("小窗口不溢出", d.scrollWidth === d.clientWidth && d.scrollHeight === d.clientHeight);
      await wait(180);
      await capture("dark");
      read("セイ").click();
      ok("单独查字复制平假名，不改歌词", actions.at(-1)[0] === "copyKana" && actions.at(-1)[1] === "せい");
      onEvent("kanaCopied",{kana:"せい"});
      ok("收到复制回执", $("kanjiHint").textContent.includes("已复制 せい"));
      l.children[0].dispatchEvent(new KeyboardEvent("keydown", {key:"ArrowDown", bubbles:true}));
      ok("方向键换词", l.children[1].hasAttribute("aria-current") && pane.querySelector(".kanji-term"));
      query("ｾｲ", "on");
      ok("半角片假名反查音读", match("生") && !match("明日"));
      query("いきる", "kun");
      match("生").click();
      ok("完整训读反查及高亮", read("い・きる").classList.contains("hit") && !read("セイ"));
      query("アス","word");
      ok("片假名反查词语", match("明日"));
      query("asu", "word");
      ok("罗马音反查词语", match("明日"));
      query("gakkou", "word");
      ok("促音反查", match("学校"));
      query("明日");
      ok("多音词优先整词、保留单字入口", read("あす") && read("あした") && read("みょうにち") && match("明") && match("日"));
      Theme.restore({mode:"light"});
      await capture("light");
      query("あ");
      ok("同音字分页", l.querySelector(".kanji-more"));
      l.querySelector(".kanji-more").click();
      ok("可继续查看更多同音结果", l.children.length > 41);
      query("<xyz>");
      ok("空结果清除旧词", !l.children.length && !pane.querySelector("h3"));
      d.close();
      let picked = "";
      openKanjiDictionary("生", value => {picked=value;});
      read("い・きる").click();
      ok("编辑单字不重复送假名", !d.open && picked === "い");
      openKanjiDictionary("生きる", value => {picked=value;});
      read("いきる").click();
      ok("整词回填包含送假名", !d.open && picked === "いきる");
      openKanjiDictionary("生き", value => {picked=value;});
      match("生").click();
      read("い・きる").click();
      ok("动词分词片段只填入已有的送假名", !d.open && picked === "いき");
      openKanjiDictionary("明日", value => {picked=value;});
      d.close();
      setDictionary(true);
      state.token = {text:"今日", language:"ja"};
      $("kanjiFromWord").click();
      read("きょう").click();
      ok("查词侧栏跟随所点词、取消后不触发过期回调", picked==="いき" && actions.at(-1)[1] === "きょう");
      d.close();
      const token = {text:"明日",reading:"あした",language:"ja"};
      state.lines = [{text:"明日",tokens:[token]}];
      onEvent("segmentEditor",{generation:1,index:0,picked:0});
      $("lookupWord").click();
      read("あす").click();
      ok("真实逐词编辑器保留草稿，不覆盖已保存读音",
        $("segmentDialog").open && $("correctReading").value==="あす" && token.reading==="あした");
      ok("反复打开只加载一次", document.querySelectorAll('script[src="kanji-data.js"]').length===1);
      window.kanjiResult = {checks, errors: window.__errors};
    })().catch(e => window.kanjiResult = {errors:[e.message,e.stack,...window.__errors]});
    """

    def capture(name):
        if name in {"dark", "light"}:
            view.grab().save(str(output / f"kanji-{name}.png"))

    def finish(value):
        if not value:
            return
        timer.stop()
        result = json.loads(value)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        app.exit(1 if result["errors"] else 0)

    def poll():
        page.runJavaScript("window.kanjiCapture || ''", capture)
        page.runJavaScript("JSON.stringify(window.kanjiResult) || ''", finish)

    def start(ok):
        if not ok:
            app.exit(2)
            return
        page.runJavaScript(script)
        timer.start(100)

    timer.timeout.connect(poll)
    page.loadFinished.connect(start)
    page.setUrl(QUrl.fromLocalFile(str(ROOT / "web/index.html")))
    QTimer.singleShot(15000, lambda: app.exit(2))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
