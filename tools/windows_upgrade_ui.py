"""Windows UI Automation driver for the unmodified release clients in a disposable runner."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys
import time

# The caller must supply a handle on its own desktop. Registry, installation
# and startup tests are gated separately in review_upgrade.py.
sys.coinit_flags = 0
import comtypes.client
import win32api
import win32con as con
import win32gui as gui
import win32process
import win32service
from PIL import ImageGrab

if os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted' or os.environ.get('GITHUB_ACTIONS') != 'true':
    desk = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    name = win32service.GetUserObjectInformation(desk, con.UOI_NAME)
    if not (name.startswith('WanxiangPortableProbe-') and Path(os.environ['APPDATA']).resolve().is_relative_to(
            Path(__file__).resolve().parents[1] / 'build' / 'only')):
        raise RuntimeError('仅允许 GitHub 托管虚拟机或隔离的本地测试桌面')

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
uia = comtypes.client.GetModule('UIAutomationCore.dll')
client = comtypes.client.CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
OUT = Path('build/upgrade-evidence')


def find_window(pid, title):
    windows = []

    def add(hwnd, unused):
        if (gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                and gui.GetWindowText(hwnd) == title):
            windows.append(hwnd)
    gui.EnumWindows(add, None)
    return windows[0] if windows else None


def element(hwnd, name, *, kind=None, seconds=25):
    """Filter by exact Qt-accessible name, restricting every action to this one HWND."""
    end = time.monotonic() + seconds
    cond = client.CreatePropertyCondition(uia.UIA_NamePropertyId, name)
    while True:
        parent = client.ElementFromHandle(hwnd)
        items = parent.FindAll(uia.TreeScope_Descendants, cond)
        for i in range(items.Length):
            item = items.GetElement(i)
            if not item.CurrentIsEnabled:
                continue
            if kind == 'switch' and item.CurrentControlType == uia.UIA_TextControlTypeId:
                continue
            return item
        if time.monotonic() >= end:
            break
        time.sleep(.3)
    items = parent.FindAll(uia.TreeScope_Descendants, client.CreateTrueCondition())
    print('UI Automation:', parent.CurrentClassName, items.Length, flush=True)
    for i in range(min(120, items.Length)):
        item = items.GetElement(i)
        if item.CurrentName:
            print('control', item.CurrentClassName, item.CurrentControlType, item.CurrentName[:44], flush=True)
    shot(hwnd, 'missing-control')
    raise TimeoutError(f'未找到控件 {name}')


def shot(hwnd, label):
    image = ImageGrab.grab(window=hwnd)
    assert image.width > 250 and max(channel[1] - channel[0] for channel in image.getextrema()) > 60, label
    image.save(OUT / f'{label}.png')


def post_click(hwnd, point):
    x, y = point
    _, _, w, h = gui.GetClientRect(hwnd)
    assert 0 < x < w and 0 < y < h, (point, w, h)
    pos = (y << 16) | x
    gui.PostMessage(hwnd, con.WM_MOUSEMOVE, 0, pos)
    gui.PostMessage(hwnd, con.WM_LBUTTONDOWN, con.MK_LBUTTON, pos)
    gui.PostMessage(hwnd, con.WM_LBUTTONUP, 0, pos)


def click(hwnd, item):
    box = item.CurrentBoundingRectangle
    xy = (box.left + box.right) // 2, (box.top + box.bottom) // 2
    post_click(hwnd, gui.ScreenToClient(hwnd, xy))


def settings(hwnd):
    # Use the actual account menu. Ctrl+, needs foreground keyboard focus, which
    # a headless Windows runner cannot reliably grant to another process.
    _, _, _, height = gui.GetClientRect(hwnd)
    scale = ctypes.windll.user32.GetDpiForWindow(hwnd) / 96
    post_click(hwnd, (round(95 * scale), height - round(36 * scale)))
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        menus = []

        def add(h, unused):
            if h != hwnd and gui.IsWindowVisible(h) and win32process.GetWindowThreadProcessId(h)[1] == pid:
                if 'Popup' in gui.GetClassName(h) or 'Menu' in gui.GetClassName(h):
                    menus.append(h)
        gui.EnumWindows(add, None)
        if menus:
            menu = menus[0]
            # With no Bilibili login, the first two enabled entries are Avatar
            # and Settings. The account status above them is disabled.
            cond = client.CreatePropertyCondition(uia.UIA_NamePropertyId, '设置')
            action = client.ElementFromHandle(menu).FindFirst(uia.TreeScope_Descendants, cond)
            if action:
                click(menu, action)
            else:
                for key in (con.VK_DOWN, con.VK_DOWN, con.VK_RETURN):
                    gui.PostMessage(menu, con.WM_KEYDOWN, key, 1)
                    gui.PostMessage(menu, con.WM_KEYUP, key, 0xC0000001)
            break
        time.sleep(.15)
    else:
        shot(hwnd, 'menu-failed')
        raise RuntimeError('未找到 Qt 账号菜单')
    element(hwnd, '常规')


def preflight(hwnd, baseline, kind):
    settings(hwnd)
    shot(hwnd, kind + '-settings')
    click(hwnd, element(hwnd, '关于'))
    element(hwnd, '当前版本 ' + baseline)
    # The check button can lie below the scroll viewport.
    checker = element(hwnd, '检查更新')
    checker.GetCurrentPattern(uia.UIA_InvokePatternId).QueryInterface(uia.IUIAutomationInvokePattern).Invoke()
    element(hwnd, f'当前版本 {baseline} · 已经是最新版')
    shot(hwnd, kind + '-current')


def close(hwnd):
    gui.PostMessage(hwnd, con.WM_CLOSE, 0, 0)
