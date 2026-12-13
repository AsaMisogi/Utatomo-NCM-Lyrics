/* 离线读音检索。与查词侧栏的在线释义互不依赖；没有歌曲、没有网络也可用。
 * 词库在第一次打开时按需载入，不放宽页面的 connect-src，也不写用户的搜索历史。 */
"use strict";
(() => {
  const dialog = $("kanjiDialog"), search = $("kanjiSearch"), filter = $("kanjiFilter");
  const list = $("kanjiList"), detail = $("kanjiDetails"), hint = $("kanjiHint");
  const types = {kun:"训读", on:"音读", name:"人名读法", word:"词语"};
  let database, loading = false, editor = null, target = "";

  function element(tag, className, text = "") {
    const el = document.createElement(tag);
    el.className = className;
    el.textContent = text;
    return el;
  }

  function hiragana(text) {
    return text.normalize("NFKC").replace(/[ァ-ヶ]/g, c => String.fromCharCode(c.charCodeAt(0) - 96));
  }

  // KANJIDIC 的 "." 分隔汉字和送假名，"-" 只表示接头、接尾，均不读出。
  // 同时索引「い」和「いきる」，避免仅凭听到的一个汉字无法反查「生」。
  function kana(text) {
    return hiragana(text).replace(/[-.・\s]/g, "");
  }

  function readingOf(query) {
    let text = kana(query).toLowerCase().replace(/’/g, "'")
      .replace(/ā/g, "aa").replace(/ī/g, "ii").replace(/ū/g, "uu")
      .replace(/ē/g, "ee").replace(/ō/g, "ou");
    if (/^[ぁ-ゖー]+$/.test(text)) return text;
    if (!/^[a-z']+$/.test(text)) return "";

    // 与歌词分析共用转写表。按最长音节解析，先处理撥音与跨音节的促音。
    let result = "";
    while (text) {
      if (text.startsWith("n'") || text === "nn") {
        result += "ん";
        text = text.slice(2);
      } else if (/^n(?![aeiouy])/.test(text)) {
        result += "ん";
        text = text.slice(1);
      } else if (/^(?:tch|([^aeioun])\1)/.test(text)) {
        result += "っ";
        text = text.slice(1);
      } else {
        const key = [3, 2, 1].map(n => text.slice(0, n)).find(k => Object.hasOwn(database.romaji, k));
        if (!key) return "";
        result += database.romaji[key];
        text = text.slice(key.length);
      }
    }
    return result;
  }

  function indexData({characters, words, romaji}) {
    const glyphs = new Map(), sounds = new Map();
    function add(key, entry, kind) {
      if (!key) return;
      if (!sounds.has(key)) sounds.set(key, []);
      sounds.get(key).push({entry, kind});
    }
    for (const [text, on, kun, name, strokes, gloss] of characters) {
      const entry = {text, on, kun, name, strokes, gloss};
      glyphs.set(text, entry);
      for (const kind of ["kun", "on", "name"]) {
        const keys = new Set();
        for (const value of entry[kind]) {
          keys.add(kana(value));
          if (value.includes(".")) keys.add(kana(value.split(".")[0]));
        }
        for (const key of keys) add(key, entry, kind);
      }
    }
    // 单字作独立词时的读法可能和字典的字音不同，保留为独立词条，不冒充训读。
    const terms = words.map(([text, readings]) => {
      const entry = {text, readings};
      for (const [value] of readings) add(value, entry, "word");
      return entry;
    });
    return {glyphs, sounds, terms, romaji};
  }

  function lookup(query, sound, scope) {
    if (!query) return [];
    if (sound) {
      // 有些音同时出现于音、训、名几组。只列一次字，详情仍展示各组并标出命中项。
      const found = new Map(), names = [];
      for (const match of database.sounds.get(sound) || []) {
        if (scope && match.kind !== scope) continue;
        if (match.kind === "name") names.push(match);
        else if (!found.has(match.entry)) found.set(match.entry, match);
      }
      // 听歌反查时把仅见于人名的读法放到常用字词之后。
      for (const match of names) if (!found.has(match.entry)) found.set(match.entry, match);
      return [...found.values()];
    }
    const results = [];
    if (scope !== "word") {
      for (const char of new Set(query)) {
        const entry = database.glyphs.get(char);
        if (entry && (!scope || entry[scope].length)) results.push({entry, kind:scope});
      }
    }
    if (!scope || scope === "word") {
      // 查「明日」时，整词读法优先于拆字；查「生」时，优先看这个字的音训。
      const afterCharacters = results.length;
      for (const entry of database.terms) {
        if (!entry.text.includes(query)) continue;
        const result = {entry, kind:"word"};
        if (entry.text === query) results.splice(database.glyphs.has(query) ? afterCharacters : 0, 0, result);
        else results.push(result);
      }
    }
    return results;
  }

  function readingButton(entry, value, sound) {
    const [root, suffix] = value.split(".");
    const button = element("button", "kanji-reading", root);
    button.type = "button";
    button.lang = "ja";
    if (suffix) button.append(element("span", "kanji-okuri", "・" + suffix));
    const full = kana(value), stem = kana(root);
    button.classList.toggle("hit", !!sound && (sound === full || sound === stem));
    // 编辑对象来自打开时的原词，不能随着搜索框变化。只改一个「生」就只回填
    // 「い」，编辑整个「生きる」或独立查阅则使用「いきる」。回填不替用户保存。
    let picked = full;
    if (editor && suffix && target.startsWith(entry.text)) {
      // 形态分析可能把「生き」单独分词，送假名只取词面已经有的部分。
      // 词尾不吻合时不猜动词变形，按按钮显示的完整读法回填，交由用户校对。
      const tail = hiragana(target.slice(entry.text.length));
      if (hiragana(suffix).startsWith(tail)) picked = stem + tail;
    }
    button.title = (editor ? "填入 " : "复制 ") + picked;
    button.setAttribute("aria-label", button.textContent + "，" + button.title);
    button.onclick = () => {
      if (!editor) {
        action("copyKana", picked);
        return;
      }
      const pick = editor;
      dialog.close();
      pick(picked);
    };
    return button;
  }

  function describe({entry, kind}, sound) {
    const header = element("div", "kanji-head");
    const title = element("h3", entry.readings ? "kanji-term" : "kanji-glyph", entry.text);
    title.lang = "ja";
    header.append(title);
    detail.replaceChildren(header);
    detail.scrollTop = 0;
    hint.textContent = editor ? (target ? "点读音填入「" + target + "」的注音" : "点读音填入当前词") : "点读音复制平假名";
    if (entry.readings) {
      header.append(element("span", "kanji-meta", "词语 · " + entry.readings.length + " 种读法"));
      for (const [value, gloss] of entry.readings) {
        const row = element("div", "kanji-meaning");
        row.append(readingButton(entry, value, sound), element("span", "", gloss));
        detail.append(row);
      }
      return;
    }
    const meta = element("div", "kanji-meta", "汉字 · " + entry.strokes + " 画");
    if (entry.gloss) meta.append(element("div", "kanji-gloss", entry.gloss));
    header.append(meta);
    for (const type of ["kun", "on", "name"]) {
      if (!entry[type].length || (filter.value && filter.value !== type)) continue;
      const names = type === "name";
      const group = element(names ? "details" : "div", "kanji-group");
      if (names) group.open = kind === "name";
      const label = element(names ? "summary" : "h4", "kanji-label", types[type]);
      if (type === "kun" && entry.kun.some(r => r.includes("."))) {
        label.append(element("span", "", "「・」后是送假名" + (editor && target === entry.text ? "，单字不填" : "")));
      }
      const buttons = element("div", "kanji-buttons");
      buttons.append(...entry[type].map(value => readingButton(entry, value, sound)));
      group.append(label, buttons);
      detail.append(group);
    }
    if (!entry.on.length && !entry.kun.length && !entry.name.length)
      detail.append(element("p", "", "这个字暂无日语读音。"));
  }

  function examples(message) {
    detail.append(element("p", "kanji-message", message));
    const row = element("div", "kanji-buttons");
    for (const term of ["生", "明日", "あす", "sora"]) {
      const button = element("button", "kanji-reading", term);
      button.onclick = () => {
        search.value = term;
        filter.value = "";
        refresh();
        search.select();
      };
      row.append(button);
    }
    detail.append(row);
  }

  function refresh() {
    if (!database || !dialog.open) return;
    const query = search.value.trim(), sound = readingOf(query);
    const matches = lookup(query, sound, filter.value);
    list.replaceChildren();
    list.scrollTop = 0;
    detail.replaceChildren();
    hint.textContent = "";
    $("kanjiCount").textContent = matches.length + " 项";
    if (!matches.length) {
      examples(query ? "没查到匹配项。试试单个日文汉字、词语原形或完整读音。" : "输入日文汉字、词语或读音，或试试下面的查法。");
      return;
    }
    // 生、同音单假名等可命中上百条，只创建首屏及少量候选，后续按需追加。
    let cursor = 0, selected;
    function appendNext() {
      const end = Math.min(cursor + 40, matches.length);
      for (; cursor < end; cursor++) {
        const match = matches[cursor], entry = match.entry;
        const button = element("button", "kanji-item");
        const title = element("span", "", entry.text);
        title.lang = "ja";
        button.append(title, element("span", "kanji-kind", types[match.kind] || "汉字"));
        button.tabIndex = -1;
        button.onclick = () => {
          if (selected) {
            selected.removeAttribute("aria-current");
            selected.tabIndex = -1;
          }
          selected = button;
          selected.setAttribute("aria-current", "true");
          selected.tabIndex = 0;
          describe(match, sound);
        };
        list.append(button);
        if (!cursor) button.click();
      }
      if (cursor < matches.length) {
        const more = element("button", "kanji-more", "更多结果");
        more.onclick = () => {
          const first = cursor;
          more.remove();
          appendNext();
          list.children[first].click();
          list.children[first].focus();
        };
        list.append(more);
      }
    }
    appendNext();
  }

  function load() {
    if (loading) return;
    loading = true;
    detail.textContent = "正在打开本地字典…";
    const script = document.createElement("script");
    script.src = "kanji-data.js";
    script.onload = () => {
      database = indexData(window.kanjiData);
      delete window.kanjiData;
      refresh();
    };
    script.onerror = () => {
      loading = false;
      detail.textContent = "未能加载离线字典。请检查便携包是否解压完整，再重新打开。";
    };
    document.head.append(script);
  }

  window.openKanjiDictionary = (query = "", onPick) => {
    if (dialog.open) return;
    editor = typeof onPick === "function" ? onPick : null;
    target = query.trim();
    search.value = target || "生";
    filter.value = "";
    dialog.showModal();
    search.select();
    if (database) refresh();
    else load();
  };
  dialog.addEventListener("close", () => {
    if (!dialog.open) editor = null;
  });
  search.addEventListener("input", event => { if (!event.isComposing) refresh(); });
  search.addEventListener("compositionend", refresh);
  // 列表只占一个 Tab 焦点，用户无需穿过几十个候选才能到达读音按钮。
  search.addEventListener("keydown", event => {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      list.querySelector("[aria-current]")?.focus();
    }
  });
  list.addEventListener("keydown", event => {
    if (!["ArrowDown","ArrowUp"].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === "ArrowDown" ? event.target.nextElementSibling : event.target.previousElementSibling;
    if (next?.classList.contains("kanji-item")) next.click();
    if (next) next.focus();
    else if (event.key === "ArrowUp") search.focus();
  });
  filter.onchange = refresh;
  $("openKanji").onclick = () => openKanjiDictionary();
  $("kanjiFromWord").onclick = () => openKanjiDictionary(state.token?.language === "ja" ? state.token.text : "");
})();
