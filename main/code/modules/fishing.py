# -*- coding: utf-8 -*-
"""按审核布局动态定位本竿 Bobber；物品和鱼饵模板仅用于装备辅助。"""
import copy
import random
import struct
import time

import itemmatch
import bobber_memory
import memory
import screen
import winput
from modules.base import BaseModule


class FishingModule(BaseModule):

    label = '自动钓鱼'

    def __init__(self, cfg, human, state, cache=None):
        super(FishingModule, self).__init__('fishing', cfg, human, state)
        f = cfg['fishing']
        self.fc = f
        self._hit_count = 0
        self._synced_once = False
        self._bait_warned = False
        self._matcher = itemmatch.ItemMatcher(cfg)
        self._bobber = None
        self._selected = None
        self._memory_ready = False
        self._memory_pid = None
        self._memory_armed = False
        self._cache = cache  # 与后台预加载共用的 (pid, profile, known) 缓存 dict

    @staticmethod
    def _resolve_region(r, ww, wh):
        return screen.resolve_region(r, rect=(0, 0, ww, wh))

    def on_activate(self):
        """每次开启重置启动同步与检测基线。"""
        if self._bobber is not None:
            self._bobber.close()
            self._bobber = None
        self._synced_once = False
        self._hit_count = 0
        self._bait_warned = False
        self._selected = None
        self._memory_ready = False
        self._memory_armed = False

    # ---------------- 一轮完整流程 ----------------


    def _sync_cancel(self):
        """启动同步：点按右键取消可能残留的鱼线。

        线在水中：右键=取消钓鱼（不扣耐久，研究已核实）；
        无线：点按右键无效果（选饵面板需"按住"才打开）。
        """
        self._set_state(True, '同步状态')
        print('[钓鱼] 启动同步：点右键取消残留鱼线')
        try:
            winput.click('right', down_secs=random.uniform(0.08, 0.15))
        except OSError:
            pass
        return self._sleep(random.uniform(1.0, 1.5))

    def tick(self):
        if not self._ok():
            return
        if not self.fc.get('memory', {}).get('enabled'):
            self._memory_error('未启用内存检测，请检查 fishing.memory.enabled')
            return
        # 特征定位必须在抛竿前完成；检测期间不做全内存扫描，也不降级为像素。
        if not self._memory_ready:
            if not self._prepare_memory():
                return
        if not self._check_memory_process():
            return
        # 0. 启动同步：取消可能残留的鱼线，保证"抛竿"点击时线不在水里
        if not self._synced_once:
            self._synced_once = True
            if self.fc.get('sync_on_start', True):
                if not self._sync_cancel():
                    return
        if not self._ok():
            return  # 同步期间被关闭/急停：绝不继续抛竿
        # 1. 选择工具（自动识别鱼竿 / 固定链 / 不判断）
        if not self._select_slots():
            return
        if not self._ok():
            return  # 选工具期间被关闭/急停
        # 2. （可选）选高级鱼饵：按住右键开面板 → 按优先级点选，空槽自动降级
        if not self._select_bait():
            return
        if not self._ok():
            return  # 选饵期间被关闭/急停
        # 3. 紧邻抛竿点读旧对象；新竿完成 settle 后重新发现，不能永久锁旧 VA。
        before = self._before_cast()
        if before is None or not self._ok():
            return
        self._set_state(True, '抛竿')
        print('[钓鱼] 抛竿（点击左键）')
        winput.click('left', down_secs=self.human.secs('key_down'))
        if not self._sleep(self.fc.get('settle_ms', 1500) / 1000.0):
            return
        if not self._select_bobber(before):
            return
        # 4. 每竿先读取平静状态，再允许连续咬钩值触发收竿。
        self._set_state(True, '等待咬钩')
        self._hit_count = 0
        to = self.fc.get('timeout_ms', [18000, 25000])
        timeout = random.uniform(float(to[0]), float(to[1])) / 1000.0
        start = time.monotonic()
        bite = False
        while self._ok() and time.monotonic() - start < timeout:
            if self._bite_detected():
                bite = True
                break
            if not self._sleep(self.fc.get('poll_ms', 200) / 1000.0):
                return
        if not self._ok():
            return
        if bite:
            # 5. 起竿（模拟真人反应延迟）
            self._set_state(True, '咬钩！收竿')
            if not self._sleep(self.human.secs('fishing_hook_delay')):
                return
            winput.click('left', down_secs=self.human.secs('key_down'))
            print('[钓鱼] 咬钩确认，已点击收竿')
            self._set_state(True, '收线中')
            ah = self.fc.get('after_hook', {}).get('wait_ms', [2500, 4000])
            if not self._sleep(random.uniform(float(ah[0]), float(ah[1])) / 1000.0):
                return
        else:
            # 6. 超时使用取消操作回到未抛线状态，避免左键的抛/收翻转累积错位。
            self._set_state(True, '空钩收线')
            print('[钓鱼] 未检测到咬钩（%.0f 秒），右键取消后重试；请检查内存特征' % timeout)
            winput.click('right', down_secs=self.human.secs('key_down'))
            if not self._sleep(random.uniform(1.2, 2.2)):
                return
        if not self.fc.get('auto_recast', True):
            self.deactivate()
            return
        # 收竿后的人性化休息（微停顿/长休息都在线已收回时进行，不误咬钩窗口）
        if not self.human.relax(self._sleep):
            return
        if not self._sleep(self.human.secs('fishing_recast')):
            return

    # ---------------- 工具选择 ----------------

    def _select_slots(self):
        pc = self.fc.get('pre_cast', {})
        if not pc.get('enabled'):
            return True
        auto = pc.get('auto_select', {})
        if auto.get('enabled'):
            return self._auto_select(auto)
        # 固定链模式：按 slots 顺序选择（可选空槽降级）
        for slot in pc.get('slots', []):
            if not self._ok():
                return False
            s = int(slot)
            winput.tap(winput.vk_from_name(str(s)))
            self._set_state(True, '切换槽位 %d' % s)
            if not self._sleep(self.human.secs('slot_settle')):
                return False
            if pc.get('check_empty') and self._slot_is_empty(s):
                continue  # 空槽 → 自动降级到下一个
            return True
        return True

    def _auto_select(self, auto):
        """自动识别：快捷栏 → 背包 → fallback。"""
        debug = self.cfg.get('debug', {}).get('show_item_diffs', False)
        hb = auto.get('hotbar', {})
        tpls = hb.get('templates', [])
        geo = self.cfg.get('hotbar', {})
        if tpls:
            self._set_state(True, '识别快捷栏')
            slot, name = self._matcher.find_in_hotbar(
                tpls, hb.get('slots', [1, 2, 3, 4, 5, 6, 7, 8]), geo, debug)
            if slot is not None:
                winput.tap(winput.vk_from_name(str(slot)))
                print('[钓鱼] 识别到 %s（槽 %d），已选中' % (name, slot))
                self._set_state(True, '已选槽%d(%s)' % (slot, name))
                return self._sleep(self.human.secs('slot_settle'))
            # 快捷栏没找到 → 背包
            bp = auto.get('backpack', {})
            if bp.get('enabled'):
                print('[钓鱼] 快捷栏未找到，打开背包搜索')
                self._set_state(True, '在背包中查找')
                winput.tap(winput.vk_from_name(bp.get('open_key', 'TAB')))
                if not self._sleep(random.uniform(0.7, 1.0)):
                    return False
                found = None
                for t in tpls:
                    cell = self._matcher.find_in_backpack(t, bp.get('grid', {}), debug)
                    if cell is not None:
                        found = (t, cell)
                        break
                if found is not None:
                    t, (col, row) = found
                    name = t.get('name', t.get('file', '?'))
                    print('[钓鱼] 背包找到 %s（格 %d,%d），拖到槽 %d'
                          % (name, col, row, int(bp.get('drag_to_slot', 2))))
                    self._set_state(True, '背包找到%s，移到快捷栏' % name)
                    self._drag_from_backpack(col, row, bp, int(bp.get('drag_to_slot', 2)), geo)
                    if not self._ok():
                        return False
                    winput.tap(winput.vk_from_name(str(int(bp.get('drag_to_slot', 2)))))
                    self._set_state(True, '已装备%s' % name)
                    return self._sleep(self.human.secs('slot_settle'))
                winput.tap(winput.vk_from_name(bp.get('close_key', 'ESC')))
                if not self._sleep(0.4):
                    return False
        # 没找到 → fallback
        fb = auto.get('fallback', 'none')
        if fb == 'abort':
            print('[钓鱼] 未找到所需物品（快捷栏/背包），按配置停止')
            self._set_state(False, '未找到所需物品（快捷栏/背包），已停止')
            self.deactivate()
            return False
        if fb == 'slot':
            print('[钓鱼] 未找到所需物品，按兜底槽 %d' % auto.get('fallback_slot', 2))
            winput.tap(winput.vk_from_name(str(auto.get('fallback_slot', 2))))
            return self._sleep(self.human.secs('slot_settle'))
        print('[钓鱼] 未配识别模板，不判断（用当前手持工具）')
        return True  # none：不做判断，用当前手持工具直接抛竿

    def _drag_from_backpack(self, col, row, bp, target_slot, geo):
        """把背包格子里的物品拖到指定快捷栏槽位，然后关闭背包。"""
        grid = bp.get('grid', {})
        sx, sy = self._matcher.backpack_cell_center(col, row, grid)
        tx, ty, tw, th = self._matcher.slot_region(target_slot, geo)
        mx1, my1 = screen.to_game_screen(sx, sy, self.cfg)
        mx2, my2 = screen.to_game_screen(tx + tw // 2, ty + th // 2, self.cfg)
        winput.move_to(mx1, my1, steps=self.human.move_steps(), jitter=1)
        time.sleep(random.uniform(0.05, 0.12))
        winput.mouse_down('left')
        try:
            time.sleep(random.uniform(0.05, 0.12))
            winput.move_to(mx2, my2, steps=self.human.move_steps(),
                           step_delay_secs=self.human.secs('move_step_delay'), jitter=1)
            time.sleep(random.uniform(0.05, 0.12))
        finally:
            winput.mouse_up('left')
        time.sleep(random.uniform(0.15, 0.30))
        winput.tap(winput.vk_from_name(bp.get('close_key', 'ESC')))

    def _slot_is_empty(self, slot):
        try:
            x, y, w, h = self._matcher.slot_region(slot, self.cfg.get('hotbar', {}))
            buf, ww, hh = screen.grab_game_rel(x, y, w, h, self.cfg)
        except Exception:
            return False
        _, _, _, _, var, _ = screen.region_stats(buf, ww, hh, step=1)
        return var < int(self.cfg.get('hotbar', {}).get('empty_variance_max', 220))

    # ---------------- 鱼饵优先级链 ----------------

    def _select_bait(self):
        bs = self.fc.get('bait_select', {})
        if not bs.get('enabled'):
            if not self._bait_warned:
                self._bait_warned = True
                print('[钓鱼] 鱼饵自动选择未启用（config.json 的 bait_select.enabled=false；'
                      '普通鱼无需鱼饵，钓交易稀有鱼时才需要，启用步骤见文档 2.4）')
            return True
        tpls = bs.get('templates', [])
        if bs.get('mode', 'scan') == 'scan' and tpls:
            # 面板滑窗搜索：按优先级（高级饵在前）自动找饵并点选
            return self._select_bait_scan(bs, tpls)
        if not tpls and not bs.get('spots'):
            return True  # 都没配置 → 不用鱼饵直接钓
        # spots 固定坐标模式
        winput.mouse_down('right')
        hms = bs.get('rmb_hold_ms', [400, 700])
        if not self._sleep(random.uniform(float(hms[0]), float(hms[1])) / 1000.0):
            winput.mouse_up('right')
            return False
        picked = False
        for spot in bs.get('spots', []):
            if not self._ok():
                winput.mouse_up('right')
                return False
            x, y = int(spot['x']), int(spot['y'])
            if spot.get('check_empty', True) and \
                    self._spot_is_empty(x, y, int(bs.get('spot_size', 34))):
                self._set_state(True, '该鱼饵槽空，降级')
                continue
            sx, sy = screen.to_game_screen(x, y, self.cfg)
            winput.click_at(sx, sy, steps=self.human.move_steps(), jitter=1)
            picked = True
            self._set_state(True, '已选鱼饵')
            break
        winput.mouse_up('right')
        if not picked:
            self._set_state(True, '无可用鱼饵，直接钓')
        return self._sleep(self.human.secs('slot_settle'))

    def _select_bait_scan(self, bs, tpls):
        """scan 模式：按住右键开面板 → 按优先级链在面板区域滑窗搜索饵图标 → 点选。

        找到的位置会记忆（下次直接验证后点击，失败才重扫）。
        """
        _, _, ww, wh = screen.game_rect(self.cfg)
        rect = self._resolve_region(
            bs.get('scan_region', {'x': 0.30, 'y': 0.22, 'w': 0.40, 'h': 0.56}), ww, wh)
        step = int(bs.get('scan_step', 4))
        winput.mouse_down('right')
        hms = bs.get('rmb_hold_ms', [400, 700])
        if not self._sleep(random.uniform(float(hms[0]), float(hms[1])) / 1000.0):
            winput.mouse_up('right')
            return False
        picked = None
        for t in tpls:
            if not self._ok():
                break
            self._set_state(True, '搜索%s' % t.get('name', '鱼饵'))
            pos = self._matcher.find_in_region(t, rect, step=step)
            if pos is not None:
                picked = (t, pos)
                break
        if picked is not None and self._ok():
            t, (cx, cy) = picked
            sx, sy = screen.to_game_screen(cx, cy, self.cfg)
            winput.click_at(sx, sy, steps=self.human.move_steps(), jitter=1)
            self._set_state(True, '已选%s' % t.get('name', '鱼饵'))
        else:
            self._set_state(True, '未找到鱼饵，直接钓')
        winput.mouse_up('right')
        return self._sleep(self.human.secs('slot_settle'))

    def _spot_is_empty(self, x, y, size):
        try:
            half = size // 2
            buf, w, h = screen.grab_game_rel(x - half, y - half, size, size, self.cfg)
        except Exception:
            return False
        _, _, _, _, var, _ = screen.region_stats(buf, w, h, step=1)
        return var < int(self.fc.get('bait_select', {}).get('empty_variance_max', 220))

    # ---------------- 只读内存检测 ----------------

    def _memory_error(self, detail):
        self._memory_ready = False
        self._selected = None
        self._memory_armed = False
        self._hit_count = 0
        token = getattr(self._context, 'token', None) or self._session
        self._fail_session(token, detail)
        print('[钓鱼] %s；已停止，不发送后续操作，也不回退像素检测' % detail)
        return None

    def shutdown(self):
        super(FishingModule, self).shutdown()
        if not self.is_alive() and self._bobber is not None:
            self._bobber.close()
            self._bobber = None

    def _check_memory_process(self):
        if not self._ok():
            return False
        try:
            names = self.fc.get('memory', {}).get('process_names', ['Raft'])
            if self._memory_pid is None or memory.find_process_id(names) != self._memory_pid:
                raise OSError('游戏进程退出或已更换，请重新开启钓鱼并动态定位')
            return True
        except (OSError, ValueError, TypeError) as exc:
            self._memory_error(str(exc))
            return False

    @staticmethod
    def _approval(m):
        validation = m.get('validation', {})
        rounds = validation.get('validated_rounds', 0) if isinstance(validation, dict) else 0
        if not isinstance(validation, dict) or validation.get('approved') is not True \
                or isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 6:
            raise OSError('定向字段尚未完成至少6轮实机审核；先按 F2 定向校准，再填写 validation')
        if validation.get('class_name') != 'Bobber' or validation.get('assembly') != 'Assembly-CSharp':
            raise OSError('审核类型必须是 Assembly-CSharp.Bobber；请按 F2 重新校准')
        if not isinstance(validation.get('abi'), str) or not validation['abi']:
            raise OSError('审核描述缺少 ABI；请按 F2 重新校准')
        size = validation.get('instance_size')
        fields = {'native', 'owner', 'active', 'fish_on_hook', 'fish_escaped'}
        offsets = validation.get('offsets')
        if isinstance(size, bool) or not isinstance(size, int) or not 16 <= size <= 65536 \
                or not isinstance(offsets, dict) or set(offsets) != fields:
            raise OSError('审核描述缺少完整实例大小及五个字段偏移；请按 F2 重新校准')
        for key, offset in offsets.items():
            width = 8 if key in ('native', 'owner') else 1
            if isinstance(offset, bool) or not isinstance(offset, int) \
                    or offset < 16 or offset + width > size:
                raise OSError('审核描述的 %s 偏移越界（实例大小 %d）；请按 F2 重新校准'
                              % (key, size))
        hint = validation.get('owner_hint')
        if not isinstance(hint, dict) or any(
                isinstance(hint.get(key), bool) or not isinstance(hint.get(key), int)
                or hint[key] <= 0 for key in ('process_id', 'owner')):
            raise OSError('审核描述缺少有效 owner_hint（正整数 process_id/owner）；请按 F2 重新校准')
        return validation

    def _prepare_memory(self):
        """只使用审核布局；所有类、vtable 和实例 VA 都来自当前进程。

        同 PID 的预加载布局经活体校验后可跳过元数据重扫；缓存实例只作点读种子。
        """
        try:
            validation = self._approval(self.fc.get('memory', {}))
            if not self._ok():
                return False
            names = self.fc['memory'].get('process_names', ['Raft'])
            pid = memory.find_process_id(names)
            if pid is None:
                raise OSError('未找到游戏进程，请启动 Raft 后重新开启钓鱼')
            self._set_state(True, '定位已审核 Bobber 布局')
            cached = self._cache if isinstance(self._cache, dict) else {}
            use_cache = cached.get('state') == 'ready' and cached.get('pid') == pid \
                and isinstance(cached.get('profile'), dict) and cached.get('profile')
            self._bobber = bobber_memory.BobberReader(
                pid, cancel=lambda: not self._ok(),
                progress=lambda detail: self._set_state(True, str(detail)))
            profile = None
            if use_cache:
                try:
                    profile = self._bobber.adopt_profile(
                        cached['profile'], list(cached.get('known') or []))
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    print('[钓鱼] 预加载布局未通过活体校验（%s），改为完整重新定位' % exc)
                    use_cache = False
                    self._bobber = bobber_memory.BobberReader(
                        pid, cancel=lambda: not self._ok(),
                        progress=lambda detail: self._set_state(True, str(detail)))
            if profile is None:
                profile = self._bobber.locate()
            if not self._ok():
                return False
            for key in ('abi', 'class_name', 'assembly', 'instance_size', 'offsets'):
                if not isinstance(profile, dict) or profile.get(key) != validation[key]:
                    raise OSError('当前 Bobber 的 %s 与审核布局不符，请按 F2 重新校准' % key)
            self._memory_pid = pid
            if not self._check_memory_process():
                return False
            # locate 仅验证类型，尚无实例缓存。先发现已有对象，避免把旧浮标误当抛竿响应。
            if use_cache:
                self._bobber.refresh_instances(thorough=False)
            else:
                self._bobber.refresh_instances()
            if not self._ok() or not self._check_memory_process():
                return False
            self._memory_ready = True
            if isinstance(self._cache, dict):
                self._cache.update(pid=pid, state='ready',
                                   profile=bobber_memory.sanitize_profile(self._bobber.profile),
                                   known=self._bobber.known_instances(),
                                   detail='自动钓鱼已就绪')
            print('[钓鱼] 当前 PID %d 的 Bobber 布局与审核描述一致，每竿重新发现对象' % pid)
            return True
        except (OSError, ValueError, TypeError, KeyError, struct.error) as exc:
            self._memory_error(str(exc))
            return False

    def _before_cast(self):
        """抛竿前保留缓存对象身份；历史失效对象仅作为变化对照。"""
        self._selected = None
        self._memory_armed = False
        self._hit_count = 0
        try:
            if not self._check_memory_process():
                return None
            before = copy.deepcopy(list(self._bobber.read_instances()))
            if not self._ok() or not self._check_memory_process():
                return None
            return before
        except (OSError, ValueError, TypeError, KeyError, struct.error) as exc:
            return self._memory_error('抛竿前对象读取失败: %s' % exc)

    @staticmethod
    def _valid_instance(row):
        if not isinstance(row, dict) or not row.get('read_ok'):
            return False
        for key in ('address', 'vtable', 'native', 'owner'):
            pointer = row.get(key)
            if isinstance(pointer, bool) or not isinstance(pointer, int) \
                    or not 0x10000 <= pointer < 0x800000000000 or pointer % 8:
                return False
        return all(row.get(key) in (0, 1) for key in ('active', 'fish_on_hook', 'fish_escaped'))

    @staticmethod
    def _cast_response(row, previous):
        return bobber_memory.cast_response(row, previous)

    def _select_bobber(self, before):
        """本竿对象必须携带相对抛竿前的响应证据；owner_hint 只在响应候选中消歧。

        快速路径点读后若候选不唯一，改用全量扫描复核一次再判定；
        响应证据定义见 bobber_memory.cast_response（新地址需 active=1 且 owner 非 0）。
        """
        try:
            if not self._check_memory_process():
                return False
            previous = {row['address']: row for row in before if isinstance(row, dict)
                        and row.get('address') is not None}
            hint = self.fc['memory']['validation'].get('owner_hint') or {}
            hint_ok = isinstance(hint, dict) and hint.get('process_id') == self._memory_pid
            choices = []
            responding = []
            for thorough in (False, True):
                rows = self._bobber.refresh_instances(
                    before=copy.deepcopy(before), thorough=thorough)
                if not self._ok() or not self._check_memory_process():
                    return False
                valid = [row for row in rows if self._valid_instance(row)]
                responding = [row for row in valid
                              if self._cast_response(row, previous.get(row['address']))]
                if hint_ok:
                    # 联机时队友的浮标也会产生响应证据：已核验 owner 提示有效时
                    # 只在同 owner 的响应候选中选择，不任取外部对象。
                    choices = [row for row in responding if row['owner'] == hint.get('owner')]
                else:
                    choices = responding
                if len(choices) == 1:
                    break
                if hint_ok and responding and not choices:
                    print('[钓鱼] 响应对象 owner 与已核验提示不符，改全量扫描复核')
                else:
                    print('[钓鱼] 本竿响应对象 %d 个，改全量扫描复核' % len(choices))
            if len(choices) != 1:
                if hint_ok and responding and not choices:
                    raise OSError('本竿响应对象 owner 与已核验提示不符'
                                  '（多人局或鱼竿已更换）；请按 F2 重新校准')
                raise OSError('本竿可归属对象有 %d 个，必须唯一；请按 F2 核查，不能任取首个'
                              % len(choices))
            self._selected = copy.deepcopy(choices[0])
            self._memory_armed = self._selected['fish_on_hook'] == 0
            self._hit_count = 0
            print('[钓鱼] 已选本竿 Bobber %d（owner %d），后续仅点读此对象'
                  % (self._selected['address'], self._selected['owner']))
            return True
        except (OSError, ValueError, TypeError, KeyError, struct.error) as exc:
            self._memory_error(str(exc))
            return False

    def _mem_bite(self):
        """锁定本竿身份后点读；平静0布防，随后才接受上钩1。"""
        try:
            if not self._memory_ready or self._selected is None:
                raise OSError('本竿 Bobber 对象尚未就绪')
            if not self._check_memory_process():
                return None
            selected = self._selected
            rows = self._bobber.read_instances(addresses=[selected['address']])
            if not self._ok() or not self._check_memory_process():
                return None
            if len(rows) != 1 or not self._valid_instance(rows[0]):
                raise OSError('本竿对象读取失败或已销毁，停止操作')
            row = rows[0]
            if any(row[key] != selected[key] for key in ('address', 'vtable', 'native', 'owner')):
                raise OSError('本竿对象身份或 owner 已变化，停止操作')
            if row['fish_on_hook'] == 0:
                self._memory_armed = True
            return bool(self._memory_armed and row['fish_on_hook'] == 1)
        except (OSError, ValueError, TypeError, KeyError, struct.error) as exc:
            return self._memory_error(str(exc))

    def _bite_detected(self):
        hit = self._mem_bite()
        self._hit_count = self._hit_count + 1 if hit else 0
        need = max(1, int(self.fc['detect'].get('consecutive', 3)))
        return self._hit_count >= need
