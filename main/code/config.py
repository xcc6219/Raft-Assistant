# -*- coding: utf-8 -*-
"""配置加载：默认值 + 用户 config.json 深度合并，附校验与中文错误提示。"""
import copy
import json
import math
import os
import sys
import tempfile

import winput

HERE = os.path.dirname(os.path.abspath(__file__))
# 随包默认配置（出厂值；用户配置优先读项目根目录的 config.json）
DEFAULT_CONFIG_PATH = os.path.join(
    getattr(sys, '_MEIPASS', os.path.dirname(HERE)), 'configs', 'config.json')


def _frozen_dir():
    """PyInstaller 打包运行时返回 exe 所在目录，否则 None。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return None


def project_root():
    """项目根目录：打包版 = exe 同目录；源码版 = main/code 的上两级。"""
    fd = _frozen_dir()
    if fd:
        return fd
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def default_config_path():
    """用户配置：项目根目录 config.json（存在时优先），否则随包默认配置。"""
    p = os.path.join(project_root(), 'config.json')
    if os.path.isfile(p):
        return p
    return DEFAULT_CONFIG_PATH

# 合法热键名（与 main.py 的处理分支一一对应）
VALID_HOTKEYS = ('e_tap', 'fishing', 'clicker', 'calm', 'bite', 'calibration',
                 'hud', 'speed_up', 'speed_down', 'stop')

# humanize 中"区间"类字段（须为 [min, max] 数字列表）
_INTERVAL_FIELDS = (
    'tap_interval_ms', 'key_down_ms', 'click_interval_ms', 'pause_ms',
    'move_step_delay_ms', 'fishing_hook_delay_ms', 'fishing_recast_delay_ms',
    'machine_step_ms', 'slot_settle_ms', 'break_every_sec', 'break_duration_ms',
)

DEFAULTS = {
    # 全局热键。Raft 游戏内未占用 F1-F11（F12 为 Steam 截图键，勿用），均可改。
    # 布局原则：急停隔离在功能簇之外（F1 最左端）；常用功能连续排布（F6/F7/F8）；
    # 校准按钓鱼顺序连续排布（F8 试钓 / F9 平静 / F10 标记并收竿）。重复按键会被
    # 启动校验拒绝。
    'hotkeys': {
        'stop': 'F1',       # 紧急停止全部功能及校准（隔离在最左端，远离常用功能键）
        'calibration': 'F2',     # 钓鱼定向校准 开/关（悬浮窗显示校准状态）
        'speed_up': 'F3',   # 连点速度 +1 档（0.5/0.75/1/1.5/2/3 倍）
        'speed_down': 'F4', # 连点速度 -1 档
        'e_tap': 'F6',      # E 连点 开/关
        'clicker': 'F7',    # 左键连点 开/关
        'fishing': 'F8',    # 自动钓鱼 开/关（校准模式=试钓一竿）
        'calm': 'F9',       # 平静标记：仅钓鱼定向校准内使用，普通模式无作用
        'bite': 'F10',      # 标记咬钩并收竿：仅钓鱼定向校准内使用，普通模式无作用
        'hud': 'F11',       # 悬浮窗 显示/隐藏
    },
    # 人性化时序：所有间隔为 [最小, 最大] 毫秒，实际取值随机
    'humanize': {
        'tap_interval_ms': [220, 420],        # E 连点两次按键间隔
        'key_down_ms': [30, 90],              # 按键按下持续时间
        'click_interval_ms': [160, 320],      # 左键连点间隔
        'pause_ms': [400, 1400],              # 偶发微停顿时长
        'move_step_delay_ms': [12, 28],       # 鼠标分段移动每步间隔
        'fishing_hook_delay_ms': [80, 260],   # 咬钩后起竿反应延迟
        'fishing_recast_delay_ms': [1500, 3000],  # 收竿后到下次抛竿的间隔
        'machine_step_ms': [350, 800],        # 投料流程两步之间的间隔
        'slot_settle_ms': [250, 450],         # 切换槽位后的稳定时间
        'pause_chance': 0.08,                 # 每次动作后微停顿概率
        'double_tap_chance': 0.03,            # 偶发"手滑"双击概率
        'move_steps': [2, 4],                 # 鼠标移动分段数
        'break_every_sec': [180, 480],        # 每隔多久长休息一次（秒，随机）
        'break_duration_ms': [3000, 10000],   # 长休息时长（毫秒）
    },
    # 游戏窗口适配：自动定位游戏窗口，所有区域/坐标按窗口内相对坐标换算，
    # 窗口移动、改分辨率、窗口化↔全屏切换都自动适应；找不到窗口时回退全屏
    'game_window': {
        'enabled': True,
        'process_names': ['Raft'],   # 游戏进程名（不含 .exe，大小写不限）
        'fallback_fullscreen': True, # 找不到窗口时按整个屏幕处理
    },
    # 快捷栏几何（物品识别/空槽检测共用；0~1 小数=按游戏窗口宽/高比例换算，
    # 跨分辨率自动缩放；整数=像素）
    'hotbar': {
        'slot_width': 0.0292,    # 单槽宽度（1920 宽 ≈ 56px；可按窗口宽度比例或像素）
        'slot_gap': 0.0031,      # 槽间距（1920 宽 ≈ 6px）
        'bar_center_x': 0.5,     # 物品栏中心 x：比例或像素值
        'bar_y_offset': -0.0389, # 物品栏中心距窗口底部（1080 高 ≈ -42px；负=向上）
        'empty_variance_max': 220,  # 槽位亮度方差低于此值视为空（接近纯色）
    },
    # 快捷栏选中格的物品数量（只读内存，可选进阶）。用 --tool memscan 寻找：
    # 搜当前数量 → 游戏里用掉一个 → changed 筛选 → 逐个验证。找到地址填这里，
    # 各模块 refill 开启后，手持物品耗尽会自动开背包补同种物品再继续。
    'hotbar_memory': {
        'enabled': False,
        'address': 0,            # 独立验证后的数量地址（十进制）
        'type': 'int32',         # int32/int16/int8/float
        'process_names': ['Raft'],
        # 签名重定位：游戏每次启动地址会变。分析内存快照后得到的"地址附近稳定字节"
        # 填这里，启动时自动重新定位（hex 为十六进制字节串，value_offset 为目标值
        # 相对签名命中位置的偏移）。address 仍优先，失效时才用签名。
        'signature': {'hex': '', 'value_offset': 16},
    },
    # E 连点：种地与机器投料共用的功能（两者都是"手持物品、对准目标、连按 E"）。
    # 节奏与左键连点共用同一套速度设置（F3/F4 实时调速）。
    'e_tap': {
        # 可选：开启时自动在快捷栏识别目标物品（种子/投料材料等，需模板）；
        # 不配=你自己先选好手持物品，工具只负责连点，不做判断
        'auto_select': {
            'enabled': False,
            'templates': [],      # [{"file": "items/seed.bmp", "name": "种子", "threshold": 18}]
            'slots': [1, 2, 3, 4, 5, 6, 7, 8],
            'fallback': 'none',   # none=不选，保持手持不变
        },
        # 手持物品耗尽自动补给（需 hotbar_memory 地址 + 物品模板）：
        # 数量归零 → 开背包 → 找同种物品 → 拖回正在用的槽位 → 关闭 → 继续连点
        'refill': {
            'enabled': False,
            'template': {},       # {"file": "items/seed.bmp", "name": "种子", "threshold": 18}
            'backpack': {
                'open_key': 'TAB', 'close_key': 'ESC', 'drag_to_slot': 2,
                'grid': {'x': 0.30, 'y': 0.28, 'cols': 5, 'rows': 4,
                         'cell': 0.056, 'gap': 0.006},
            },
            'min_gap_sec': 8,     # 两次补给的最小间隔（防反复空补）
        },
        'start_delay_ms': 0,      # 开启后的对准延迟（投料时给时间把准星对准机器；
                                  # 种地建议保持 0）
    },
    # 自动钓鱼
    'fishing': {
        'detect': {'consecutive': 3},
        'poll_ms': 150,           # 监控轮询间隔
        'settle_ms': 1500,        # 抛竿后等待稳定再开始检测
        'timeout_ms': [18000, 25000],   # 空钩超时 → 点左键收线重抛（实测咬钩 5~15.5s）
        'auto_recast': True,      # 钓上/空钩后自动继续下一杆
        # 启动同步：按 F8 后先点一下右键，取消可能残留的鱼线再抛竿
        # （线在水中=取消；无线=无害）。避免"手上已有线时抛竿变成收线"的错位。
        'sync_on_start': True,
        # 抛竿前的准备：自动识别鱼竿/装备并选择（不配模板=不做判断，直接抛竿）
        'pre_cast': {
            'enabled': True,
            'slots': [2],   # auto_select 关闭时按此链选择（1~8）；check_empty=true 时空槽降级
            'check_empty': False,  # 链模式的空槽像素检测（默认关：需校准，见文档）
            'auto_select': {
                'enabled': True,
                # 模板优先级链：把鱼竿放任意槽位 → 校准工具抓该槽模板
                # （python debug_coords.py --slot N --out items/rod.bmp）→ 填到这里。
                # 列表为空 = 不判断，用你手里已选好的工具直接抛竿。
                'hotbar': {
                    'templates': [],
                    'slots': [1, 2, 3, 4, 5, 6, 7, 8],
                },
                # 快捷栏没有时打开背包扫网格、拖到指定快捷栏槽位（需校准网格，见文档）
                'backpack': {
                    'enabled': False,
                    'open_key': 'TAB',
                    'close_key': 'ESC',
                    'drag_to_slot': 2,
                    'grid': {'x': 0.30, 'y': 0.28, 'cols': 5, 'rows': 4,
                             'cell': 0.056, 'gap': 0.006},
                },
                # 都没找到时的行为：none=不选直接抛竿（默认，不做判断）
                # slot=按 fallback_slot 赌一把；abort=停止并提示"未找到"
                'fallback': 'none',
                'fallback_slot': 2,
            },
        },
        # 鱼饵优先级链（高级饵 → 降级）。Raft 鱼饵（Simple/Advanced/Expert Fishing
        # Bait）在 Trading Post 用 Trash Cube 购买；装备鱼竿时按住右键打开选饵面板。
        'bait_select': {
            'enabled': False,
            # scan=按住右键开面板后，在面板区域滑窗搜索饵图标（按 templates 优先级，
            #      最高级鱼饵放最前，找到即点选；位置记忆，下次直接点）；
            # spots=按固定坐标点选（旧方式）
            'mode': 'scan',
            # 鱼饵图标模板（优先级链）：把每种鱼饵放进快捷栏一格，用校准工具
            # --slot 抓模板；size 为面板上图标的边长（与快捷栏槽尺寸不同时自动缩放）
            'templates': [],   # [{"file": "items/bait_expert.bmp", "name": "专家饵",
                               #   "threshold": 18, "size": 34}]
            'scan_region': {'x': 0.30, 'y': 0.22, 'w': 0.40, 'h': 0.56},  # 面板出现区域
            'scan_step': 4,       # 滑窗步长（像素；越大越快越粗）
            'rmb_hold_ms': [400, 700],     # 按住右键开面板的时长
            'spot_size': 34,               # spots 模式：检测空/满的取样方块边长
            'empty_variance_max': 220,     # spots 模式：低于此方差视为空
            'spots': [],                   # spots 模式：[{"x": 960, "y": 500}, ...]
        },
        # 默认主线：只读已校准的内存状态，读失败停止，不回退像素。
        # 特征需先经人工标注及独立游戏回合验证，不能用示例地址代替。
        'memory': {
            'enabled': True,
            'process_names': ['Raft'],
            # 审核描述仅记录已验证布局，不保存旧对象 VA，也不由候选自动生成。
            'validation': {},
        },
        # 起竿后等待收线动画完成
        'after_hook': {'wait_ms': [2500, 4000]},
    },
    # 前台窗口守卫（可选）：开启后仅当前台窗口是指定进程（如 Raft）时响应热键，
    # 避免在其他程序里误按 F 键触发功能。默认关闭。
    'hotkey_guard': {
        'enabled': False,
        'process_names': ['Raft'],
    },
    # 其他
    'misc': {
        'clicker_key': 'left',  # 左键连点的鼠标键
    },
    # 悬浮窗
    'hud': {'enabled': True, 'opacity': 0.85},
    'memory_calibration': {'max_unmatched_rounds': 3},
    # 调试（默认全开并写入根目录 运行日志.log，便于回传诊断调参；调好后可关）
    'debug': {
        'log_state_changes': True,   # 打印状态变化
        'show_fishing_diff': True,   # 钓鱼实时差异值（每秒一行摘要，超阈值立即打印）
        'show_item_diffs': True,     # 物品识别时打印每个槽位/格子的差异值
        'log_intervention': True,    # 功能运行中记录用户手动按键（介入分析用）
    },
}


def _merge(dst, src):
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        else:
            dst[k] = v


def _check_interval(v):
    return isinstance(v, (list, tuple)) and len(v) == 2 and \
        all(not isinstance(n, bool) and isinstance(n, (int, float))
            and math.isfinite(n) and n >= 0 for n in v) and v[0] <= v[1]


def _validate(cfg):
    errors = []
    # 热键：名称合法、键码合法、互不重复；已移除的功能（如旧版收漂浮物）自动忽略
    vk_map = {}
    for name in list(cfg['hotkeys'].keys()):
        if name not in VALID_HOTKEYS:
            cfg['hotkeys'].pop(name)  # 旧配置里的过时热键：直接忽略，不报错
            continue
        key = cfg['hotkeys'][name]
        try:
            vk = winput.vk_from_name(key)
        except ValueError as e:
            errors.append('热键 %s: %s' % (name, e))
            continue
        if vk in vk_map:
            errors.append('热键 %s 与 %s 重复（同一按键）' % (name, vk_map[vk]))
        vk_map[vk] = name
        cfg['hotkeys'][name] = vk
    # humanize 区间形状
    for f in _INTERVAL_FIELDS:
        v = cfg['humanize'].get(f)
        if not _check_interval(v):
            errors.append('humanize.%s 必须是 [最小值, 最大值] 数字列表，收到: %r' % (f, v))
    if not _check_interval(cfg['humanize'].get('move_steps')):
        errors.append('humanize.move_steps 必须是 [最小, 最大] 数字列表')
    # 前台窗口守卫
    if not isinstance(cfg['hotkey_guard'].get('process_names'), list):
        errors.append('hotkey_guard.process_names 必须是字符串列表: %r'
                      % cfg['hotkey_guard'].get('process_names'))
    # 游戏窗口适配
    if not isinstance(cfg['game_window'].get('process_names'), list):
        errors.append('game_window.process_names 必须是字符串列表: %r'
                      % cfg['game_window'].get('process_names'))
    # 快捷栏几何
    for f in ('slot_width', 'slot_gap', 'bar_center_x', 'bar_y_offset',
              'empty_variance_max'):
        v = cfg['hotbar'].get(f)
        if not isinstance(v, (int, float)):
            errors.append('hotbar.%s 必须是数字: %r' % (f, v))
    # 只读内存配置
    hm = cfg.get('hotbar_memory', {})
    if not isinstance(hm.get('address', 0), (int, float)):
        errors.append('hotbar_memory.address 必须是数字: %r' % hm.get('address'))
    fm = cfg['fishing'].get('memory', {})
    for section, prefix in ((hm, 'hotbar_memory'),):
        for field in ('address', 'process_id'):
            value = section.get(field, 0)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                errors.append('%s.%s 必须是非负整数' % (prefix, field))
        if section.get('type', 'int32') not in memory_types():
            errors.append('%s.type 只支持 int8/int16/int32/float' % prefix)
        if not isinstance(section.get('enabled', False), bool):
            errors.append('%s.enabled 必须是 true/false' % prefix)
    if not isinstance(fm.get('enabled', True), bool):
        errors.append('fishing.memory.enabled 必须是 true/false')
    validation = fm.get('validation', {})
    if not isinstance(validation, dict):
        errors.append('fishing.memory.validation 必须是审核描述对象')
    else:
        if 'approved' in validation and not isinstance(validation['approved'], bool):
            errors.append('fishing.memory.validation.approved 必须是 true/false')
        if 'validated_rounds' in validation:
            rounds = validation['validated_rounds']
            if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 0:
                errors.append('fishing.memory.validation.validated_rounds 必须是非负整数')
        for field in ('abi', 'class_name', 'assembly'):
            if field in validation and (not isinstance(validation[field], str) or not validation[field]):
                errors.append('fishing.memory.validation.%s 必须是非空字符串' % field)
        size = validation.get('instance_size')
        if size is not None and (isinstance(size, bool) or not isinstance(size, int)
                                 or not 16 <= size <= 65536):
            errors.append('fishing.memory.validation.instance_size 必须是 16~65536 的整数')
        offsets = validation.get('offsets')
        if offsets is not None:
            required = {'native', 'owner', 'active', 'fish_on_hook', 'fish_escaped'}
            if not isinstance(offsets, dict) or set(offsets) != required or any(
                    isinstance(value, bool) or not isinstance(value, int) or value < 16
                    for value in offsets.values()):
                errors.append('fishing.memory.validation.offsets 必须包含五个字段的整数偏移')
        hint = validation.get('owner_hint', {})
        if not isinstance(hint, dict) or (hint and any(
                isinstance(hint.get(field), bool) or not isinstance(hint.get(field), int)
                or hint[field] <= 0 for field in ('process_id', 'owner'))):
            errors.append('fishing.memory.validation.owner_hint 必须包含正整数 process_id/owner')
    for sec, name in ((hm, 'hotbar_memory.signature'),):
        sig = sec.get('signature') or {}
        if sig and (not isinstance(sig, dict)
                    or not isinstance(sig.get('hex', ''), str)
                    or not isinstance(sig.get('value_offset', 0), (int, float))):
            errors.append('%s 必须是 {"hex": "十六进制", "value_offset": 数字}: %r'
                          % (name, sig))
        elif sig:
            try:
                bytes.fromhex(sig.get('hex', ''))
                if isinstance(sig.get('value_offset', 0), bool) or \
                        not isinstance(sig.get('value_offset', 0), int):
                    raise ValueError()
            except (ValueError, TypeError):
                errors.append('%s 需有效十六进制 hex 和整数 value_offset' % name)
    fcfg = cfg['fishing']
    unmatched_limit = cfg.get('memory_calibration', {}).get('max_unmatched_rounds', 3)
    if isinstance(unmatched_limit, bool) or not isinstance(unmatched_limit, int) \
            or unmatched_limit <= 0:
        errors.append('memory_calibration.max_unmatched_rounds 必须是正整数')
    for field in ('timeout_ms',):
        if not _check_interval(fcfg.get(field)) or fcfg[field][0] <= 0:
            errors.append('fishing.%s 必须是正数区间 [最小, 最大]' % field)
    for section, field in ((fcfg, 'poll_ms'), (fcfg, 'settle_ms'),
                           (fcfg['detect'], 'consecutive')):
        value = section.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or value <= 0:
            errors.append('fishing.%s 必须是有限正数' % field)
    if not _check_interval(fcfg.get('after_hook', {}).get('wait_ms')):
        errors.append('fishing.after_hook.wait_ms 必须是非负数区间')
    for sec, name in ((hm, 'hotbar_memory.process_names'),
                      (fm, 'fishing.memory.process_names')):
        if not isinstance(sec.get('process_names', []), list):
            errors.append('%s 必须是字符串列表（如 ["Raft"]）: %r'
                          % (name, sec.get('process_names')))
    et = cfg.get('e_tap', {})
    if isinstance(et, dict) and et.get('refill', {}).get('enabled') \
            and not et.get('refill', {}).get('template', {}).get('file'):
        errors.append('e_tap.refill 已启用但未配 template（物品图标模板）')
    for s in cfg['fishing']['pre_cast'].get('slots', []):
        try:
            s = int(s)
        except (TypeError, ValueError):
            errors.append('pre_cast.slots 槽位号必须是 1~8 的整数，收到: %r' % s)
            continue
        if not 1 <= s <= 8:
            errors.append('pre_cast.slots 槽位号必须在 1~8 之间，收到: %r' % s)
    # 各模块的物品识别（auto_select）配置
    for sec_name in ('fishing.pre_cast.auto_select', 'e_tap.auto_select'):
        sec = cfg
        for part in sec_name.split('.'):
            sec = sec.get(part, {}) if isinstance(sec, dict) else {}
        if not isinstance(sec, dict):
            errors.append('%s 必须是对象: %r' % (sec_name, sec))
            continue
        for t in sec.get('hotbar', sec).get('templates', []) if 'pre_cast' in sec_name \
                else sec.get('templates', []):
            if not isinstance(t, dict) or not isinstance(t.get('file', ''), str):
                errors.append('%s.templates 每项必须是 {"file": "路径", ...}: %r'
                              % (sec_name, t))
        slots = sec.get('hotbar', sec).get('slots', []) if 'pre_cast' in sec_name \
            else sec.get('slots', [])
        for s in slots:
            try:
                s = int(s)
            except (TypeError, ValueError):
                errors.append('%s.slots 槽位号必须是 1~8 的整数: %r' % (sec_name, s))
                continue
            if not 1 <= s <= 8:
                errors.append('%s.slots 槽位号必须在 1~8 之间: %r' % (sec_name, s))
        fb = sec.get('fallback', 'none')
        if fb not in ('none', 'slot', 'abort'):
            errors.append('%s.fallback 只支持 none/slot/abort: %r' % (sec_name, fb))
    for spot in cfg['fishing']['bait_select'].get('spots', []):
        if not isinstance(spot, dict) or 'x' not in spot or 'y' not in spot:
            errors.append('bait_select.spots 每项必须是 {"x": 数字, "y": 数字}: %r' % spot)
    if errors:
        raise ValueError('配置错误:\n  - ' + '\n  - '.join(errors))


def memory_types():
    return ('int8', 'int16', 'int32', 'float')


_LAYOUT_KEYS = ('abi', 'class_name', 'assembly', 'instance_size', 'offsets')


def disk_approved_layout(path=None):
    """读磁盘 config.json 中已批准的 validation 布局摘要；未批准或缺失返回 None。

    故意读磁盘而不是内存里的 cfg：自动批准必须以“当前磁盘上仍批准”为前提，
    防止把已被外部撤销/修改的批准复活。path 默认取项目根目录 config.json，
    使用 --config 自定义路径时应传入实际加载的文件。
    """
    if path is None:
        path = os.path.join(project_root(), 'config.json')
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
    except (IOError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    fishing = data.get('fishing')
    memory_cfg = fishing.get('memory') if isinstance(fishing, dict) else None
    validation = memory_cfg.get('validation') if isinstance(memory_cfg, dict) else None
    if not isinstance(validation, dict) or validation.get('approved') is not True:
        return None
    layout = {}
    for key in _LAYOUT_KEYS:
        value = validation.get(key)
        if value is None:
            return None
        layout[key] = value
    return layout


def layout_matches(layout, proposal):
    """proposal 的布局字段与已批准 layout 完全一致时返回 True。"""
    if not isinstance(layout, dict) or not isinstance(proposal, dict):
        return False
    for key, value in layout.items():
        if key == 'offsets':
            if not isinstance(value, dict) or proposal.get('offsets') != value:
                return False
        elif proposal.get(key) != value:
            return False
    return True


def save_validation(validation, expected=None, path=None):
    """把 validation 写入用户 config.json（只动 fishing.memory.validation 一个键）。

    - expected（已批准布局）给定时，磁盘当前 validation 必须仍 approved 且布局一致，
      否则拒绝写入（防止覆盖开发者的撤销/修改）；
    - 合并结果先做静态配置校验，再核对文件未被外部改动，最后 temp+fsync+os.replace
      原子替换；任何失败只返回原因，不抛异常、不影响校准继续。
    path 默认取项目根目录 config.json，使用 --config 自定义路径时应传入实际加载的文件。
    返回 (True, 路径) 或 (False, 原因)。
    """
    if path is None:
        path = os.path.join(project_root(), 'config.json')
    folder = os.path.dirname(os.path.abspath(path))
    try:
        before = os.stat(path)
        with open(path, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
    except (IOError, ValueError, OSError):
        return False, '磁盘 config.json 不存在或不可解析'
    if not isinstance(data, dict):
        return False, '磁盘 config.json 不是 JSON 对象'
    if expected is not None:
        fishing = data.get('fishing')
        memory_cfg = fishing.get('memory') if isinstance(fishing, dict) else None
        current = memory_cfg.get('validation') if isinstance(memory_cfg, dict) else None
        if not isinstance(current, dict) or current.get('approved') is not True \
                or not layout_matches(expected, current):
            return False, '磁盘 validation 已被撤销或修改，跳过自动写入'
    fishing = data.setdefault('fishing', {})
    if not isinstance(fishing, dict):
        return False, '磁盘 fishing 段不是对象，放弃写入'
    memory_cfg = fishing.setdefault('memory', {})
    if not isinstance(memory_cfg, dict):
        return False, '磁盘 fishing.memory 段不是对象，放弃写入'
    merged = copy.deepcopy(data)
    merged['fishing']['memory']['validation'] = validation
    temp_path = None
    try:
        # 清理上次进程被终止可能残留的临时文件（前缀为本函数专用）
        for name in os.listdir(folder):
            if name.startswith('.raft_config_') and name.endswith('.tmp'):
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass
        descriptor, temp_path = tempfile.mkstemp(prefix='.raft_config_', suffix='.tmp', dir=folder)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            json.dump(merged, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        try:
            load_config(temp_path)
        except ValueError as exc:
            return False, '合并后的配置未通过校验，放弃写入: %s' % exc
        try:
            after = os.stat(path)
        except OSError:
            return False, '目标文件在写入前消失，放弃写入'
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            return False, 'config.json 在写入前被外部修改，放弃本次自动写入'
        os.replace(temp_path, path)
        temp_path = None
        return True, path
    except (OSError, IOError, ValueError) as exc:
        return False, '写入 config.json 失败，本次自动写入放弃: %s' % exc
    finally:
        if temp_path is not None and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def load_config(path=None):
    cfg = copy.deepcopy(DEFAULTS)
    if path is None:
        path = default_config_path()
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                user = json.load(f)
        except (IOError, ValueError) as e:
            raise ValueError('无法读取配置文件 %s: %s' % (path, e))
        if not isinstance(user, dict):
            raise ValueError('配置文件必须是 JSON 对象: %s' % path)
        old_keys = user.get('hotkeys', {})
        if isinstance(old_keys, dict) and 'memrec' in old_keys:
            old_keys.setdefault('calibration', old_keys.pop('memrec'))
        user.pop('memrec', None)
        old_calibration = user.get('memory_calibration', {})
        if isinstance(old_calibration, dict):
            old_calibration.pop('max_snapshot_mb', None)
            old_calibration.pop('max_candidates', None)
        fishing = user.get('fishing', {})
        if isinstance(fishing, dict) and isinstance(fishing.get('memory'), dict):
            # 旧地址、取值和签名不再能授权普通钓鱼；只迁移新模式实际使用的三项。
            fishing['memory'] = {key: value for key, value in fishing['memory'].items()
                                 if key in ('enabled', 'process_names', 'validation')}
        _merge(cfg, user)
    try:
        _validate(cfg)
    except (TypeError, AttributeError) as e:
        raise ValueError('配置字段类型错误: %s' % e)
    return cfg
