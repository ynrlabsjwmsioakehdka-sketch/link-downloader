"""Current-user Windows sign-in registration. The Run entry is the source of truth."""
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from . import PRODUCT

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
FLAG = '--autostart'


@dataclass(frozen=True)
class State:
    enabled: bool
    message: str = ''
    error: bool = False
    available: bool = True


def command():
    exe = Path(sys.executable).absolute()
    if getattr(sys, 'frozen', False):
        return f'"{exe}" {FLAG}'
    pythonw = exe.with_name('pythonw.exe')
    main = Path(__file__).resolve().parents[1] / 'main.py'
    if not pythonw.is_file() or not main.is_file():
        raise FileNotFoundError('pythonw or main.py missing')
    return f'"{pythonw}" "{main}" {FLAG}'


def _read(reg):
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return reg.QueryValueEx(key, PRODUCT)
    except FileNotFoundError:
        return None


def _current(reg, entry, cmd):
    if entry is None:
        return State(False)
    value, kind = entry
    if kind == reg.REG_SZ and os.path.normcase(value) == os.path.normcase(cmd):
        return State(True)
    return State(False, '其他副本占用了自启动项。开启后将改用当前程序。')


def configure(enabled=None):
    """Read, or explicitly change and re-read the registration. No background repair."""
    if sys.platform != 'win32':
        return State(False, '仅支持 Windows。', available=False)
    import winreg
    try:
        cmd = command()
        before = _current(winreg, _read(winreg), cmd)
    except OSError:
        return State(False, '无法读取启动配置，请检查系统权限和程序路径。', True, False)
    if enabled is None or before.enabled == enabled:
        return before
    if enabled and len(cmd.encode('utf-16-le')) > 520:
        return State(False, '程序路径过长，请移至较短的路径后重试。', True)
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, PRODUCT, 0, winreg.REG_SZ, cmd)
            else:
                # A different copy may have been selected since the panel was opened.
                if _current(winreg, winreg.QueryValueEx(key, PRODUCT), cmd).enabled:
                    winreg.DeleteValue(key, PRODUCT)
        after = _current(winreg, _read(winreg), cmd)
        if after.enabled == enabled:
            return after
        return State(after.enabled, '启动项未生效，请检查 Windows 启动应用设置。', True)
    except OSError:
        try:
            actual = _current(winreg, _read(winreg), cmd)
        except OSError:
            actual = before
        return State(actual.enabled, '无法更改启动项，请检查 Windows 权限后重试。', True)
