# -*- coding: utf-8 -*-
"""内置校准工具（打包进 exe，游戏电脑无需 Python）。

从 exe 启动（输出全部写入根目录 运行日志.log，按 F5 退出工具）：
    RAFT助手.exe --tool coords                              # 记录光标坐标
    RAFT助手.exe --tool slot N 输出路径.bmp                 # 抓快捷栏槽位模板
    RAFT助手.exe --tool grid-cell 列 行 输出路径.bmp        # 抓背包格子模板
"""
import json
import math
import os
import struct
import tempfile
import time

import config
import itemmatch
import memory
import screen
import winput

VK_F5 = winput.vk_from_name('F5')


# ---------------- 内存扫描（只读） ----------------

def _mem_state_path():
    return os.path.join(config.project_root(), '内存扫描.json')


def _load_mem_state():
    try:
        with open(_mem_state_path(), 'r', encoding='utf-8') as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError('扫描状态必须是对象')
        d['candidates'] = [int(a) for a in d.get('candidates', [])]
        d['last_values'] = dict((int(k), v) for k, v in d.get('last_values', {}).items())
        d.setdefault('type', 'int32')
        if d.get('pid') is not None:
            d['pid'] = int(d['pid'])
        return d
    except (IOError, ValueError, TypeError, AttributeError):
        return None


def _save_mem_state(d):
    path = _mem_state_path()
    payload = {'version': 2, 'pid': d.get('pid'),
               'initialized': d.get('initialized', True),
               'type': d.get('type', 'int32'),
               'candidates': d.get('candidates', []),
               'last_values': dict((str(k), v) for k, v in d.get('last_values', {}).items())}
    fd, tmp = tempfile.mkstemp(prefix='.raft_memscan_', suffix='.tmp',
                               dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def tool_memscan(args):
    """只读内存扫描器：找游戏状态值（如咬钩标志）的地址。

    用法（经典"改一次筛一次"流程，全程只读不写）：
      RAFT助手.exe --tool memscan int32 0      # 初始扫描：值为 0 的 4 字节整数
      RAFT助手.exe --tool memscan changed      # 游戏中触发状态变化后：保留"值变了的"
      RAFT助手.exe --tool memscan unchanged    # 保留"值没变的"
      RAFT助手.exe --tool memscan int32 1      # 保留当前值 == 1 的
      RAFT助手.exe --tool memscan list         # 查看候选数量与示例
      RAFT助手.exe --tool memscan clear        # 清空重新开始
    候选状态保存在根目录 内存扫描.json，跨次运行保留。
    """
    if not args:
        print('[内存] ' + tool_memscan.__doc__)
        return
    action = str(args[0]).lower()
    state = _load_mem_state()
    if action == 'clear':
        _save_mem_state({'type': 'int32', 'pid': None, 'initialized': False,
                         'candidates': [], 'last_values': {}})
        print('[内存] 已清空扫描状态。')
        return
    if action == 'list':
        state = state or {}
        cands = state.get('candidates', [])
        print('[内存] 当前候选 %d 个，类型 %s，绑定 PID %s。示例地址（十进制）: %s'
              % (len(cands), state.get('type', 'int32'), state.get('pid', '无'),
                 ', '.join(str(a) for a in cands[:10])))
        if state and state.get('initialized', True) and not state.get('pid'):
            print('[内存] 此为未绑定进程的旧扫描状态，请先 --tool memscan clear 再重新扫描。')
        return
    if action not in memory.TYPE_FMT and action not in ('changed', 'unchanged'):
        print('[内存] 未知动作: %s' % action)
        return
    active = state is not None and state.get('initialized', True)
    if active and not state.get('pid'):
        print('[内存] 旧扫描状态未绑定 PID，不能复用地址。请先 --tool memscan clear 再重新扫描。')
        return
    if action in memory.TYPE_FMT:
        if len(args) < 2:
            print('[内存] 需要数值参数，如: --tool memscan int32 0')
            return
        try:
            value = {'int32': int, 'int16': int, 'int8': int, 'float': float}[action](args[1])
            fmt = memory.TYPE_FMT[action][0]
            # 按实际内存类型归一化（尤其 float32），确保首轮基线可精确比对。
            value = struct.unpack(fmt, struct.pack(fmt, value))[0]
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError('不接受非有限数值')
        except (ValueError, OverflowError, struct.error):
            print('[内存] 数值无法解析或超出 %s 范围: %s' % (action, args[1]))
            return
        if active and action != state.get('type'):
            print('[内存] 当前扫描类型为 %s，不能直接改成 %s；请先 --tool memscan clear 再重新扫描。'
                  % (state.get('type'), action))
            return
        vtype = action
    else:
        if not active:
            print('[内存] 尚未做初始扫描，请先 --tool memscan int32 0。')
            return
        vtype = state.get('type')
    if active and not state.get('candidates'):
        print('[内存] 候选已清零，不会自动重新全量扫描。请先 --tool memscan clear 再重新扫描。')
        return
    if vtype not in memory.TYPE_FMT:
        print('[内存] 扫描状态中的类型无效，请先 --tool memscan clear 再重新扫描。')
        return
    try:
        names = config.load_config().get('game_window', {}).get('process_names', ['Raft'])
        pid = memory.find_process_id(names)
        if pid is None:
            print('[内存] 未找到游戏进程（%s）。请先启动游戏再运行。' % names)
            return
        if active and int(state['pid']) != pid:
            print('[内存] 游戏进程已更换（扫描 PID %s，当前 PID %s），旧地址不可复用。'
                  '请先 --tool memscan clear 再重新扫描。' % (state['pid'], pid))
            return
        if not active:
            print('[内存] 初始全量扫描：类型 %s 值 %s（大范围首次扫描约需 1~3 分钟）…'
                  % (vtype, value))
            found = memory.scan_value(pid, vtype, value)
            if found is None:
                print('[内存] 候选超过上限（初始值太常见）。建议：换个更独特的数值，'
                      '或换"状态=0"以外的时机（如快捷栏序号 1~8 等小范围值）再扫。')
                return
            state = {'type': vtype, 'pid': pid, 'initialized': True,
                     'candidates': found,
                     # scan_value 在匹配时已确认每个地址等于该值；首轮即可 changed/unchanged。
                     'last_values': dict((a, value) for a in found)}
            _save_mem_state(state)
            print('[内存] 初始候选 %d 个。下一步：到游戏里让目标状态发生变化，'
                  '然后运行 --tool memscan changed。' % len(found))
            return
        cands = state['candidates']
        last = state.get('last_values', {})
        if action in ('changed', 'unchanged') and any(a not in last for a in cands):
            print('[内存] 扫描状态缺少初始值基线，不能比较变化。请先 --tool memscan clear 再重新扫描。')
            return
        print('[内存] 读取 %d 个候选的当前值…' % len(cands))
        vals = memory.read_many(pid, cands, vtype)
        if action == 'changed':
            keep = [a for a in cands if a in vals and vals[a] != last[a]]
        elif action == 'unchanged':
            keep = [a for a in cands if a in vals and vals[a] == last[a]]
        else:
            keep = [a for a in cands if a in vals and vals[a] == value]
        state['candidates'] = keep
        state['last_values'] = dict((a, vals.get(a)) for a in keep)
        _save_mem_state(state)
        print('[内存] 剩余 %d 个候选。示例: %s' % (len(keep), ', '.join(str(a) for a in keep[:10])))
        if 0 < len(keep) <= 20:
            print('[内存] 候选已足够少！逐个验证：--tool memread 地址 %s 看哪个值'
                  '随游戏状态联动。' % vtype)
        elif len(keep) == 0:
            print('[内存] 候选清零：状态变化方向与预期相反，或游戏更新地址变了。'
                  '用 --tool memscan clear 后重试（下次用 unchanged 试试）。')
    except (OSError, ValueError, struct.error) as e:
        print('[内存] 扫描/保存失败，原扫描文件保持完整: %s' % e)




def tool_memread(args):
    """读取指定地址的当前值（验证候选地址用）: --tool memread 地址 类型"""
    if len(args) < 2:
        print('[内存] 用法: RAFT助手.exe --tool memread <地址> <int32|int16|int8|float>')
        return
    try:
        addr = int(args[0])
    except ValueError:
        print('[内存] 地址需为十进制整数: %s' % args[0])
        return
    vtype = args[1] if len(args) > 1 else 'int32'
    if vtype not in memory.TYPE_FMT:
        print('[内存] 类型只支持: %s' % ', '.join(memory.TYPE_FMT))
        return
    try:
        names = config.load_config().get('game_window', {}).get('process_names', ['Raft'])
        pid = memory.find_process_id(names)
        if pid is None:
            print('[内存] 未找到游戏进程（%s）。请先启动游戏。' % names)
            return
        reader = memory.MemReader(pid)
        val = reader.read_value(addr, vtype)
        reader.close()
        print('[内存] 地址 %d (%s) 当前值 = %s' % (addr, vtype, val))
    except Exception as e:
        print('[内存] 读取失败: %s' % e)


def _wait_for_release(secs=1.0):
    """启动宽限：等待退出键松开，避免启动瞬间误退。"""
    end = time.time() + secs
    while time.time() < end:
        if not winput.is_down(VK_F5):
            return
        time.sleep(0.05)


def _exiting():
    return winput.is_down(VK_F5)


def tool_coords():
    print('[工具] 光标坐标模式：每秒记录 2 次鼠标位置，把鼠标移到目标位置即可。')
    print('[工具] 按 F5 退出。')
    try:
        cfg = config.load_config()
    except ValueError as e:
        print('[工具] 配置错误: %s' % e)
        return
    _wait_for_release()
    while True:
        if _exiting():
            print('[工具] 已退出。')
            return
        x, y = winput.get_cursor()
        try:
            wx, wy, ww, wh = screen.game_rect(cfg)
            print('[工具] 屏幕光标: (%d,%d) | 窗口内: (%d,%d) | 比例: (%.4f,%.4f)'
                  % (x, y, x - wx, y - wy, (x - wx) / float(ww),
                     (y - wy) / float(wh)))
        except OSError as e:
            print('[工具] %s' % e)
        time.sleep(0.5)




def tool_capture_slot(slot_no, out):
    """抓快捷栏槽位整格模板（物品识别用）。"""
    try:
        if not 1 <= int(slot_no) <= 8:
            raise ValueError('槽位号必须在 1~8 之间')
        if not os.path.isabs(out):
            out = os.path.join(config.project_root(), out)
        cfg = config.load_config()
        matcher = itemmatch.ItemMatcher(cfg)
        x, y, w, h = matcher.slot_region(int(slot_no), cfg.get('hotbar', {}))
        buf, ww, hh = screen.grab_game_rel(x, y, w, h, cfg)
        d = os.path.dirname(out)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        screen.save_bmp(out, buf, ww, hh)
        _, _, _, _, var, _ = screen.region_stats(buf, ww, hh, step=1)
        print('[工具] 已保存槽位 %s 模板: %s (%dx%d，亮度方差 %d)'
              % (slot_no, out, ww, hh, var))
        print('[工具] 方差低于约 200 = 空槽，请放好物品重新抓。')
        print('[工具] 抓好后把 {"file": "items/xxx.bmp", "name": "名称", '
              '"threshold": 18} 填入 config.json 对应 templates。')
    except Exception as e:
        print('[工具] 抓取失败: %s' % e)


def tool_capture_cell(col, row, out):
    """抓背包格子模板（背包已打开、物品在网格第 col 列 row 行，从 0 数）。"""
    try:
        cfg = config.load_config()
        grid = cfg.get('fishing', {}).get('pre_cast', {}).get('auto_select', {}) \
            .get('backpack', {}).get('grid', {})
        if not 0 <= int(col) < int(grid.get('cols', 5)) \
                or not 0 <= int(row) < int(grid.get('rows', 4)):
            raise ValueError('背包行列号超出配置的网格范围（从 0 开始）')
        _, _, gww, gwh = screen.game_rect(cfg)
        cell = screen.resolve_coord(grid.get('cell', 0.056), gww)
        gap = screen.resolve_coord(grid.get('gap', 0.006), gww)
        gx = screen.resolve_coord(grid.get('x', 0.30), gww)
        gy = screen.resolve_coord(grid.get('y', 0.28), gwh)
        x = gx + int(col) * (cell + gap)
        y = gy + int(row) * (cell + gap)
        buf, ww, hh = screen.grab_game_rel(x, y, cell, cell, cfg)
        if not os.path.isabs(out):
            out = os.path.join(config.project_root(), out)
        d = os.path.dirname(out)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        screen.save_bmp(out, buf, ww, hh)
        _, _, _, _, var, _ = screen.region_stats(buf, ww, hh, step=1)
        print('[工具] 已保存背包格子(%d,%d) 模板: %s (%dx%d，亮度方差 %d)'
              % (col, row, out, ww, hh, var))
    except Exception as e:
        print('[工具] 抓取失败: %s' % e)


