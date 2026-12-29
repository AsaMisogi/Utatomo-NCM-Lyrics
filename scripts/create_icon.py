"""同步设计目录中的原版图标，不重新渲染或覆盖手工优化的小尺寸图层。"""

import shutil
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "design/utatomo-icon"


def create_icon():
    for name in ("icon.svg", "icon-16.svg", "icon.ico"):
        shutil.copyfile(SOURCE / name, ROOT / "assets" / name)

    # README 在 GitHub 和解压后的便携包中都能直接使用 ICO 里的 128px PNG。
    ico = (SOURCE / "icon.ico").read_bytes()
    count, = struct.unpack_from("<H", ico, 4)
    for i in range(count):
        width, height, size, offset = struct.unpack_from("<BB6xII", ico, 6 + i * 16)
        if width == height == 128 and ico[offset:offset + 8] == b"\x89PNG\r\n\x1a\n":
            (ROOT / "docs/images/icon.png").write_bytes(ico[offset:offset + size])
            return
    raise ValueError("icon.ico 缺少 128px PNG 图层。")


if __name__ == "__main__":
    create_icon()
