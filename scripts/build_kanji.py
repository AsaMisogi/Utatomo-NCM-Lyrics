"""生成离线日语读音字典。更新：python scripts/build_kanji.py --refresh。

仅维护词库时下载；日常启动、单元测试、便携包构建均使用仓库内已审核的快照。
原始资料与摘编数据均按 CC BY-SA 4.0 分发，来源及字段说明见 docs/日语字典.md。
"""

import argparse
import gzip
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from utatomo.readings import ROMAJI, hira

CACHE = ROOT / "build/kanji"
DATA = ROOT / "web/kanji-data.js"
NOTICES = ROOT / "docs/licenses/EDRDG"
SOURCE = "https://www.edrdg.org/pub/Nihongo/"


def records(path, tag):
    """逐条读入，保留上游 DTD 对 JMdict 实体（如仅供检索的写法）的解释。"""
    with gzip.open(path) as stream:
        for _, entry in ET.iterparse(stream):
            if entry.tag == tag:
                yield entry
                entry.clear()


def texts(parent, query):
    # 保留词典给出的顺序，同一条内的重音分类等重复项只显示一次。
    return list(dict.fromkeys(node.text for node in parent.findall(query) if node.text))


def characters(path):
    """[字, 音读, 训读, 人名读法, 常规笔画数, 英文简义]。保留送假名分隔点。"""
    rows = []
    for entry in records(path, "character"):
        gloss = [n.text for n in entry.findall(".//meaning") if not n.get("m_lang")]
        row = [
            entry.findtext("literal"),
            texts(entry, ".//reading[@r_type='ja_on']"),
            texts(entry, ".//reading[@r_type='ja_kun']"),
            texts(entry, ".//nanori"),
            int(entry.findtext("misc/stroke_count")),
            ", ".join(gloss[:3]),
        ]
        rows.append((int(entry.findtext("misc/freq", "9999")), row))
    # 反查同音字时，先呈现报刊使用频度高的字；无频度资料者排在后面。
    return [row for _, row in sorted(rows)]


def word_forms(entry):
    """列举合法的「写法、读法、简义」，绝不能将全词的汉字和读音随意交叉组合。"""
    forms = {}
    for element in entry.findall("k_ele"):
        if "search-only kanji form" in texts(element, "ke_inf"):
            continue
        forms[element.findtext("keb")] = texts(element, "ke_pri")
    if not forms:
        return
    for element in entry.findall("r_ele"):
        if element.find("re_nokanji") is not None or "search-only kana form" in texts(
            element, "re_inf"
        ):
            continue
        reading = element.findtext("reb")
        if not re.fullmatch(r"[ぁ-ゖァ-ヶー]+", reading):
            continue
        restricted = texts(element, "re_restr")
        for written, priorities in forms.items():
            if restricted and written not in restricted:
                continue
            for sense in entry.findall("sense"):
                spellings, readings = texts(sense, "stagk"), texts(sense, "stagr")
                if (spellings and written not in spellings) or (
                    readings and reading not in readings
                ):
                    continue
                # JMdict_e 只用第一条适用的英文简义，便于区分同形异读，并非完整释义。
                yield written, priorities, hira(reading), sense.findtext("gloss", "")
                break


def words(path):
    """[写法, [[平假名, 英文简义], …]]；收录有优先级的词及多读词，控制加载开销。"""
    readings, order = {}, {}
    for entry in records(path, "entry"):
        for surface, priorities, kana, gloss in word_forms(entry):
            readings.setdefault(surface, {}).setdefault(kana, gloss)
            if priorities:
                # nf01 至 nf48 是上游频度分组。无组号的常用词仍排在无优先级的词前。
                frequency = [int(p[2:]) for p in priorities if p.startswith("nf")]
                order[surface] = min(order.get(surface, 49), min(frequency, default=49))
    selected = [
        key for key, values in readings.items() if key in order or len(values) > 1
    ]
    selected.sort(key=lambda key: (order.get(key, 50), len(key), key))
    return [[key, list(readings[key].items())] for key in selected]


def documentation(path):
    """随包提供上游的自说明 DTD 文档，以及数据生成日期。"""
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        header = stream.read(128 * 1024)
    dtd = header[: header.index("]>") + 2]
    date = re.search(
        r"(?:JMdict created: |<date_of_creation>)(\d{4}-\d{2}-\d{2})", header
    )
    return dtd, date.group(1)


def generate(refresh):
    paths = [CACHE / name for name in ("kanjidic2.xml.gz", "JMdict_e.gz")]
    if refresh:
        CACHE.mkdir(parents=True, exist_ok=True)
        for path in paths:
            with urlopen(SOURCE + path.name, timeout=90) as response:
                path.write_bytes(response.read())
    rows, terms = characters(paths[0]), words(paths[1])
    if len(rows) < 13000 or len(terms) < 30000:
        raise ValueError("词库条目数量异常，请检查上游格式或下载文件。")
    docs = [documentation(path) for path in paths]
    NOTICES.mkdir(parents=True, exist_ok=True)
    for path, (dtd, _) in zip(paths, docs):
        (NOTICES / f"{path.stem}.txt").write_text(
            "\n".join(line.rstrip() for line in dtd.splitlines()) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    # 页面 CSP 禁止 fetch。仅将固定 JSON 赋值给本地数据对象，不拼接脚本表达式；
    # 每个字词单独一行，便于审核更新差异。罗马音输入表复用歌词对齐模块。
    def encode(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    with DATA.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(
            "// KANJIDIC2 + JMdict © James William Breen & EDRDG · CC BY-SA 4.0\n"
            "// Generated by scripts/build_kanji.py · https://www.edrdg.org/edrdg/licence.html\n"
        )
        stream.write(
            'window.kanjiData = {"dates":' + encode([date for _, date in docs])
        )
        stream.write(',"romaji":' + encode(ROMAJI))
        for name, values in (("characters", rows), ("words", terms)):
            stream.write(
                ',"' + name + '":[\n' + ",\n".join(map(encode, values)) + "\n]"
            )
        stream.write("};\n")
    print(
        f"{len(rows)} 个汉字，{len(terms)} 个词条，{DATA.stat().st_size / 1024**2:.1f} MiB"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--refresh", action="store_true", help="从 EDRDG 更新本地 XML 缓存后重新生成"
    )
    generate(parser.parse_args().refresh)
