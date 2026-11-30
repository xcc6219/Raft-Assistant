# -*- coding: utf-8 -*-
"""RAFT 助手：Raft 生存游戏的个人键鼠辅助工具（输入层模拟，零第三方依赖）。

功能：
- E 连点：种地与机器投料共用（手持物品、对准目标、连按 E）；
  可选自动识别物品、手持耗尽自动补给；
- 自动钓鱼：定位已校准内存特征 → 抛竿 → 读取咬钩状态 → 收竿 → 自动重抛；
  启动后后台预加载 Bobber 布局，按 F8 可立即抛竿；
- 左键连点；
- 人性化时序：随机间隔、微停顿、偶发双击、周期性长休息。

边界：Windows SendInput 模拟键鼠；钓鱼默认只读内存特征，不做像素兜底。
物品识别与诊断可用屏幕像素。仅读取，不写游戏内存、不注入、不修改游戏文件。

用法：python main.py [--selftest] [--config PATH] [--no-hud]
"""
import argparse
import builtins
import ctypes
import io
import os
import sys
import tempfile
import time
from ctypes import wintypes

import bobber_preloader
import config
import hud
import memory
import rhythm
import screen
import winput
from calibration_controller import CalibrationController

VERSION = '1.10'
_real_print = builtins.print

_kernel32 = ctypes.windll.kernel32
_user32 = ctypes.windll.user32
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.GetLastError.restype = wintypes.DWORD
_user32.GetForegroundWindow.argtypes = ()
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD

# 介入监测：模块运行中，用户手动按下的键会被记录（排除各模块自己发送的键）
INTERVENTION_WATCH = [
    ('W', 'W'), ('A', 'A'), ('S', 'S'), ('D', 'D'), ('E', 'E'), ('Q', 'Q'),
    ('R', 'R'), ('F', 'F'), ('SPACE', '空格'), ('SHIFT', '疾跑'), ('CTRL', '蹲'),
    ('TAB', '背包'), ('ESC', '菜单'), ('1', '1'), ('2', '2'), ('3', '3'),
    ('4', '4'), ('5', '5'), ('6', '6'), ('7', '7'), ('8', '8'),
    ('LMB', '左键'), ('RMB', '右键'),
]
# 各模块自己会发送的键（不算介入）
MODULE_OWNED_KEYS = {
    'e_tap': {'E', '1', '2', '3', '4', '5', '6', '7', '8', 'TAB', 'ESC'},
    'fishing': {'LMB', 'RMB', '1', '2', '3', '4', '5', '6', '7', '8', 'TAB', 'ESC'},
    'clicker': {'LMB'},
}


def _intervention_vk(key):
    if key == 'LMB':
        return 0x01
    if key == 'RMB':
        return 0x02
    return winput.vk_from_name(key)
from modules.etap import ETapModule
from modules.fishing import FishingModule
from modules.misc import ClickerModule

HOTKEY_NAMES = {
    'e_tap': 'E 连点',
    'fishing': '自动钓鱼',
    'clicker': '左键连点',
    'calm': '平静标记',
    'bite': '标记并收竿',
    'calibration': '钓鱼校准',
    'hud': '悬浮窗',
    'speed_up': '加速',
    'speed_down': '减速',
    'stop': '紧急停止',
}


class _Tee(object):
    """同时写入多个流（原控制台 + 日志文件）；原流为 None（无控制台）时只写文件。"""

    def __init__(self, *streams):
        self.streams = [s for s in streams if s is not None]

    def write(self, data):
        for s in self.streams:
            try:
                s.write(data)
            except Exception:
                pass

    def flush(self):
        for s in self.streams:
            try:
                s.flush()
            except Exception:
                pass

    @property
    def encoding(self):
        return 'utf-8'

    def isatty(self):
        return False


def _ts_print(*args, **kwargs):
    """带时间戳的 print（替换内置 print，所有模块的日志都会带时间）。"""
    try:
        _real_print('[%s]' % time.strftime('%H:%M:%S'), *args, **kwargs)
    except Exception:
        pass


def _setup_logging():
    """无论有无控制台，都把输出同步写入 <根目录>/运行日志.log（便于回传诊断）。

    文件超过 2MB 自动截断重开，避免无限增长。
    """
    try:
        logpath = os.path.join(config.project_root(), '运行日志.log')
        if os.path.isfile(logpath) and os.path.getsize(logpath) > 2 * 1024 * 1024:
            f = open(logpath, 'w', encoding='utf-8', buffering=1)
        else:
            f = open(logpath, 'a', encoding='utf-8', buffering=1)
        f.write('\n========== 会话开始 %s ==========\n'
                % time.strftime('%Y-%m-%d %H:%M:%S'))
        f.flush()
        sys.stdout = _Tee(sys.stdout, f)
        sys.stderr = _Tee(sys.stderr, f)
    except Exception:
        pass


def _setup_console():
    enc = (getattr(sys.stdout, 'encoding', '') or '').lower().replace('-', '')
    if enc not in ('utf8', 'utf_8'):
        try:
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        except AttributeError:  # Python 3.6
            try:
                sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8',
                                              errors='replace', line_buffering=True)
            except Exception:
                pass


def _single_instance():
    """单实例锁：防止重复启动导致多份工具互相打架（状态错乱/误触发）。"""
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, 'Global\\RAFTAssistant_SingleInstance')
        if not handle:
            return True  # 创建失败就不拦，别因此启动不了
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        return True
    except Exception:
        return True


def _foreground_process():
    """当前前台窗口的进程名（小写），取不到返回 None。"""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None
        handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)
            ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
            if not ok:
                return None
            return os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _hk(cfg, name):
    """配置热键的显示名（日志/提示用；未配置时返回名称本身）。"""
    vk = cfg.get('hotkeys', {}).get(name)
    return winput.key_name(vk) if vk is not None else str(name)


def _hotkey_allowed(cfg, cache):
    """前台窗口守卫（可选）：仅当前台窗口是指定进程时响应热键。"""
    g = cfg.get('hotkey_guard', {})
    if not g.get('enabled'):
        return True
    names = [str(n).lower().replace('.exe', '') for n in g.get('process_names', [])]
    if not names:
        return True
    now = time.time()
    if now - cache.get('ts', 0) > 0.5:
        cache['proc'] = _foreground_process()
        cache['ts'] = now
    proc = cache.get('proc') or ''
    return proc in names or proc.replace('.exe', '') in names


def _game_in_foreground(cfg):
    names = cfg.get('game_window', {}).get('process_names', ['Raft'])
    names = {str(name).lower().replace('.exe', '') for name in names}
    proc = _foreground_process()
    return bool(proc and proc.lower().replace('.exe', '') in names)


def _stop_modules(modules):
    for module in modules.values():
        module.deactivate()
    winput.release_all()


def _toggle_module(modules, name, cfg):
    module = modules[name]
    if module.active.is_set():
        module.deactivate()
        return True
    if not _game_in_foreground(cfg):
        print('[输入] 游戏不在前台，未开启%s' % HOTKEY_NAMES.get(name, name))
        return False
    # 钓鱼需要独占操作，避免额外的左键/E 破坏抛收竿状态。
    incompatible = ('e_tap', 'clicker') if name == 'fishing' else ('fishing',)
    for other in incompatible:
        if modules[other].active.is_set():
            modules[other].deactivate()
            print('[输入] 已停止%s，切换到%s'
                  % (HOTKEY_NAMES[other], HOTKEY_NAMES[name]))
    module.activate()
    return True




def run_selftest(args):
    print('=== RAFT 助手 自检 ===')
    ok = True
    try:
        cfg = config.load_config(args.config)
        print('[OK] 配置加载：%s' % (args.config or config.default_config_path()))
    except Exception as e:
        print('[FAIL] 配置加载失败: %s' % e)
        return 1
    try:
        hum = rhythm.Humanizer(cfg)
        samples = [round(hum.ms('tap_interval'), 1) for _ in range(5)]
        print('[OK] 人性化时序样例(毫秒): %s' % samples)
    except Exception as e:
        print('[FAIL] 人性化模块: %s' % e)
        ok = False
    reader = None
    try:
        probe = ctypes.c_int32(739271)
        reader = memory.MemReader(os.getpid())
        if not reader.open():
            raise OSError('无法打开当前工具进程')
        address = ctypes.addressof(probe)
        if reader.read_value(address, 'int32') != probe.value:
            raise OSError('当前进程受控缓冲读取值不一致')
        probe.value = 739272
        if reader.read_value(address, 'int32') != probe.value:
            raise OSError('当前进程受控缓冲变化未被读取')
        print('[OK] 只读内存 API：当前工具进程受控缓冲读取与变化检查通过')
    except Exception as e:
        print('[FAIL] 只读内存 API: %s' % e)
        ok = False
    finally:
        if reader is not None:
            reader.close()
    try:
        sw, sh = screen.screen_size()
        w, h = 80, 60
        buf, ww, hh = screen.grab(sw // 2 - w // 2, sh // 2 - h // 2, w, h)
        mr, mg, mb, mbr, var, n = screen.region_stats(buf, ww, hh, step=2)
        with tempfile.TemporaryDirectory(prefix='raft-selftest-') as temp:
            out = os.path.join(temp, 'screen.bmp')
            screen.save_bmp(out, buf, ww, hh)
            print('[OK] 屏幕抓取：%dx%d 采样点%d 亮度%d 方差%d（临时图已自动清理）'
                  % (ww, hh, n, mbr, var))
    except Exception as e:
        print('[WARN] 可选物品模板截图检查不可用: %s（不影响内存钓鱼核心自检）' % e)
    try:
        import memory_calibration
        if not memory_calibration.selftest_calibration():
            ok = False
    except Exception as e:
        print('[FAIL] 内存候选标注: %s' % e)
        ok = False
    for name, vk in cfg['hotkeys'].items():
        key_disp = next((k for k, v in winput.VK_NAMES.items() if v == int(vk)), str(vk))
        print('[OK] 热键 %-10s -> %s' % (HOTKEY_NAMES.get(name, name), key_disp))
    print('=== 自检完成：%s ===（自检不发送任何按键/鼠标事件）' % ('PASS' if ok else 'FAIL'))
    print('自检通过仅表示工具基础能力可用；游戏内存特征仍需单独校准与验证。')
    return 0 if ok else 1


def run_startup_check(args):
    """真实创建线程与 Tk 窗口的独立测试模式，不开启任何自动输入。"""
    print('=== 启动检查：测试模式，不发送键盘鼠标输入 ===')
    modules = []
    hudwin = None
    attempted = []
    previous_guard = winput._input_guard
    previous_send = winput._send
    ok = False

    def forbid_send(inputs):
        attempted.extend(inputs)
        raise winput.InputCancelled('启动检查禁止发送输入')

    winput.set_input_guard(lambda: False)
    winput._send = forbid_send
    try:
        cfg = config.load_config(args.config)
        human = rhythm.Humanizer(cfg)
        state = {'speed': {'active': False, 'detail': '1.0倍'},
                 'calibration': {'active': False, 'detail': '未开启'}}
        for cls in (ETapModule, FishingModule, ClickerModule):
            module = cls(cfg, human, state)
            modules.append(module)
            module.start()
        if not all(module.is_alive() and not module.active.is_set() for module in modules):
            raise RuntimeError('功能线程未启动或被意外激活')
        print('[OK] 三个功能线程真实启动，均未激活')
        hudwin = hud.Hud(cfg, state)
        if not hudwin.available or hudwin.root is None:
            raise RuntimeError('悬浮窗创建失败: %s' % (hudwin.error or '未知原因'))
        for _ in range(4):
            hudwin.update(state)
            if not hudwin.pump():
                raise RuntimeError('Tk 事件刷新失败: %s' % hudwin.error)
            time.sleep(0.02)
        exists = bool(hudwin.root.winfo_exists())
        mapped = bool(hudwin.root.winfo_ismapped())
        print('[检查] Tk 窗口 exists=%s mapped=%s' % (exists, mapped))
        if not exists or not mapped:
            raise RuntimeError('Tk 窗口未实际创建并显示')
        for vk in cfg['hotkeys'].values():
            winput.is_down(int(vk))  # 只读取状态，不分发功能热键。
        print('[OK] %d 个热键状态查询完成，未分发功能' % len(cfg['hotkeys']))
        if attempted:
            raise RuntimeError('检查期间出现意外输入请求，已全部拦截')
        ok = True
    except Exception as exc:
        print('[启动检查失败] %s' % exc)
    finally:
        for module in modules:
            try:
                module.shutdown()
                if module.is_alive():
                    ok = False
                    print('[FAIL] 功能线程未能停止: %s' % module.name_key)
            except Exception as exc:
                ok = False
                print('[FAIL] 线程清理异常: %s' % exc)
        if hudwin is not None:
            try:
                root = hudwin.root
                hudwin.destroy()
                if root is not None:
                    try:
                        if root.winfo_exists():
                            ok = False
                            print('[FAIL] Tk 窗口销毁后仍存在')
                    except hud.tk.TclError:
                        pass  # 已销毁 Tcl 根解释器。
            except Exception as exc:
                ok = False
                print('[FAIL] 窗口清理异常: %s' % exc)
        winput._send = previous_send
        winput.set_input_guard(previous_guard)
    if attempted:
        ok = False
    if ok:
        print('[OK] 所有功能线程已停止，Tk 窗口已销毁')
    print('=== 启动检查%s：输入发送次数 0 ===' % ('通过' if ok else '失败'))
    return 0 if ok else 1


def _log_state(cfg, state, name):
    if cfg.get('debug', {}).get('log_state_changes', True):
        st = state.get(name, {})
        print('[%s] %s' % (HOTKEY_NAMES.get(name, name), st.get('detail', '?')))


def dispatch_tool(name, rest):
    """内置校准工具分发（打包进 exe，游戏电脑无需 Python；输出写运行日志.log）。"""
    import tools
    if name == 'coords':
        tools.tool_coords()
        return 0
    if name == 'slot' and len(rest) >= 2:
        tools.tool_capture_slot(rest[0], rest[1])
        return 0
    if name == 'grid-cell' and len(rest) >= 3:
        tools.tool_capture_cell(int(rest[0]), int(rest[1]), rest[2])
        return 0
    if name == 'memscan':
        tools.tool_memscan(rest)
        return 0
    if name == 'memread':
        tools.tool_memread(rest)
        return 0
    print('[工具] 用法: RAFT助手.exe --tool coords')
    print('[工具]       RAFT助手.exe --tool slot 槽位号 输出路径.bmp')
    print('[工具]       RAFT助手.exe --tool grid-cell 列 行 输出路径.bmp')
    print('[工具]       RAFT助手.exe --tool memscan int32 0 | changed | unchanged | list | clear')
    print('[工具]       RAFT助手.exe --tool memread 地址 类型')
    return 1


def main(argv=None):
    _setup_console()
    _setup_logging()
    builtins.print = _ts_print  # 之后所有模块的日志都带时间戳
    screen.set_dpi_aware()
    raw = list(sys.argv[1:] if argv is None else argv)
    tool_mode = '--tool' in raw
    if tool_mode:
        i = raw.index('--tool')
        tool_name = raw[i + 1] if i + 1 < len(raw) else ''
        tool_rest = raw[i + 2:]
    else:
        tool_name = ''
        tool_rest = []
    if not _single_instance():
        if tool_mode:
            print('主程序正在运行。请先点悬浮窗「退 出」关闭主程序，再运行校准工具。')
            return 1
        elif '--check-startup' in raw or '--selftest' in raw:
            print('启动检查/自检未执行：已有实例运行，请先关闭主助手后重试。')
            return 1
        else:
            print('已有实例在运行（本工具只允许开一个），本次启动退出。')
        return 0
    if tool_mode:
        return dispatch_tool(tool_name, tool_rest)
    ap = argparse.ArgumentParser(description='RAFT 助手')
    ap.add_argument('--selftest', action='store_true',
                    help='自检：配置/抓屏/模块导入，不发送任何输入')
    ap.add_argument('--check-startup', action='store_true',
                    help='启动检查：真实创建功能线程与悬浮窗，检查后退出，不发送输入')
    ap.add_argument('--config', help='配置文件路径（默认项目根目录 config.json）')
    ap.add_argument('--no-hud', action='store_true', help='禁用悬浮窗')
    args = ap.parse_args(argv)
    if args.check_startup:
        if args.no_hud or args.selftest:
            print('[启动检查失败] --check-startup 不能与 --no-hud 或 --selftest 同时使用')
            return 1
        return run_startup_check(args)
    if args.selftest:
        return run_selftest(args)
    try:
        cfg = config.load_config(args.config)
    except ValueError as e:
        print(str(e))
        print('配置错误，程序退出（可用 scripts/启动_带窗口.bat 查看完整输出）。')
        return 1
    cfg_path = args.config or config.default_config_path()
    print('[校准] %s 开启钓鱼校准，%s 试钓，%s 平静标记，%s 标记咬钩并收竿，%s 停止'
          % (_hk(cfg, 'calibration'), _hk(cfg, 'fishing'), _hk(cfg, 'calm'),
             _hk(cfg, 'bite'), _hk(cfg, 'stop')))
    modules = {}
    hudwin = None
    calibration = None
    calibration_exit_requested = False
    preloader = None
    try:
        hum = rhythm.Humanizer(cfg)
        state = {'speed': {'active': False, 'detail': '1.0倍'},
                 'calibration': {'active': False, 'detail': '未开启'},
                 'preload': {'active': False, 'detail': '等待 Raft 进程'}}
        modules = {}
        bobber_cache = {'pid': None, 'state': 'idle', 'profile': None, 'known': [],
                        'detail': '等待 Raft 进程'}
        fishing_module = FishingModule(cfg, hum, state, bobber_cache)
        for m in (ETapModule(cfg, hum, state), fishing_module, ClickerModule(cfg, hum, state)):
            modules[m.name_key] = m
            m.start()
        preloader = bobber_preloader.BobberPreloader(cfg, bobber_cache, state)
        preloader.start()
        winput.set_input_guard(lambda: _game_in_foreground(cfg))
        calibration = None
        use_hud = cfg.get('hud', {}).get('enabled', True) and not args.no_hud
        hudwin = hud.Hud(cfg, state) if use_hud else None
        if hudwin is not None:
            if hudwin.available:
                hudwin.update(state)
                hudwin.pump()
                exists, mapped = hudwin.window_status()
                if exists and mapped:
                    print('[启动成功] RAFT助手 v%s：三个功能线程已启动，Tk 窗口 exists=1 mapped=1' % VERSION)
                else:
                    hudwin.error = hudwin.error or 'Tk 窗口未实际显示'
                    hudwin.destroy()
            if not hudwin.available:
                print('[启动降级] 悬浮窗不可用: %s；控制台继续运行，连按两次 %s 退出。'
                      % (hudwin.error or '未知原因', _hk(cfg, 'stop')))
        else:
            print('[控制台启动] 悬浮窗已禁用，连按两次 %s 退出。' % _hk(cfg, 'stop'))
        sw, sh = screen.screen_size()
        print('[诊断] 版本 %s | 屏幕 %dx%d | 配置 %s | %s'
              % (VERSION, sw, sh, args.config or config.default_config_path(),
                 '打包版' if getattr(sys, 'frozen', False) else '脚本版'))
        try:
            wx, wy, ww, wh = screen.game_rect(cfg)
            vx, vy, vw, vh = screen.virtual_full()
            is_full = (wx, wy, ww, wh) == (vx, vy, vw, vh)
            print('[诊断] 游戏窗口: (%d,%d %dx%d) %s'
                  % (wx, wy, ww, wh, '（游戏窗口即整个屏幕）' if is_full else '（窗口模式，坐标已按窗口自适应）'))
        except OSError as e:
            print('[诊断] 游戏窗口尚未就绪，等待游戏启动: %s' % e)
        print('[诊断] 钓鱼读取内存特征 | 鱼饵物品模板数: %d'
              % len(cfg.get('fishing', {}).get('bait_select', {}).get('templates', [])))
        hm = cfg.get('hotbar_memory', {})
        hm_sig = (hm.get('signature') or {}).get('hex')
        hm_on = hm.get('enabled') and (hm.get('address') or hm_sig)
        if hm_on:
            loc = str(hm['address']) if hm.get('address') else '（签名自动定位）'
            print('[诊断] 快捷栏数量内存: 已启用 地址%s 类型%s%s'
                  % (loc, hm.get('type', 'int32'), ' 签名有' if hm_sig else ''))
        else:
            print('[诊断] 快捷栏数量内存: 未启用')
        fmc = cfg.get('fishing', {}).get('memory', {})
        validation = fmc.get('validation') or {}
        rounds = validation.get('validated_rounds', 0)
        approved = validation.get('approved') is True and isinstance(rounds, int) \
            and not isinstance(rounds, bool) and rounds >= 6
        if fmc.get('enabled') and approved:
            print('[诊断] 钓鱼内存: 已核验 Bobber 布局（%d 轮），运行时每竿动态定位对象' % rounds)
        else:
            print('[诊断] 钓鱼内存: 布局尚未核验，请按 %s 采集定向校准证据'
                  % _hk(cfg, 'calibration')
                  if fmc.get('enabled') else '[诊断] 钓鱼咬钩内存: 未启用，自动钓鱼不可用')
        print('[诊断] 内存预加载: 已开启，Raft 启动后自动后台定位 Bobber（%s 可立即抛竿）'
              % _hk(cfg, 'fishing'))
        hk = cfg['hotkeys']
        print('=' * 48)
        print('RAFT 助手已就绪（输入层模拟 + 可选只读内存检测；不写入、不注入、不改游戏文件）')
        for name, vk in hk.items():
            key_disp = next((k for k, v in winput.VK_NAMES.items() if v == int(vk)), str(vk))
            print('  %-10s -> %s' % (HOTKEY_NAMES.get(name, name), key_disp))
        print('  退出：点悬浮窗「退 出」按钮')
        print('=' * 48)
        # 记录启动时的按键状态：只在"真正新按下"时触发（启动瞬间按住的键不算）
        prev = {}
        for name, vk in hk.items():
            prev[name] = winput.is_down(int(vk))
        guard_cache = {}
        last_stop = 0.0
        last_hud_update = 0.0
        last_intervention = 0.0
        last_focus_check = 0.0
        prev_intervention = {}
        running = True
        while running:
            now = time.time()
            if now - last_focus_check >= 0.05:
                last_focus_check = now
                if any(m.active.is_set() for m in modules.values()) and not _game_in_foreground(cfg):
                    _stop_modules(modules)
                    print('[输入] 游戏已失去焦点，全部功能已停止；回到游戏后按热键重新开启')
            if calibration is not None and calibration.closed and calibration_exit_requested:
                calibration = None  # 控制器保留真实完成/失败原因，不能覆盖为“成功”。
                calibration_exit_requested = False
                print('[校准] 已按要求退出校准模式，%s/%s 恢复普通功能（%s/%s 仅校准内使用）'
                      % (_hk(cfg, 'fishing'), _hk(cfg, 'clicker'),
                         _hk(cfg, 'calm'), _hk(cfg, 'bite')))
            # 介入监测：模块运行中记录用户手动按键（排除各模块自己发送的键）
            if cfg.get('debug', {}).get('log_intervention', True) \
                    and now - last_intervention > 0.05:
                last_intervention = now
                active = [n for n, m in modules.items() if m.active.is_set()]
                if active:
                    owned = set()
                    for n in active:
                        owned |= MODULE_OWNED_KEYS.get(n, set())
                    for key, disp in INTERVENTION_WATCH:
                        if key in owned:
                            prev_intervention[key] = winput.is_down(_intervention_vk(key))
                            continue
                        down = winput.is_down(_intervention_vk(key))
                        if down and not prev_intervention.get(key, False):
                            print('[介入] 用户按下 %s（运行中: %s）'
                                  % (disp, ','.join(HOTKEY_NAMES.get(n, n) for n in active)))
                        prev_intervention[key] = down
            for name, vk in hk.items():
                down = winput.is_down(int(vk))
                if down and not prev.get(name, False) \
                        and (name == 'stop' or _hotkey_allowed(cfg, guard_cache)):
                    if name == 'stop':
                        # F5 只做急停；退出统一走悬浮窗「退 出」按钮。
                        # 仅在无悬浮窗环境（无 tkinter）时保留连按两次 F5 的备用退出。
                        if (hudwin is None or not hudwin.available) and now - last_stop < 1.0:
                            print('再次按下停止键，退出程序（无悬浮窗环境下的备用退出）。')
                            running = False
                            break
                        last_stop = now
                        if calibration is not None:
                            calibration.close()
                        _stop_modules(modules)
                        print('[急停] 已停止全部功能及校准，并松开所有按键')
                    elif name == 'hud':
                        if hudwin is not None:
                            hudwin.toggle_visible()
                    elif name == 'speed_up' or name == 'speed_down':
                        spd = hum.cycle_speed(1 if name == 'speed_up' else -1)
                        state['speed'] = {'active': False, 'detail': '%.1f倍' % spd}
                        print('[连点速度] %.1f 倍（作用于 E 连点/左键连点节奏）' % spd)
                    elif name == 'calibration':
                        if calibration is None:
                            _stop_modules(modules)
                            calibration_exit_requested = False
                            calibration = CalibrationController(
                                cfg, hum, state, lambda: _game_in_foreground(cfg),
                                config_path=cfg_path)
                        elif calibration.closed:
                            calibration = None
                            calibration_exit_requested = False
                            print('[校准] 已确认退出校准模式，%s/%s 恢复普通功能；%s 可重新校准'
                                  % (_hk(cfg, 'fishing'), _hk(cfg, 'clicker'),
                                     _hk(cfg, 'calibration')))
                        else:
                            calibration_exit_requested = True
                            calibration.close()
                    elif calibration is not None and name in ('fishing', 'calm', 'bite'):
                        if calibration.closed:
                            print('[校准] 本轮已停止，按 %s 确认退出校准模式；当前不会开启连点或自动钓鱼'
                                  % _hk(cfg, 'calibration'))
                        elif name == 'fishing':
                            calibration.trial()
                        else:
                            calibration.capture(name)
                    else:
                        if calibration is not None:
                            print('[校准] 当前仅允许 %s 试钓、%s 平静、%s 标记并收竿；%s/%s 停止校准后可开启其他功能'
                                  % (_hk(cfg, 'fishing'), _hk(cfg, 'calm'), _hk(cfg, 'bite'),
                                     _hk(cfg, 'calibration'), _hk(cfg, 'stop')))
                            prev[name] = down
                            continue
                        if name in ('calm', 'bite'):
                            print('[校准键] %s 仅在钓鱼校准内使用' % HOTKEY_NAMES.get(name, name))
                            prev[name] = down
                            continue
                        _toggle_module(modules, name, cfg)
                        _log_state(cfg, state, name)
                prev[name] = down
            if running and hudwin is not None and hudwin.available and now - last_hud_update > 0.25:
                hudwin.update(state)
                if not hudwin.pump():
                    print('[悬浮窗] 刷新失败: %s；已转为控制台运行。' % hudwin.error)
                    hudwin.destroy()
                last_hud_update = now
                if hudwin.exit_requested:
                    print('已在悬浮窗点击「退出」。')
                    running = False
            # 5ms 轮询：极快的点按（<20ms）也不会被漏掉
            time.sleep(0.005)
    except KeyboardInterrupt:
        print('收到 Ctrl+C，退出。')
    except Exception as exc:
        print('[运行失败] 主程序已停止: %s' % exc)
        return 1
    finally:
        _stop_modules(modules)
        if calibration is not None:
            try:
                calibration.close(wait=True)
            except Exception:
                pass
        if preloader is not None:
            try:
                preloader.cancel_and_join()
            except Exception:
                pass
        for m in modules.values():
            try:
                m.shutdown()
            except Exception as exc:
                print('[清理] 功能线程停止异常: %s' % exc)
        winput.release_all()
        winput.set_input_guard(None)
        if hudwin is not None:
            hudwin.destroy()
    return 0


if __name__ == '__main__':
    sys.exit(main())
