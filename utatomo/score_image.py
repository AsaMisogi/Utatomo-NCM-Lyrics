"""离线生成可分享的练唱谱图片。先排版再分配位图，超长谱逐页绘制、装入同一个 ZIP。"""

import html
import io
import math
import zipfile

from PySide6.QtCore import QBuffer, QIODevice, QRectF, QSizeF
from PySide6.QtGui import QImage, QPainter, QTextDocument, QTextOption


def render_images(title, artist, rows, layers):
    # 固定浅色纸面，图片不依赖接收者的深浅主题。外部歌词全部转义后才进入富文本。
    esc = html.escape
    fragments = [f"<h1>{esc(title)}</h1>", f'<p class="by">{esc(artist)}</p>' if artist else ""]
    for row in rows:
        values = layers(row)
        notes = list(dict.fromkeys(row.get("readings", {}).values()))
        fragments.append('<p class="lyric">' + esc(values[0] or "· · ·")
                         + "".join('<br/><span class="note">' + esc(v) + "</span>" for v in notes)
                         + ('<br/><span class="trans">' + esc(row["translation"]) + "</span>"
                            if row.get("translation") else "")
                         + ('<br/><span class="trans">' + esc(values[-1]) + "</span>"
                            if row.get("notes") else "") + "</p>")
    doc = QTextDocument()
    doc.setDocumentMargin(54)
    wrap = doc.defaultTextOption()
    wrap.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    doc.setDefaultTextOption(wrap)
    doc.setDefaultStyleSheet("""
        body {font-family:'Microsoft YaHei UI';color:#282634}
        h1 {font-size:40px;font-weight:600;margin:0 0 9px}
        .by {font-size:21px;color:#625c6d;margin:0 0 28px}
        .lyric {font-size:30px;margin:16px 0 12px}
        .note {font-size:21px;color:#605080} .trans {font-size:21px;color:#575360}
    """)
    doc.setHtml("<body>" + "".join(fragments) + "</body>")
    width = 960
    doc.setTextWidth(width)
    height = math.ceil(doc.size().height())
    pages = 1
    if height > 8192:
        # 让 Qt 在文本行之间分页；不按像素硬切，避免上下两张各剩半个字。
        height = 2048
        doc.setPageSize(QSizeF(width, height))
        pages = doc.pageCount()

    def page(index):
        image = QImage(width, height, QImage.Format.Format_RGB32)
        if image.isNull():
            raise ValueError("图片所需内存不足，请缩短节选范围后重试。")
        image.fill("#faf8f4")
        painter = QPainter(image)
        try:
            painter.translate(0, -index*height)
            doc.drawContents(painter, QRectF(0, index*height, width, height))
        finally:
            painter.end()
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, "PNG"):
            raise OSError("无法生成 PNG 图片。")
        return bytes(buffer.data())

    if pages == 1:
        return "png", page(0)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as output:
        for index in range(pages):
            output.writestr(f"练唱谱-{index+1:04}.png", page(index))
    return "zip", archive.getvalue()
