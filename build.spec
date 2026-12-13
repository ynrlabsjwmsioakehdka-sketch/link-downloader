# PyInstaller 打包配置：  .venv\Scripts\python.exe -m PyInstaller build.spec --noconfirm
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hiddenimports = collect_submodules('yt_dlp_ejs') + ['curl_cffi']
# 万象素材台：ms_vendor 里的六大平台适配器是按需 import 的，PyInstaller 静态分析看不到，必须显式收集；
# app/material_studio 的部分功能同样按需导入。
hiddenimports += collect_submodules('ms_vendor') + collect_submodules('app.material_studio')
# app/fonts：界面英文字体 VDSans / VDSerif（Hanken Grotesk、Source Serif 4 子集，OFL 授权）；界面图标用 QtSvg 渲染
datas = [('LICENSE', '.'), ('THIRD_PARTY_NOTICES.md', '.'), ('app/icon.ico', 'app'), ('app/fonts', 'app/fonts')] + collect_data_files('yt_dlp_ejs')
# 记下自带的 yt-dlp 版本：在线更新过的内核只有比它新时才用（app/core_update.py）
import os  # noqa: E402
import yt_dlp.version as _ytv  # noqa: E402
os.makedirs('build', exist_ok=True)
from app import APP_VERSION
with open('build/product-version.txt', 'w', encoding='utf-8') as _f:
    _f.write(APP_VERSION)
datas.append(('build/product-version.txt', '.'))
datas.append(('app/portable_update.ps1', 'app'))
with open('build/ytdlp_version.txt', 'w', encoding='utf-8') as _f:
    _f.write(_ytv.__version__)
datas.append(('build/ytdlp_version.txt', '.'))
# 记下自带的依赖库版本：在线更新内核前核对新内核的要求，对不上就不装（app/core_update.py 的 dep_conflicts）
import json  # noqa: E402
from importlib import metadata as _md  # noqa: E402
_deps = {}
for _name in ('curl-cffi', 'websockets', 'requests', 'urllib3', 'certifi', 'brotli', 'mutagen', 'pycryptodomex'):
    try:
        _deps[_name] = _md.version(_name)
    except _md.PackageNotFoundError:
        pass
with open('build/bundled_deps.json', 'w', encoding='utf-8') as _f:
    json.dump(_deps, _f)
datas.append(('build/bundled_deps.json', '.'))

excludes = ['tkinter', 'unittest', 'pydoc', 'PySide6.QtQml', 'PySide6.QtQuick',
            'PySide6.QtSql', 'PySide6.QtTest', 'PySide6.QtXml', 'PySide6.QtOpenGL', 'PySide6.QtPdf',
            'PySide6.QtDBus', 'PySide6.QtConcurrent', 'PySide6.QtPrintSupport']

# 网盘解析下载引擎（Go 编写，源码在 pan/；打包.bat 会先编译它）放进 _internal，由 app/pan.py 启动
binaries = [('pan/bin/pan-engine.exe', '.')] if os.path.isfile('pan/bin/pan-engine.exe') else []
# 与源码启动共用同一个二进制。只打包工具文件，排除工具目录里的其它个人文件。
import runpy
runpy.run_path('tools/prepare_ffmpeg.py')['prepare']('.')
for name in ('ffmpeg.exe', 'ffprobe.exe'):
    path = os.path.join('ffmpeg', name)
    if os.path.isfile(path):
        datas.append((path, 'ffmpeg'))

# Qt Multimedia 的 FFmpeg 后端与命令行 FFmpeg 独立，两者均随包离线使用。
from PyInstaller.utils.hooks import get_package_paths
from pathlib import Path
from tools.check_release import extension_files
# The settings page opens this directory directly for "Load unpacked".
for _rel, _src in extension_files(Path('extension')).items():
    datas.append((str(_src), str(Path('extension') / Path(_rel).parent)))
_qt = Path(get_package_paths('PySide6')[1])
for pat in ('avcodec-*', 'avformat-*', 'avutil-*', 'swresample-*', 'swscale-*'):
    binaries.extend((str(dll), 'PySide6') for dll in _qt.glob(pat + '.dll'))
binaries.append((str(_qt / 'plugins/multimedia/ffmpegmediaplugin.dll'), 'PySide6/plugins/multimedia'))

a = Analysis(['main.py'], pathex=['.'], hiddenimports=hiddenimports, datas=datas, binaries=binaries, excludes=excludes)
pyz = PYZ(a.pure)
# exe 用英文名：exe 文件名是中文时，部分电脑一启动约 5 秒就闪退（DirectWrite 抛异常，见 GitHub #5、#21），
# 改成英文名就好；文件夹名是中文没关系，所以文件夹、快捷方式、窗口标题照旧叫「万象下载器」
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='WanxiangDownloader', icon='app/icon.ico',
          console=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name='万象下载器', upx=False)
