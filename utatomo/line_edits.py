"""把练唱稿投影到歌词行；歌曲原文、用户分段和音轨时间是三个不同的数据。"""

from copy import deepcopy


def note_tags(values):
    """笔记是有顺序的纯文本标签；剪掉首尾空白并去重，保留同一行的录入顺序。"""
    if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
        raise ValueError("笔记标签格式不正确。")
    tags = list(dict.fromkeys(v.strip() for v in values if v.strip()))
    if len(tags) > 16 or any(len(t) > 80 or len(t.splitlines()) != 1 for t in tags):
        raise ValueError("每句最多 16 个标签，每个标签最多 80 个字且不能换行。")
    return tags


def apply_text(line, fields):
    """只插斜线时保留词典、逐字时间及原文注音；换字才重算读音，退到行级时间。

    源行保留到恢复操作。存盘的只有按原文定位的差异，不复制整份带词典的歌词。
    """
    source = line.get("editSource", line)
    edit = fields.get("original", "")
    # 历史资料用空 original 表示恢复；显式清空才移除全部文字，行与时间锚点仍在。
    plain = "" if fields.get("clearText") else (edit.replace("/", "") if edit else source["text"])
    cuts, n = [], 0
    for char in edit:
        if char == "/":
            cuts.append(n)
        else:
            n += 1
    # 只改笔记/断点不能回滚后来修过的词音、翻译；改写新文本才重新分词。
    result = deepcopy(line if line["text"] == plain else source)
    result.pop("editSource", None)
    result.update(breaks=cuts, segments=fields, translation=line.get("translation", ""))
    if "machineTranslation" in line:
        result["machineTranslation"] = line["machineTranslation"]
    if edit or fields.get("clearText"):
        result["editSource"] = {k: v for k, v in source.items() if k not in ("segments", "breaks")}
    if result["text"] != plain:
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
