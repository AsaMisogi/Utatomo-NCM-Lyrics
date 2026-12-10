"""从正在使用的练唱稿导出，不回读原始歌词，也不外发词典、曲库路径或个人设置。"""

import html
import json
import re
from dataclasses import dataclass

FORMATS = {"lrc": "LRC 歌词", "srt": "SubRip 字幕", "vtt": "WebVTT 字幕",
           "md": "Markdown", "txt": "纯文本", "json": "结构化歌词", "png": "PNG 图片"}
TIMED = {"lrc", "srt", "vtt"}


@dataclass
class Score:
    title: str
    artist: str
    duration: int
    lines: list


def capture_score(lines, title, artist, duration):
    """固定打开导出窗口那一刻的谱面。只复制结果字段；后续切歌、改词不会串入。"""
    if not lines:
        raise ValueError("请先打开一份歌词。")
    rows = []
    for line in lines:
        # 中文用粤拼词组（含英语 IPA），不导出同形汉字的日语猜读。
        tokens = line.get("cantoneseTokens", line.get("tokens", []))
        rows.append(dict(text=line["text"], start=line["start"], end=line["end"],
                         translation=line.get("translation", ""), timing=line["timing"],
                         segments=dict(line.get("segments") or {}),
                         words=[dict(w) for w in line.get("words", [])],
                         tokens=[{k: t.get(k, "") for k in ("text", "reading", "romaji", "language")}
                                 for t in tokens]))
    return Score(title or "练唱谱", artist, duration or 0, rows)


def _project(line, reading, cuts, translation, notes=False):
    """原文与两种手写读音的断点相互独立，不把原文的字数当成读音的字数。"""
    fields = line["segments"]
    row = {k: line[k] for k in ("text", "start", "end", "timing", "words")}
    if cuts and fields.get("original"):
        row["segmentedText"] = fields["original"]
    if translation and line["translation"]:
        row["translation"] = line["translation"]
    # 私人练唱笔记与原文、译文各自独立；明确勾选后才写入分享文件。
    if notes and fields.get("notes"):
        row["notes"] = list(fields["notes"])
    if reading == "none":
        return row
    modes = ("kana", "roman") if reading == "both" else (reading,)
    readings = {}
    for mode in modes:
        if manual := fields.get(mode):
            readings[mode] = manual if cuts else manual.replace("/", "")
            continue
        # 不把没有读音的整行原文重复输出；有注音时仍保留中间的假名、空格和标点。
        parts = [(t["romaji"] if mode == "roman" else "") or t["reading"] for t in line["tokens"]]
        if any(parts):
            # 罗马音及粤拼按词留空隙，保留原有标点，不把相邻音节黏成一个词。
            output = ""
            for t, note in zip(line["tokens"], parts):
                part = note or t["text"]
                if output and part and output[-1].isascii() and output[-1].isalnum() and part[0].isascii() and part[0].isalnum():
                    output += " "
                output += part
            readings[mode] = output
    if readings:
        row["readings"] = readings
    # JSON 保留自动/修正后的逐词映射。整行手填读音优先，不能声称它已对齐到词。
    keys = [("roman" if mode == "roman" else "reading", mode) for mode in modes if not fields.get(mode)]
    if keys and readings:
        row["tokens"] = [dict(text=t["text"], **{k: (t["romaji"] if m == "roman" else "") or t["reading"]
                                                for k, m in keys}) for t in line["tokens"]]
    return row


def _layers(row):
    """人读格式按原文、所选读音、译文排列；两种模式相同的 IPA / 粤拼只显示一次。"""
    return [row.get("segmentedText", row["text"]), *dict.fromkeys(row.get("readings", {}).values()),
            *([row["translation"]] if row.get("translation") else []),
            *(["笔记：" + " · ".join(row["notes"])] if row.get("notes") else [])]


def _stamp(ms, fmt):
    seconds, milli = divmod(ms, 1000)
    minutes, sec = divmod(seconds, 60)
    if fmt == "lrc":
        return f"[{minutes:02}:{sec:02}.{milli:03}]"
    hours, minute = divmod(minutes, 60)
    sep = "," if fmt == "srt" else "."
    return f"{hours:02}:{minute:02}:{sec:02}{sep}{milli:03}"


def _markdown(value):
    # 歌词是文本。保留星号、括号等原字符的显示效果，不让其变成标题、链接或 HTML。
    return re.sub(r"([\\`*_{}\[\]()#+.!|~>\-])", r"\\\1", html.escape(value, quote=False))


def filename(title, first, last, total):
    """仅用曲名建议文件名，避免 Windows 禁用字符、设备名及导出覆盖同名源歌词。"""
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip(" .")[:80] or "歌词"
    if re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)", stem, re.I):
        stem = "_" + stem
    return stem + (" - 练唱谱" if (first, last) == (1, total) else f" - 第{first}至{last}句")


def build_export(score, options):
    """统一范围与字段后再选格式；返回扩展名、建议文件名和文件内容，不触碰源文件。"""
    fmt, reading = options["format"], options["reading"]
    first, last = options["first"], options["last"]
    if fmt not in FORMATS or reading not in {"none", "kana", "roman", "both"}:
        raise ValueError("请选择有效的导出格式和注音。")
    if not (type(first) is type(last) is int and 1 <= first <= last <= len(score.lines)):
        raise ValueError("请选择有效的起止句。")
    rows = [_project(line, reading, options["segments"], options["translation"], options.get("notes", False))
            for line in score.lines[first-1:last]]
    if fmt in TIMED and any(r["start"] is None for r in rows):
        raise ValueError("所选歌词没有时间标签，请改用 TXT、Markdown、JSON 或图片。")
    stem = filename(score.title, first, last, len(score.lines))
    if fmt == "json":
        data = dict(schema="utatomo.score/1", title=score.title, artist=score.artist,
                    firstLine=first, lastLine=last, lines=rows)
        result = json.dumps(data, ensure_ascii=False, indent=2)
    elif fmt == "png":
        from .score_image import render_images
        ext, image = render_images(score.title, score.artist, rows, _layers)
        return ext, stem, image
    elif fmt == "lrc":
        # 一句只有一个时间标签，避免播放器把读音或译文误当成下一句。
        result = "\n".join(_stamp(r["start"], fmt) + "　｜　".join(_layers(r)).rstrip() for r in rows)
    elif fmt in {"srt", "vtt"}:
        cues = []
        for index, row in enumerate(rows, first-1):
            lines = [html.escape(s, quote=False) for s in _layers(row) if s.strip()]
            if not lines:
                continue  # 空时间标签只结束前一句，不生成没有文字的字幕。
            start, end = row["start"], row["end"]
            if end is None or end <= start:
                # 从完整时间轴取下一句，节选末句不会因为截断范围而被拉长。
                following = score.lines[index+1]["start"] if index+1 < len(score.lines) else None
                end = next((t for t in (following, score.duration) if t and t > start), start+3000)
            cues.append("\n".join([str(len(cues)+1), _stamp(start, fmt)+" --> "+_stamp(end, fmt), *lines]))
        if not cues:
            raise ValueError("所选范围只有间奏，请至少选择一句有文字的歌词。")
        result = ("WEBVTT\n\n" if fmt == "vtt" else "") + "\n\n".join(cues)
    elif fmt == "md":
        result = "# " + _markdown(score.title) + "\n\n" + "\n\n".join(
            "  \n".join(map(_markdown, _layers(r))) for r in rows)
    else:
        result = "\n\n".join("\n".join(_layers(r)) for r in rows)
    return fmt, stem, (result + "\n").encode("utf-8")
