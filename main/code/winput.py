# -*- coding: utf-8 -*-
"""Windows 输入模拟层：键盘/鼠标（SendInput），零第三方依赖。

定位：只通过系统 API 发送与真人操作等价的键盘鼠标事件（输入层模拟），
不读取、不修改游戏进程内存，不注入任何代码。所有发送均为线程安全。
"""
import ctypes
import random
import threading
import time
from ctypes import wintypes

user32 = ctypes.windll.user32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010

VK_NAMES = {
    'E': 0x45, 'W': 0x57, 'A': 0x41, 'S': 0x53, 'D': 0x44, 'Q': 0x51,
    'R': 0x52, 'F': 0x46, 'ESC': 0x1B, 'SPACE': 0x20, 'ENTER': 0x0D,
    'SHIFT': 0x10, 'CTRL': 0x11, 'ALT': 0x12, 'TAB': 0x09,
    'F1': 0x70, 'F2': 0x71, 'F3': 0x72, 'F4': 0x73, 'F5': 0x74, 'F6': 0x75,
    'F7': 0x76, 'F8': 0x77, 'F9': 0x78, 'F10': 0x79, 'F11': 0x7A, 'F12': 0x7B,
    '0': 0x30, '1': 0x31, '2': 0x32, '3': 0x33, '4': 0x34, '5': 0x35,
    '6': 0x36, '7': 0x37, '8': 0x38, '9': 0x39,
}


def vk_from_name(name):
    """按键名 -> 虚拟键码。"""
    key = str(name).strip().upper()
    if key in VK_NAMES:
        return VK_NAMES[key]
    raise ValueError('未知按键: %r（可用: %s）' % (name, ', '.join(sorted(VK_NAMES))))


def key_name(vk):
    """虚拟键码 -> 按键名（用于日志与界面提示，未知键码返回数字）。"""
    try:
        value = int(vk)
    except (TypeError, ValueError):
        return str(vk)
    for name, code in VK_NAMES.items():
        if code == value:
            return name
    return str(value)


ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', wintypes.WORD),
        ('wScan', wintypes.WORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', wintypes.LONG),
        ('dy', wintypes.LONG),
        ('mouseData', wintypes.DWORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [('ki', KEYBDINPUT), ('mi', MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ('u',)
    _fields_ = [('type', wintypes.DWORD), ('u', _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.SetCursorPos.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.GetCursorPos.restype = wintypes.BOOL

_held_lock = threading.RLock()
_held = set()
_key_owners = {}
_mouse_held = set()  # 由本模块按下、尚未释放的鼠标键（急停时一并释放）
_mouse_owners = {}
_thread_context = threading.local()
_input_guard = None


class InputCancelled(Exception):
    """本轮已停止或游戏失焦，取消新的输入。"""


def set_thread_guard(callback, owner=None):
    """给工作线程绑定本次激活的检查函数与所有者标识。"""
    _thread_context.guard = callback
    _thread_context.owner = owner


def set_input_guard(callback):
    """设置全局前台窗口检查；释放事件不受限制。"""
    global _input_guard
    _input_guard = callback


def _owner():
    return getattr(_thread_context, 'owner', None) or threading.get_ident()


def _ensure_allowed():
    guard = getattr(_thread_context, 'guard', None)
    if guard is not None and not guard():
        raise InputCancelled('本轮操作已停止')
    if _input_guard is not None and not _input_guard():
        raise InputCancelled('游戏不在前台')


def _send(inputs):
    n = len(inputs)
    if n == 0:
        return
    arr = (INPUT * n)()
    for i, inp in enumerate(inputs):
        arr[i] = inp
    sent = user32.SendInput(n, arr, ctypes.sizeof(INPUT))
    if sent != n:
        raise OSError('SendInput 发送失败（期望 %d 实际 %d）' % (n, sent))


def _key_input(vk, down):
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    scan = user32.MapVirtualKeyW(int(vk), 0)
    flags = KEYEVENTF_SCANCODE
    if not down:
        flags |= KEYEVENTF_KEYUP
    inp.u.ki = KEYBDINPUT(int(vk), scan, flags, 0, 0)
    return inp


def _mouse_input(flags, dx=0, dy=0):
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.u.mi = MOUSEINPUT(int(dx), int(dy), 0, flags, 0, 0)
    return inp


def key_down(vk):
    with _held_lock:
        _ensure_allowed()
        _send([_key_input(vk, True)])
        _held.add(int(vk))
        _key_owners[int(vk)] = _owner()


def key_up(vk, force=False):
    with _held_lock:
        if int(vk) not in _held:
            return
        if not force and _key_owners.get(int(vk)) != _owner():
            return
        _send([_key_input(vk, False)])
        _held.discard(int(vk))
        _key_owners.pop(int(vk), None)


def tap(vk, down_secs=None):
    """点按一个键。down_secs: 按下持续时间（秒），None 时取 40~90ms 随机值。"""
    vk = int(vk)
    if down_secs is None:
        down_secs = random.uniform(0.04, 0.09)
    key_down(vk)
    try:
        time.sleep(down_secs)
    finally:
        key_up(vk)


def hold(vk):
    """按住一个键（需调用 release 松开）。"""
    key_down(vk)


def release(vk):
    """松开由本模块按住的键。"""
    key_up(vk, force=True)


def release_all():
    """松开所有被本模块按住的键与鼠标键（紧急停止用）。"""
    with _held_lock:
        for vk in list(_held):
            try:
                _send([_key_input(vk, False)])
                _held.discard(vk)
                _key_owners.pop(vk, None)
            except OSError:
                pass
        for btn in list(_mouse_held):
            try:
                _send([_mouse_input({'left': MOUSEEVENTF_LEFTUP,
                                     'right': MOUSEEVENTF_RIGHTUP}[btn])])
                _mouse_held.discard(btn)
                _mouse_owners.pop(btn, None)
            except OSError:
                pass


def release_owned(owner=None):
    """停止一轮流程时，仅释放该轮尚未松开的输入。"""
    owner = _owner() if owner is None else owner
    with _held_lock:
        for vk in list(_held):
            if _key_owners.get(vk) == owner:
                try:
                    key_up(vk, force=True)
                except OSError:
                    pass
        for button in list(_mouse_held):
            if _mouse_owners.get(button) == owner:
                try:
                    _send([_mouse_input({'left': MOUSEEVENTF_LEFTUP,
                                         'right': MOUSEEVENTF_RIGHTUP}[button])])
                    _mouse_held.discard(button)
                    _mouse_owners.pop(button, None)
                except OSError:
                    pass


def is_down(vk):
    """查询某键当前是否处于按下状态（全局热键轮询，无需窗口焦点）。"""
    return bool(user32.GetAsyncKeyState(int(vk)) & 0x8000)


def mouse_down(button='left'):
    flag = {'left': MOUSEEVENTF_LEFTDOWN, 'right': MOUSEEVENTF_RIGHTDOWN}.get(button)
    if flag is None:
        raise ValueError('不支持的鼠标键: %r' % button)
    with _held_lock:
        _ensure_allowed()
        _send([_mouse_input(flag)])
        _mouse_held.add(button)
        _mouse_owners[button] = _owner()


def mouse_up(button='left'):
    flag = {'left': MOUSEEVENTF_LEFTUP, 'right': MOUSEEVENTF_RIGHTUP}.get(button)
    if flag is None:
        raise ValueError('不支持的鼠标键: %r' % button)
    with _held_lock:
        if button not in _mouse_held:
            # 不是本模块按下的（真人正按着），不越权释放
            return
        if _mouse_owners.get(button) != _owner():
            return  # 旧流程的 finally 不能松开新一轮或其他线程刚按下的键
        _send([_mouse_input(flag)])
        _mouse_held.discard(button)
        _mouse_owners.pop(button, None)


def click(button='left', down_secs=None):
    """在当前位置点击鼠标。"""
    if down_secs is None:
        down_secs = random.uniform(0.04, 0.11)
    mouse_down(button)
    try:
        time.sleep(down_secs)
    finally:
        mouse_up(button)


def move_to(x, y, steps=1, step_delay_secs=0.02, jitter=0):
    """把鼠标移到 (x, y)。steps: 分几步移动（更自然）；jitter: 终点随机偏移像素。

    坐标按虚拟屏幕（多显示器整体）钳制，与 screen.grab 的坐标体系一致。
    """
    ox = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
    oy = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
    sw = int(user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
    sh = int(user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
    if jitter > 0:
        x = int(x) + random.randint(-int(jitter), int(jitter))
        y = int(y) + random.randint(-int(jitter), int(jitter))
    x = max(ox, min(int(x), ox + sw - 1))
    y = max(oy, min(int(y), oy + sh - 1))
    if steps <= 1:
        with _held_lock:
            _ensure_allowed()
            if not user32.SetCursorPos(x, y):
                raise OSError('SetCursorPos 失败')
        return
    cx, cy = get_cursor()
    for i in range(1, steps + 1):
        t = float(i) / steps
        nx = int(round(cx + (x - cx) * t))
        ny = int(round(cy + (y - cy) * t))
        with _held_lock:
            _ensure_allowed()
            if not user32.SetCursorPos(nx, ny):
                raise OSError('SetCursorPos 失败')
        time.sleep(step_delay_secs)


def click_at(x, y, button='left', steps=1, jitter=0):
    """移动鼠标到 (x, y) 并点击。"""
    move_to(x, y, steps=steps, jitter=jitter)
    time.sleep(random.uniform(0.02, 0.07))
    click(button)


def get_cursor():
    pt = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        raise OSError('GetCursorPos 失败')
    return int(pt.x), int(pt.y)
