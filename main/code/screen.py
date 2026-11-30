# -*- coding: utf-8 -*-
"""屏幕区域抓取与像素分析（GDI BitBlt / GetDIBits，零第三方依赖）。

用途：
- 钓鱼：监控浮标区域的两帧差异/颜色变化，检测咬钩水花；
- 物品栏：检测槽位是否为空（接近纯色）；
- 校准：把抓取区域存成 BMP 供人工核对。
"""
import ctypes
import math
import os
import struct
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

# ctypes 默认按 32 位 int 处理返回值；HDC/HBITMAP/HANDLE 在 64 位进程中
# 必须保留完整指针宽度，否则抓屏和窗口定位会随机失败。
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetClientRect.restype = wintypes.BOOL
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.ClientToScreen.restype = wintypes.BOOL
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
gdi32.SelectObject.restype = wintypes.HANDLE
gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                       ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int,
                       wintypes.DWORD]
gdi32.BitBlt.restype = wintypes.BOOL
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT,
                          wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p,
                          wintypes.UINT]
gdi32.GetDIBits.restype = ctypes.c_int
gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL

SRCCOPY = 0x00CC0020
BI_RGB = 0
DIB_RGB_COLORS = 0

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77


def set_dpi_aware():
    """进程级 DPI 感知：保证抓取/点击坐标为物理像素，与游戏显示一致。"""
    try:
        # Win10 1703+：按显示器 DPI 感知（多屏不同缩放时更准）
        DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ok = ctypes.windll.user32.SetProcessDpiAwarenessContext(
            ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
        if ok:
            return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def virtual_origin():
    """虚拟屏幕原点（多显示器时主屏左上角可能不是 0,0）。"""
    return int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN)), \
        int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))


def screen_size():
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


# ---------------- 游戏窗口适配 ----------------

_WIN_CACHE = {'t': 0.0, 'rect': None, 'warned_at': 0.0, 'key': None}


def virtual_full():
    """整个虚拟屏幕矩形（多显示器整体）。"""
    ox, oy = virtual_origin()
    return (ox, oy, int(user32.GetSystemMetrics(78)), int(user32.GetSystemMetrics(79)))


def find_game_window(process_names):
    """按进程名枚举可见顶层窗口，返回最大客户区屏幕矩形 (x,y,w,h) 或 None。

    配置进程名可带或不带 .exe 后缀（Windows 返回的镜像名含 .exe，如 Raft.exe）。
    """
    names = set(str(n).lower().replace('.exe', '') for n in process_names)
    if not names:
        return None
    found = []

    def _cb(hwnd, lparam):
        try:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                return True
            handle = kernel32.OpenProcess(0x1000, False, pid.value)
            if not handle:
                return True
            try:
                buf = ctypes.create_unicode_buffer(512)
                size = wintypes.DWORD(512)
                ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
                exe = os.path.basename(buf.value).lower()
                if ok and (exe in names or exe.replace('.exe', '') in names):
                    rect = wintypes.RECT()
                    if user32.GetClientRect(hwnd, ctypes.byref(rect)):
                        pt = wintypes.POINT(0, 0)
                        if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
                            return True
                        w = rect.right - rect.left
                        h = rect.bottom - rect.top
                        if w > 200 and h > 200:
                            found.append((pt.x, pt.y, w, h))
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    if found:
        return max(found, key=lambda r: r[2] * r[3])
    return None


def game_rect(cfg=None):
    """游戏窗口客户区矩形（屏幕坐标，约 0.25 秒缓存）。

    找不到游戏窗口（游戏未启动/进程名不对）时回退整个虚拟屏幕（按全屏处理）。
    """
    gw = (cfg or {}).get('game_window', {}) if cfg else {}
    if not gw.get('enabled', True):
        return virtual_full()
    key = tuple(str(n).lower() for n in gw.get('process_names', ['Raft']))
    now = time.monotonic()
    if _WIN_CACHE.get('key') == key and now - _WIN_CACHE['t'] < 0.25:
        r = _WIN_CACHE['rect']
    else:
        _WIN_CACHE['t'] = now
        _WIN_CACHE['key'] = key
        try:
            r = find_game_window(gw.get('process_names', ['Raft']))
        except Exception:
            r = None
        _WIN_CACHE['rect'] = r
    if r is None:
        if not gw.get('fallback_fullscreen', True):
            raise OSError('未找到游戏窗口（进程名 %s），且已关闭全屏回退'
                          % (gw.get('process_names', ['Raft']),))
        if now - _WIN_CACHE.get('warned_at', 0.0) > 30.0:
            _WIN_CACHE['warned_at'] = now
            print('[窗口] 未找到游戏窗口（进程名 %s），按全屏处理；窗口模式请在 '
                  'config.json 的 game_window.process_names 核对进程名'
                  % (gw.get('process_names', ['Raft']),))
        return virtual_full()
    if not _WIN_CACHE.get('found_at'):
        _WIN_CACHE['found_at'] = now
        print('[窗口] 已找到游戏窗口: (%d,%d %dx%d)，坐标按窗口自适应' % r)
    return r


def resolve_coord(value, total):
    """比例（绝对值小于 1 的小数）或像素值 → 窗口内物理像素。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value):
        raise ValueError('坐标必须为有限数字: %r' % (value,))
    if isinstance(value, float) and 0 < abs(value) < 1:
        return int(round(total * value))
    return int(value)


def resolve_region(region, cfg=None, rect=None):
    """区域配置 → (x,y,w,h) 窗口内像素；源配置始终保留比例值。

    rect 可传已取得的游戏窗口矩形，保证同一轮的区域与截图共用尺寸。
    """
    _, _, ww, wh = rect if rect is not None else game_rect(cfg)
    vals = tuple(resolve_coord(region[k], ww if k in ('x', 'w') else wh)
                 for k in ('x', 'y', 'w', 'h'))
    if vals[2] <= 0 or vals[3] <= 0:
        raise ValueError('抓取区域宽高必须为正: %r' % (vals,))
    return vals


def grab_game_rel(x, y, w, h, cfg=None, rect=None):
    """抓取游戏窗口内的相对区域（自动加窗口偏移；未启用适配时按屏幕坐标）。"""
    r = rect if rect is not None else game_rect(cfg)
    return grab(r[0] + int(x), r[1] + int(y), int(w), int(h))


def to_game_screen(x, y, cfg=None):
    """游戏窗口相对坐标 → 屏幕坐标（鼠标点击用）。"""
    r = game_rect(cfg)
    return r[0] + int(x), r[1] + int(y)


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', wintypes.DWORD),
        ('biWidth', ctypes.c_long),
        ('biHeight', ctypes.c_long),
        ('biPlanes', wintypes.WORD),
        ('biBitCount', wintypes.WORD),
        ('biCompression', wintypes.DWORD),
        ('biSizeImage', wintypes.DWORD),
        ('biXPelsPerMeter', ctypes.c_long),
        ('biYPelsPerMeter', ctypes.c_long),
        ('biClrUsed', wintypes.DWORD),
        ('biClrImportant', wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', wintypes.DWORD * 3)]


def grab(x, y, w, h):
    """抓取屏幕区域，返回 (bytes BGRA 自顶向下, w, h)。失败抛 OSError。"""
    x, y, w, h = int(x), int(y), int(w), int(h)
    if w <= 0 or h <= 0:
        raise ValueError('抓取区域宽高必须为正: %dx%d' % (w, h))
    # 桌面 DC 使用屏幕坐标；副屏位于主屏左/上方时必须保留负坐标。
    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        raise OSError('GetDC 失败')
    hdc_mem = None
    hbmp = None
    old = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            raise OSError('CreateCompatibleDC 失败')
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        if not hbmp:
            raise OSError('CreateCompatibleBitmap 失败')
        old = gdi32.SelectObject(hdc_mem, hbmp)
        if not old or old == ctypes.c_void_p(-1).value:
            raise OSError('SelectObject 失败')
        ok = gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, x, y, SRCCOPY)
        if not ok:
            raise OSError('BitBlt 失败')
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h  # 负值 = 自顶向下
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = BI_RGB
        buf = ctypes.create_string_buffer(w * h * 4)
        # GetDIBits 要求目标位图不被选入 DC。
        gdi32.SelectObject(hdc_mem, old)
        old = None
        lines = gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bi), DIB_RGB_COLORS)
        if lines != h:
            raise OSError('GetDIBits 失败')
        return buf.raw, w, h
    finally:
        # 先把位图复位出 DC 再删除，异常路径也不泄漏
        if old and old != ctypes.c_void_p(-1).value:
            gdi32.SelectObject(hdc_mem, old)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


def region_stats(buf, w, h, step=2):
    """采样网格统计，返回 (mean_r, mean_g, mean_b, mean_brightness, brightness_variance, n)。

    brightness_variance 可用于判断区域是否接近纯色（空物品槽）。
    """
    tot_r = tot_g = tot_b = 0
    bright_sum = 0
    sq_sum = 0
    n = 0
    for py in range(0, h, step):
        row = py * w * 4
        for px in range(0, w, step):
            off = row + px * 4
            b = buf[off]
            g = buf[off + 1]
            r = buf[off + 2]
            tot_r += r
            tot_g += g
            tot_b += b
            br = (r * 299 + g * 587 + b * 114) // 1000
            bright_sum += br
            sq_sum += br * br
            n += 1
    if n == 0:
        return 0, 0, 0, 0, 0, 0
    mr = tot_r // n
    mg = tot_g // n
    mb = tot_b // n
    mbr = bright_sum // n
    var = max(0, sq_sum // n - mbr * mbr)
    return mr, mg, mb, mbr, var, n


def mean_abs_diff(buf_a, buf_b, w, h, step=2):
    """两帧之间采样点的平均绝对 RGB 差异（0~255）。

    用于检测瞬态变化（鱼咬钩的水花 / 浮标下沉）。波浪晃动会造成小幅度
    持续差异，阈值需高于该噪声（可用 debug_coords.py 观察实时数值）。
    """
    if len(buf_a) != len(buf_b):
        raise ValueError('两帧尺寸不一致')
    tot = 0
    n = 0
    for py in range(0, h, step):
        row = py * w * 4
        for px in range(0, w, step):
            off = row + px * 4
            d = abs(buf_a[off + 2] - buf_b[off + 2]) \
                + abs(buf_a[off + 1] - buf_b[off + 1]) \
                + abs(buf_a[off] - buf_b[off])
            tot += d
            n += 1
    if n == 0:
        return 0.0
    return float(tot) / (n * 3)




def save_bmp(path, buf, w, h):
    """把 32 位 BGRA 缓冲保存为 BMP（校准截图，无需第三方库）。"""
    pixel_size = w * h * 4
    file_size = 54 + pixel_size
    header = struct.pack('<2sIHHI', b'BM', file_size, 0, 0, 54)
    bih = struct.pack('<IiiHHIIiiII', 40, w, -h, 1, 32, 0, pixel_size,
                      2835, 2835, 0, 0)
    with open(path, 'wb') as f:
        f.write(header)
        f.write(bih)
        f.write(buf)


def load_bmp(path):
    """读取本工具保存的 32 位 BMP（save_bmp 格式），返回 (bytes BGRA 自顶向下, w, h)。"""
    with open(path, 'rb') as f:
        data = f.read()
    if len(data) < 54 or data[:2] != b'BM':
        raise ValueError('不是有效的 BMP 文件: %s' % path)
    off = struct.unpack('<I', data[10:14])[0]
    bih = struct.unpack('<IiiHHIIiiII', data[14:54])
    w, h, planes, bpp = bih[1], bih[2], bih[3], bih[4]
    if bpp != 32 or planes != 1:
        raise ValueError('仅支持 32 位 BMP（请使用校准工具生成的截图）')
    topdown = h < 0
    h = abs(h)
    if w <= 0 or h <= 0:
        raise ValueError('BMP 尺寸无效')
    row_size = w * 4
    padded = ((w * 32 + 31) // 32) * 4
    buf = bytearray(w * h * 4)
    for y in range(h):
        src = off + y * padded
        dst = y * row_size if topdown else (h - 1 - y) * row_size
        buf[dst:dst + row_size] = data[src:src + row_size]
    return bytes(buf), w, h


def sample_pixel(buf, w, h, px, py):
    """取单个像素颜色，返回 (r, g, b)。"""
    off = (int(py) * w + int(px)) * 4
    return buf[off + 2], buf[off + 1], buf[off]




def sub_abs_diff(buf, w, h, px, py, tpl, tw, th, s=1):
    """大缓冲 (w,h) 中 (px,py) 处子区域与模板的平均绝对 RGB 差异（0~255）。

    用于面板区域内的滑窗搜索（如鱼饵图标），无需拷贝子区域。
    """
    if px < 0 or py < 0 or px + tw > w or py + th > h:
        return 255.0
    tot = 0
    n = 0
    for ty in range(0, th, s):
        row_a = (py + ty) * w
        row_b = ty * tw
        for tx in range(0, tw, s):
            ia = (row_a + px + tx) * 4
            ib = (row_b + tx) * 4
            tot += abs(buf[ia + 2] - tpl[ib + 2]) \
                + abs(buf[ia + 1] - tpl[ib + 1]) \
                + abs(buf[ia] - tpl[ib])
            n += 1
    if n == 0:
        return 255.0
    return float(tot) / (n * 3)


def resize_nn(buf, w, h, nw, nh):
    """最近邻缩放 BGRA 缓冲，返回 (新缓冲, nw, nh)。

    用于跨尺寸模板匹配：快捷栏槽位模板 → 背包格子尺寸（图标风格一致时有效）。
    """
    nw, nh = int(nw), int(nh)
    if nw <= 0 or nh <= 0:
        raise ValueError('缩放目标尺寸必须为正')
    if (nw, nh) == (w, h):
        return buf, nw, nh
    out = bytearray(nw * nh * 4)
    for ny in range(nh):
        sy = min(int(ny * h / nh), h - 1)
        src_row = sy * w * 4
        dst_row = ny * nw * 4
        for nx in range(nw):
            sx = min(int(nx * w / nw), w - 1)
            so = src_row + sx * 4
            do = dst_row + nx * 4
            out[do:do + 4] = buf[so:so + 4]
    return bytes(out), nw, nh
