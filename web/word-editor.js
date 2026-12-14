/* 逐词草稿。token 是只读的词典依据；仅将文字、边界、用户修改的读音写回练唱稿。
 * 断点用 Unicode 码点，不把斜线混入词面或音轨长度。改字只失效当前词的读音。
 */
"use strict";
const wordEditor = (() => {
  let words, selected, history, initial, initialWords, line;
  const text = $("wordText"), reading = $("correctReading"), roman = $("wordRoman");
  const list = $("wordList"), system = $("wordSystem");
  const size = value => Array.from(value).length;
  const blank = (text="", cuts=[]) => ({text, cuts, reading:"", roman:""});
  const error = message => { $("segmentError").textContent = message; };

  function load(current, picked) {
    line = current;
    const tokens = line.cantoneseTokens || line.tokens || [];
    system.value = line.cantoneseTokens ? "jyutping" : "default";
    // 纯汉字短句有时被判为中文。允许对这一句改用假名，不动文档的语言判断。
    system.hidden = !/[㐀-鿿々]/u.test(line.text) || /[ぁ-ゖァ-ヶ]/u.test(line.text);
    let cursor = 0;
    words = tokens.map((token, i) => {
      const start = cursor;
      cursor += size(token.text);
      const cuts = (line.breaks || []).filter(c => c >= start && c < cursor).map(c => c-start);
      const saved = line.segments?.parts?.[i];
      const origin = saved ? saved.origin : (line.editSource?.text ?? line.text) === line.text ? i : undefined;
      return {text:token.text, cuts, token, origin, reading:token.reading || "",
        roman:token.manualRomaji || "", saved};
    });
    if (!words.length) words.push(blank());
    selected = Number.isInteger(picked) && words[picked] ? picked : 0;
    history = [];
    const snapshot = payload();
    initial = JSON.stringify(snapshot);
    initialWords = JSON.stringify(snapshot.parts);
    render();
  }

  function payload() {
    let cursor = 0;
    const parts = [], cuts = [];
    for (const word of words) {
      if (!word.text) continue; // 在输入框直接删空也等同于删词。
      for (const at of word.cuts) if (cursor + at > 0) cuts.push(cursor + at);
      cursor += size(word.text);
      const part = {text:word.text, origin:word.origin};
      // 不把自动填入的值变成永久覆盖，特殊唱法、助词读法和新版本词典仍可生效。
      if (word.reading !== (word.token?.reading || "")) part.reading = word.reading;
      else if (word.saved?.reading !== undefined) part.reading = word.saved.reading;
      if (word.roman) part.roman = word.roman;
      parts.push(part);
    }
    return {parts, cuts, readingSystem:system.value};
  }

  function sync() {
    const word = words[selected];
    if (word.text !== text.value) {
      // 不能沿用旧词的词典原形。词首换气仍保留，词内换气因改字无法对齐而清除。
      words[selected] = blank(text.value, word.cuts.includes(0) ? [0] : []);
      if (reading.value === word.reading) reading.value = "";
      if (roman.value === word.roman) roman.value = "";
      showSuggestions();
    }
    words[selected].reading = reading.value;
    words[selected].roman = roman.value;
  }

  function drawChip(chip, word) {
    const top = document.createElement("small"), base = document.createElement("span");
    const originalRoman = word.token?.reading === word.reading ? word.token?.romaji : "";
    top.textContent = (state.romaji && (word.roman || originalRoman)) || word.reading;
    const chars = Array.from(word.text);
    for (const cut of [...word.cuts].reverse()) chars.splice(cut, 0, " / ");
    base.textContent = !word.text ? "新词" : chars.join("").trim() || "空格";
    chip.replaceChildren(top, base);
  }

  function showSuggestions() {
    const word = words[selected];
    const yue = system.value === "jyutping" && /[㐀-鿿々]/u.test(word.text);
    const english = /^[A-Za-z'’ ]+$/.test(word.text);
    $("wordReadingLabel").textContent = yue ? "粤拼" : english ? "音标 / 注音" : "假名 / 注音";
    reading.placeholder = yue ? "如 ngo5；留空恢复" : "留空恢复自动读音";
    $("wordRomanLabel").hidden = yue || english;
    $("lookupWord").hidden = yue || english;
    const candidates = $("readingCandidates");
    candidates.replaceChildren();
    const seen = new Set();
    for (const item of word.token?.readingCandidates || []) {
      if (!item.reading || seen.has(item.reading)) continue;
      seen.add(item.reading);
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = [item.reading, item.romaji, item.source].filter(Boolean).join(" · ");
      button.onclick = () => fillReading(item.reading);
      candidates.append(button);
    }
    if (word.token?.reading || word.reading || word.roman) {
      const clear = document.createElement("button");
      clear.type = "button";
      clear.textContent = "恢复自动读音";
      clear.onclick = () => { roman.value = ""; fillReading(""); };
      candidates.append(clear);
    }
  }

  function render() {
    error("");
    list.replaceChildren(...words.map((word, i) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.setAttribute("aria-pressed", String(i === selected));
      chip.onclick = () => { sync(); selected=i; render(); reading.focus(); reading.select(); };
      drawChip(chip, word);
      return chip;
    }));
    const word = words[selected];
    text.value = word.text;
    text.setSelectionRange(0, 0);
    reading.value = word.reading;
    roman.value = word.roman;
    roman.placeholder = word.token?.reading === word.reading && word.token?.romaji
      ? word.token.romaji : "按假名自动生成";
    $("mergeWord").disabled = selected === words.length - 1;
    $("undoWord").disabled = !history.length;
    $("wordHint").textContent = line.segments?.kana || line.segments?.roman
      ? "本句有整句注音。修改词语后，逐词注音将替换整句注音。"
      : "把光标放在「当前词」中间可拆词或分段。只改读音和词界会保留逐字时间。";
    showSuggestions();
    reveal();
  }

  function reveal() {
    const chip = list.children[selected];
    if (list.scrollHeight > list.clientHeight) chip?.scrollIntoView({block:"nearest"});
  }

  function changedInput() {
    error("");
    sync();
    drawChip(list.children[selected], words[selected]);
    roman.placeholder = words[selected].token?.reading === reading.value && words[selected].token?.romaji
      ? words[selected].token.romaji : "按假名自动生成";
  }
  for (const field of [text, reading, roman]) field.oninput = changedInput;
  function fillReading(kana) {
    reading.value = kana;
    changedInput();
    reading.focus();
  }
  $("lookupWord").onclick = () => {
    const current = words[selected];
    openKanjiDictionary(text.value, kana => {
      if ($("segmentDialog").open && words[selected] === current) fillReading(kana);
    });
  };

  function remember() {
    sync();
    if (history.length === 32) history.shift();
    // 只复制可写草稿；只读词典、候选、原始练唱稿不随撤销栈重复复制。
    history.push({words:words.map(w=>({...w})), selected, system:system.value});
  }
  $("undoWord").onclick = () => {
    const previous = history.pop();
    words = previous.words; selected = previous.selected; system.value = previous.system;
    render();
  };
  system.onchange = () => {
    remember();
    history.at(-1).system = system.value === "default" ? "jyutping" : "default";
    words = words.map(word => /[㐀-鿿々]/u.test(word.text) ? blank(word.text, word.cuts) : word);
    render();
  };
  $("splitWord").onclick = () => {
    const pos = text.selectionStart, chars = Array.from(text.value);
    const index = size(text.value.slice(0, pos));
    if (!pos || pos >= text.value.length || chars.slice(0,index).join("").length !== pos) {
      text.focus();
      if (chars.length > 1) {
        const middle = chars.slice(0, Math.floor(chars.length/2)).join("").length;
        text.setSelectionRange(middle,middle);
      }
      error("请把光标放在「当前词」的两个字之间，再点拆词。");
      return;
    }
    remember();
    const cuts = words[selected].cuts;
    words.splice(selected, 1,
      blank(text.value.slice(0,pos), cuts.filter(c=>c<index)),
      blank(text.value.slice(pos), cuts.filter(c=>c>=index).map(c=>c-index)));
    render(); reading.focus();
  };
  $("mergeWord").onclick = () => {
    remember();
    const a = words[selected], b = words[selected+1];
    words.splice(selected, 2, blank(a.text+b.text, [...a.cuts,...b.cuts.map(c=>c+size(a.text))]));
    render();
    text.focus(); text.setSelectionRange(a.text.length,a.text.length);
  };
  $("cutWord").onclick = () => {
    const pos = size(text.value.slice(0,text.selectionStart));
    const after = pos === size(text.value);
    const index = selected + (after ? 1 : 0), at = after ? 0 : pos;
    if ((!index && !at) || !words[index]?.text) {
      error("请选中下一段的第一个词，或将光标放在两个字之间。"); return;
    }
    remember();
    const cuts = words[index].cuts;
    words[index].cuts = cuts.includes(at) ? cuts.filter(c=>c!==at) : [...cuts,at].sort((a,b)=>a-b);
    render();
    text.focus();
    const caret = Array.from(text.value).slice(0,pos).join("").length;
    text.setSelectionRange(caret,caret);
  };
  $("addWord").onclick = () => {
    remember();
    words.splice(++selected, 0, blank());
    render(); text.focus();
  };
  $("removeWord").onclick = () => {
    remember();
    words.splice(selected,1);
    if (!words.length) words.push(blank());
    if (!selected) words[0].cuts = words[0].cuts.filter(c=>c>0);
    selected = Math.min(selected, words.length-1);
    render(); text.focus();
  };
  function fields() {
    sync();
    const draft = payload();
    // 旧版三栏的唱法没有词级映射。只增删换气点时仍可原样保留它们；
    // 真正修改词语或注音时才改为逐词显示，否则旧的整句读音会把新读音盖住。
    if (draft.readingSystem === (line.cantoneseTokens ? "jyutping" : "default") &&
        JSON.stringify(draft.parts) === initialWords) {
      draft.kana = line.segments?.kana || "";
      draft.roman = line.segments?.roman || "";
    }
    return draft;
  }
  return {load, reveal, fields, get picked(){return selected;},
    changed(){sync(); return JSON.stringify(payload()) !== initial;}};
})();
