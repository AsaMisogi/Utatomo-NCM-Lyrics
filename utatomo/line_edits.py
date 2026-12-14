"""把练唱稿投影到歌词行；歌曲原文、用户分段和音轨时间是三个不同的数据。"""

import json
import re
from copy import deepcopy

from .language import HAN, KANA, ruby_parts


def note_tags(values):
    """笔记是有顺序的纯文本标签；剪掉首尾空白并去重，保留同一行的录入顺序。"""
    if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
        raise ValueError("笔记标签格式不正确。")
    tags = list(dict.fromkeys(v.strip() for v in values if v.strip()))
    if len(tags) > 16 or any(len(t) > 80 or len(t.splitlines()) != 1 for t in tags):
        raise ValueError("每句最多 16 个标签，每个标签最多 80 个字且不能换行。")
    return tags


def edit_fields(line, value):
    """把两种编辑模式收敛成同一份练唱稿；不接收前端传来的词典、作用域或计时。"""
    source = line.get("editSource", line)
    fields = {k: str(value.get(k, "")).strip() for k in ("original", "kana", "roman")}
    # 逐词稿中的 original 只是为整句显示/导出生成的副本。例如原词「𠮷/」后
    # 有换气时这里会出现「𠮷//」，须从 parts + cuts 还原，而不是按旧版斜线语法解析。
    if "parts" in value or fields["original"] == source["text"]:
        fields["original"] = ""
    if any(v and (len(v) > 2000 or len(v.splitlines()) != 1 or any(not s.strip() for s in v.split("/")))
           for v in fields.values()):
        raise ValueError("斜线之间不能为空，每项最多 2000 字，不能换行。")
    if value.get("clearText") and not fields["original"] and source["text"]:
        fields["clearText"] = True
    if "parts" in value:
        # 手动分词以原始字符为准；换气符和分词独立，歌词本身含 / 也不会被删掉。
        system = value.get("readingSystem", "default")
        if system not in ("default", "jyutping"):
            raise ValueError("请选择日语 / 英语或粤语注音。")
        parts = _read_parts(value["parts"])
        # 逐词编辑器的语言开关来自“修改前”的行。改写成日语时，以新词面或
        # 汉字的显式假名为准；没改语言的粤拼仍须严格验证声调，英语音标不参与判断。
        if system == "jyutping" and any(
            KANA.search(p["text"]) or (HAN.search(p["text"]) and KANA.search(p.get("reading", "")))
            for p in parts
        ):
            system = "default"
        if system == "jyutping":
            for part in parts:
                if HAN.search(part["text"]) and part.get("reading"):
                    reading = " ".join(part["reading"].lower().split())
                    if not re.fullmatch(r"[a-z]+[1-6](?: [a-z]+[1-6])*", reading):
                        raise ValueError(f"「{part['text']}」的粤拼请使用字母和 1–6 声调数字，例如 ngo5。")
                    part["reading"] = reading
        text = "".join(p["text"] for p in parts)
        cuts = value.get("cuts", [])
        if (not isinstance(cuts, list) or any(type(c) is not int or not 0 < c < len(text) for c in cuts)
                or sorted(set(cuts)) != cuts):
            raise ValueError("请在两个字之间分段。")
        if text.strip():
            marked = "/".join(text[a:b] for a, b in zip([0, *cuts], [*cuts, len(text)]))
            fields.update(parts=parts, readingSystem=system, cuts=cuts,
                          original=marked if cuts or text != source["text"] else "")
            fields.pop("clearText", None)
        else:
            fields.update(original="", clearText=True)
    tags = note_tags(value.get("notes", line.get("segments", {}).get("notes", [])))
    if tags:
        fields["notes"] = tags
    return fields


def _read_parts(raw):
    """仅存用户输入和原词索引。reading 缺省沿用原词，显式空串则撤销旧版位置修正。"""
    if not isinstance(raw, list) or len(raw) > 2000:
        raise ValueError("每句最多 2000 字。")
    parts, length = [], 0
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"]:
            raise ValueError("请填写或删除空词。")
        part = {"text": item["text"]}
        length += len(part["text"])
        if length > 2000 or len(part["text"].splitlines()) != 1:
            raise ValueError("每句最多 2000 字，不能换行。")
        if type(item.get("origin")) is int and 0 <= item["origin"] < 2000:
            part["origin"] = item["origin"]
        for key in ("reading", "roman"):
            if key not in item:
                continue
            text = item[key]
            if not isinstance(text, str) or len(text) > 2000 or len(text.splitlines()) > 1:
                raise ValueError("每个词的注音最多 2000 字，不能换行。")
            part[key] = text.strip()
        parts.append(part)
    return parts


def apply_text(line, fields):
    """只插斜线时保留词典、逐字时间及原文注音；换字才重算读音，退到行级时间。

    源行保留到恢复操作。存盘的只有按原文定位的差异，不复制整份带词典的歌词。
    """
    source = line.get("editSource", line)
    edit = fields.get("original", "")
    # 历史资料用空 original 表示恢复；显式清空才移除全部文字，行与时间锚点仍在。
    plain = "" if fields.get("clearText") else (edit.replace("/", "") if edit else source["text"])
    cuts, n = [], 0
    if fields.get("parts"):
        plain = "".join(part["text"] for part in fields["parts"])
        cuts = fields.get("cuts", [])
    else:
        for char in edit:
            if char == "/":
                cuts.append(n)
            else:
                n += 1
    # 只改笔记/断点不能回滚后来修过的词音、翻译；改写新文本才重新分词。
    # 逐词稿总从源行投影，避免「恢复原句」仍然沿用上一次手动合并的词。
    manual = fields.get("parts") or line.get("segments", {}).get("parts")
    result = deepcopy(line if line["text"] == plain and not manual else source)
    result.pop("editSource", None)
    result.update(breaks=cuts, segments=fields, translation=line.get("translation", ""))
    if "machineTranslation" in line:
        result["machineTranslation"] = line["machineTranslation"]
    if edit or fields.get("clearText") or fields.get("parts"):
        result["editSource"] = {k: v for k, v in source.items() if k not in ("segments", "breaks")}
    if result["text"] != plain:
        if KANA.search(plain) and result.get("language") == "zh":
            result["language"] = "ja"
        for key in (
            "tokens",
            "cantoneseTokens",
            "inlineReadings",
            "pronunciation",
            "readingReferences",
        ):
            result.pop(key, None)
        result.update(
            text=plain, words=[], timing="none" if source["start"] is None else "line"
        )
    return result


def _new_word(annotator, text, cantonese):
    """用户拆开/合并的范围不再是原词。以新词为整体重新查询，不猜各字各占几拍。"""
    if cantonese:
        tokens = annotator._cantonese_tokens({"text": text}, "", "")
    else:
        tokens = annotator.annotate(text)
    if len(tokens) == 1 and tokens[0]["text"] == text:
        return dict(tokens[0])
    if not text.strip():
        language = ""
    elif KANA.search(text) or HAN.search(text):
        language = "zh" if cantonese else "ja"
    else:
        language = "en" if re.search(r"[A-Za-z]", text) else ""
    if language == "ja":
        reading = "".join(t["reading"] or t.get("kanaPronunciation") or t["text"] for t in tokens)
    else:
        reading = " ".join(t["reading"] for t in tokens if t["reading"])
    return dict(text=text, lemma=text, reading=reading, language=language,
                pos="自定词组", source="按词组推测")


def annotate_edit(annotator, line, scope):
    """保存、换歌重载走同一条路径。仅重建用户明确保存的词组，保持查词、导出与浮窗一致。

    用 origin 而非当前起点找原词：删掉前面的字后，后面的特殊唱法和词典原形仍属于原词。
    原行与新文本没有共同边界时，才按用户划定的单词重新推测读音。
    """
    if "tokens" not in line:
        annotator.enrich([line], scope)
    fields = line["segments"]
    if not fields.get("parts"):
        return line
    yue = fields["readingSystem"] == "jyutping"
    key = "cantoneseTokens" if yue else "tokens"
    source = line["editSource"].get(key, [])
    automatic = {(t["tokenStart"], t["text"]): t for t in line.get(key, [])}
    tokens, start = [], 0
    line_key = json.dumps([line["start"], line["text"]], ensure_ascii=False)
    for part in fields["parts"]:
        text, origin = part["text"], part.get("origin", -1)
        if 0 <= origin < len(source) and source[origin]["text"] == text:
            token = dict(source[origin])
        elif (start, text) in automatic:
            token = dict(automatic[start, text])
        else:
            token = _new_word(annotator, text, yue)
        token.update(scope=scope, lineKey=line_key, tokenStart=start,
                     readingSystem="jyutping" if token["language"] == "zh" else "default")
        if "readingCandidates" not in token:
            token["readingCandidates"] = ([dict(reading=token["reading"], source=token["source"])]
                                          if token["reading"] else [])
        if "reading" in part:
            if part["reading"]:
                token.update(reading=part["reading"], source="本句用户校正", readingConflict=False)
            elif "beforeCorrection" in token:
                token.update(token["beforeCorrection"])
        if not yue and HAN.search(text) and KANA.search(part.get("reading", "")):
            token.update(language="ja", readingSystem="default")
        if token["language"] == "ja":
            if part.get("roman"):
                token["manualRomaji"] = part["roman"]
            # 手写的整词注音不再按送假名分拆；自动词仍沿用原来的精细 ruby。
            token["rubyParts"] = ([dict(text=text, reading=token["reading"])] if part.get("reading")
                                  else ruby_parts(text, token["reading"]))
        tokens.append(token)
        start += len(text)
    if not yue:
        line.pop("cantoneseTokens", None)
        annotator.apply_romaji(tokens)
    line[key] = tokens
    return line
