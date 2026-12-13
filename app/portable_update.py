"""便携版更新。只有外部助手确认能等待本进程后才允许主窗口退出。"""
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

from . import APP_VERSION, PRODUCT, proc_job


def _check_target(archive: Path, root: Path, digest: str, version: str) -> None:
    if (not getattr(sys, 'frozen', False) or root == root.parent
            or root / (PRODUCT + '.exe') != Path(sys.executable)
            or any(root.glob('unins*.exe'))):
        raise RuntimeError('只能更新当前运行的便携版')
    if (not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version)
            or tuple(map(int, version.split('.'))) <= tuple(map(int, APP_VERSION.split('.')))
            or not re.fullmatch('[0-9a-fA-F]{64}', digest)
            or archive.name != f'{PRODUCT}-{version}-windows.zip' or not archive.is_file()):
        raise RuntimeError('便携版更新文件、版本或校验值无效')
    marker = root / '_internal' / 'product-version.txt'
    if (root.resolve(strict=True) != root or marker.resolve(strict=True) != marker
            or marker.read_text(encoding='utf-8').strip() != APP_VERSION):
        raise RuntimeError('便携版程序目录或当前版本异常，请手动更新')


def launch(archive: str, install_dir: str, digest: str, version: str) -> None:
    """调用方已校验下载包。正常返回后请立即退出，助手等待退出后会重新校验并启动新版。"""
    if sys.platform != 'win32':
        raise RuntimeError('便携版更新仅支持 Windows')
    import _winapi

    package, root = Path(archive).absolute(), Path(install_dir).absolute()
    _check_target(package, root, digest, version)
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    event_name = 'Local\\WanxiangUpdate-' + uuid.uuid4().hex
    ready = _winapi.CreateEventW(0, True, False, event_name)
    try:
        args = [powershell, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'RemoteSigned',
                '-File', Path(__file__).with_suffix('.ps1'), '-ParentId', str(os.getpid()),
                '-Root', root, '-Archive', package, '-Digest', digest, '-Version', version,
                '-CurrentVersion', APP_VERSION, '-Ready', event_name]
        with proc_job.detached():
            helper = subprocess.Popen(args, cwd=root, close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      env={**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'})
        # 脚本被系统策略阻止、缺少组件或无法读取程序目录时，继续使用当前版本。
        for _ in range(200):
            if _winapi.WaitForSingleObject(ready, 50) == _winapi.WAIT_OBJECT_0:
                return
            if helper.poll() is not None:
                break
        else:
            helper.terminate()
            helper.wait()
        raise RuntimeError('便携版更新助手启动失败，请检查目录写入权限和 Windows PowerShell，或手动更新')
    finally:
        _winapi.CloseHandle(ready)
