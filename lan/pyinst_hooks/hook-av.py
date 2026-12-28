# -*- coding: utf-8 -*-
"""PyInstaller hook for PyAV (`av`)。

PyAV 在 Windows 上由 delvewheel 把 FFmpeg 的 DLL（avcodec/avformat/x264 等）放在
site-packages/av.libs 目录中。本 hook 显式收集：
1) av 的全部子模块（.pyd 扩展）；
2) av 包自身及 av.libs 目录中的所有二进制 DLL，并放入 onefile 解压后的 av.libs/ 子目录，
   与 PyAV __init__.py 中的相对路径查找（../av.libs）及 h264_stream 的兜底完全对齐。
"""
import glob
import os
import site

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

hiddenimports = collect_submodules("av")
binaries = list(collect_dynamic_libs("av"))
datas = []

_search_roots = []
try:
    _search_roots.extend(site.getsitepackages())
except Exception:
    pass
try:
    _user_sp = site.getusersitepackages()
    if _user_sp:
        _search_roots.append(_user_sp)
except Exception:
    pass

try:
    import av  # noqa: WPS433
    _pkg_dir = os.path.dirname(os.path.abspath(av.__file__))
    _sp_root = os.path.dirname(_pkg_dir)
    _search_roots.insert(0, _sp_root)
except Exception:
    pass

_seen = set()
for sp in _search_roots:
    libs_dir = os.path.join(sp, "av.libs")
    if os.path.isdir(libs_dir):
        for f in sorted(glob.glob(os.path.join(libs_dir, "*"))):
            if os.path.isfile(f) and f not in _seen:
                _seen.add(f)
                binaries.append((f, "av.libs"))
