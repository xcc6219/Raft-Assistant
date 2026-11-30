# -*- coding: utf-8 -*-
"""快捷栏补给：手持物品耗尽后自动开背包补同种物品（只读内存判断 + 键鼠模拟）。

依赖：
- hotbar_memory 配置：快捷栏选中格的物品数量地址（--tool memscan 寻找）；
- 各模块 refill 配置：目标物品的图标模板（items/*.bmp，校准工具抓取）与背包网格。
流程：数量读为 0 → 打开背包 → 网格搜索同种物品 → 拖到指定快捷栏槽 → 关闭 →
重新选中该槽 → 继续干活。全程只读内存 + 键鼠模拟，不修改游戏数据。
"""
import random
import time

import itemmatch
import memory
import screen
import winput


class Refiller(object):

    def __init__(self, cfg, human):
        self.cfg = cfg
        self.human = human
        self._matcher = itemmatch.ItemMatcher(cfg)
        self._reader = None
        self._warned = False
        self._last_refill = 0.0
        self._missed = False
        self._relocated = 0
        self._tried_reloc = False
        self._cfg_warned = False   # "未配置数量地址"的一次性提示

    def _open(self, hm):
        """确保 reader 指向当前游戏进程（游戏重启后自动重建句柄与重定位状态）。"""
        pid = memory.find_process_id(hm.get('process_names', ['Raft']))
        if pid is None:
            return False
        if self._reader is not None and self._reader.pid == pid:
            return True
        if self._reader is not None:
            self._reader.close()
        self._reader = memory.MemReader(pid)
        if not self._reader.open():
            return False
        self._relocated = 0       # 新进程 = 新地址空间
        self._tried_reloc = False
        return True

    def count_now(self):
        """读取快捷栏选中格的物品数量；不可用返回 None。"""
        hm = self.cfg.get('hotbar_memory', {})
        sig = (hm.get('signature') or {}).get('hex')
        if not hm.get('enabled') or (not hm.get('address') and not sig):
            return None
        try:
            if not self._open(hm):
                if not self._warned:
                    self._warned = True
                    print('[补给] 内存检测启用但无法打开游戏进程（权限不一致或游戏未启动）')
                return None
            addr = self._relocated or int(hm.get('address') or 0) or 0
            val = self._reader.read_value(addr, hm.get('type', 'int32')) if addr else None
            if val is None and sig:
                # 读失败：游戏可能刚重启——重新探测进程后按签名重定位一次
                self._open(hm)
                if not self._tried_reloc:
                    self._tried_reloc = True
                    addr = self._relocate(hm, sig)
                    val = self._reader.read_value(addr, hm.get('type', 'int32')) if addr else None
            return val
        except Exception as e:
            if not self._warned:
                self._warned = True
                print('[补给] 内存读取异常 %s' % e)
            return None

    def _relocate(self, hm, sig_hex):
        """签名重定位：配置地址失效/未填时按附近字节签名重新找数量地址（只读）。"""
        hexs = str(sig_hex).replace(' ', '')
        try:
            pattern = bytes.fromhex(hexs)
        except ValueError:
            print('[补给] 签名 hex 无效，忽略: %s' % hexs[:40])
            return 0
        print('[补给] 正在按签名重新定位数量地址（首次约几秒）…')
        try:
            hits = memory.scan_pattern(self._reader.pid, pattern, limit=8)
        except OSError as e:
            print('[补给] 签名扫描失败: %s' % e)
            return 0
        if len(hits) != 1:
            print('[补给] 签名命中 %d 处（需唯一），放弃自动定位' % len(hits))
            return 0
        addr = hits[0] + int((hm.get('signature') or {}).get('value_offset', 0) or 0)
        print('[补给] 签名重定位成功：数量地址 = %d' % addr)
        self._relocated = addr
        return addr

    def check_and_refill(self, module, rcfg):
        """物品耗尽（数量 <= 0）时自动补货。返回 True=本次执行了补货动作。"""
        if not rcfg.get('enabled'):
            return False
        tpl = rcfg.get('template') or {}
        if not tpl.get('file'):
            if not self._missed:
                self._missed = True
                print('[补给] refill 已启用但未配 template（物品图标模板），跳过')
            return False
        n = self.count_now()
        if n is None:
            # 未配置数量地址（hotbar_memory）时明确告知，而不是静默跳过
            if not self._cfg_warned:
                self._cfg_warned = True
                print('[补给] 自动补给暂不可用：还没有手持物品数量的内存地址。'
                      '可用 --tool memscan 按物品使用前后的数量筛选并独立验证地址；'
                      '找到后填进 hotbar_memory.address 并 enabled=true 即可。')
            return False
        if n > 0:
            return False
        now = time.time()
        if now - self._last_refill < float(rcfg.get('min_gap_sec', 8)):
            return False
        self._last_refill = now
        module._set_state(True, '物品耗尽，从背包补给')
        print('[补给] 手持物品耗尽（数量 %s），打开背包找 %s'
              % (n, tpl.get('name', tpl.get('file'))))
        bp = rcfg.get('backpack', {})
        # 补回模块当前使用的槽位（自己选/自动识别的槽），没记录时用配置值
        slot = int(getattr(module, '_cur_slot', None) or bp.get('drag_to_slot', 2))
        try:
            winput.tap(winput.vk_from_name(bp.get('open_key', 'TAB')))
            time.sleep(random.uniform(0.7, 1.0))
            cell = self._matcher.find_in_backpack(
                tpl, bp.get('grid', {}),
                self.cfg.get('debug', {}).get('show_item_diffs', False))
            if cell is not None:
                col, row = cell
                print('[补给] 背包(%d,%d)找到 %s，拖到槽 %d'
                      % (col, row, tpl.get('name', ''), slot))
                self._drag(col, row, bp, slot)
            else:
                print('[补给] 背包未找到 %s，放弃补货（检查模板与背包网格校准）'
                      % tpl.get('name', tpl.get('file')))
        finally:
            winput.tap(winput.vk_from_name(bp.get('close_key', 'ESC')))
            time.sleep(random.uniform(0.3, 0.6))
            winput.tap(winput.vk_from_name(str(slot)))
            time.sleep(random.uniform(0.3, 0.5))
        module._set_state(True, '已补给，继续')
        return True

    def _drag(self, col, row, bp, slot):
        grid = bp.get('grid', {})
        sx, sy = self._matcher.backpack_cell_center(col, row, grid)
        tx, ty, tw, th = self._matcher.slot_region(slot, self.cfg.get('hotbar', {}))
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
