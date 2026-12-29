# Windows x64 portable distribution. Runtime DLLs remain separate and replaceable.
from pathlib import Path
import ast
import PySide6
import sys
from PyInstaller.utils.hooks import collect_all, collect_submodules
from PyInstaller.utils.win32 import versioninfo as vi

root = Path(SPECPATH)
# 版本唯一来源是包入口；只读字面量，不执行应用代码或导入 WebEngine。
package = ast.parse((root / "utatomo/__init__.py").read_text(encoding="utf-8"))
version = next(ast.literal_eval(node.value) for node in package.body if isinstance(node, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets))
numbers = (*map(int, version.split(".")), 0)
if len(numbers) != 4 or not all(0 <= n <= 65535 for n in numbers):
    raise ValueError("Windows 版本资源需要三段有效版本号")
version_text = ".".join(map(str, numbers))
fields = dict(FileVersion=version_text, ProductVersion=version_text, ProductName="Utatomo",
              FileDescription="咏伴 · 歌词练唱助手", CompanyName="ASOGI",
              InternalName="Utatomo", OriginalFilename="Utatomo.exe")
version_resource = vi.VSVersionInfo(
    ffi=vi.FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[vi.StringFileInfo([vi.StringTable("080404B0", [vi.StringStruct(k, v) for k, v in fields.items()])]),
          vi.VarFileInfo([vi.VarStruct("Translation", [0x0804, 1200])])])
datas = [(str(root / name), name) for name in ("web", "samples")]
datas += [(str(root / "assets" / name), "assets") for name in
          ("icon.svg", "icon-16.svg", "icon.ico", "landscape.svg", "sleeve.svg", "wechat-appreciation.png",
           "reading-corrections.json", "chime.wav")]
datas += [(str(root / "utatomo/client_bridge.js"), "utatomo")]
binaries = []
hiddenimports = []
for package in ("unidic_lite", "cmudict", "pykakasi", "fugashi", "ToJyutping"):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_imports
hiddenimports += collect_submodules("winrt")

a = Analysis([str(root / "main.py")], pathex=[str(root)], binaries=binaries,
             datas=datas, hiddenimports=hiddenimports, hookspath=[],
             hooksconfig={}, runtime_hooks=[], excludes=[], noarchive=False)
# WinRT ships an older MSVC runtime. Use the Qt wheel's runtime consistently.
qt_dir = Path(PySide6.__file__).parent
# The host injects native tools into DLL lookup. Qt uses Windows' system ICU,
# not Poppler's incompatible ICU; Python's OpenSSL must come from Python itself.
runtime_dlls = Path(sys.base_prefix) / "DLLs"
filtered = []
for dest, source, kind in a.binaries:
    if "codex-runtimes" in source.lower():
        replacement = runtime_dlls / Path(dest).name
        if replacement.exists():
            source = str(replacement)
        else:
            continue
    filtered.append((dest, source, kind))
a.binaries = filtered
a.binaries = [(dest, str(qt_dir / Path(dest).name.lower())
               if Path(dest).name.lower().startswith(("msvcp140", "vcruntime140"))
               and (qt_dir / Path(dest).name.lower()).exists() else source, kind)
              for dest, source, kind in a.binaries]
for dll in qt_dir.glob("*140*.dll"):
    a.binaries.append((dll.name, str(dll), "BINARY"))
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Utatomo",
          version=version_resource,
          icon=str(root / "assets/icon.ico"),
          debug=False, bootloader_ignore_signals=False, strip=False,
          upx=False, console=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Utatomo")
