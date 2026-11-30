# -*- coding: utf-8 -*-
"""E 连点：种地、机器投料共用同一个功能（两者都是"手持物品、对准目标、连按 E"）。

- 开启后持续连按 E（种植/浇水/收获、回收机逐单位投料同一动作），再按关闭；
- 节奏与左键连点共用同一套速度设置（F3/F4 实时调速）；
- 可选：开启时自动在快捷栏识别目标物品（e_tap.auto_select，需模板）；
- 可选：手持物品耗尽自动开背包补同种物品回原槽位（e_tap.refill，需数量地址+模板）；
- 可选：启动延迟（start_delay_ms，投料时给时间把准星对准机器，种地默认 0）。
"""
import time

import itemmatch
import refill
import winput
from modules.base import BaseModule


class ETapModule(BaseModule):

    label = 'E 连点'

    def __init__(self, cfg, human, state):
        super(ETapModule, self).__init__('e_tap', cfg, human, state)
        self.vk = winput.vk_from_name('E')
        self._matcher = itemmatch.ItemMatcher(cfg)
        self._refiller = refill.Refiller(cfg, human)
        self._last_refill_check = 0.0
        self._cur_slot = None        # 自动识别选中的槽位（补给补回此槽）
        self._delay_left = 0.0       # 启动延迟剩余秒数（对准目标用）

    def on_activate(self):
        self._cur_slot = None
        self._delay_left = float(self.cfg.get('e_tap', {}).get('start_delay_ms', 0)) / 1000.0
        self._auto_select_item()

    def _auto_select_item(self):
        """可选：开启时在快捷栏识别目标物品并选中（选中的槽位供补给补回）。"""
        a = self.cfg.get('e_tap', {}).get('auto_select', {})
        if not a.get('enabled') or not a.get('templates'):
            return
        slot, name = self._matcher.find_in_hotbar(
            a.get('templates', []), a.get('slots', [1, 2, 3, 4, 5, 6, 7, 8]),
            self.cfg.get('hotbar', {}),
            self.cfg.get('debug', {}).get('show_item_diffs', False))
        if slot is not None:
            self._cur_slot = int(slot)
            winput.tap(winput.vk_from_name(str(slot)))
            if not self._sleep(self.human.secs('slot_settle')):
                return
            self._set_state(True, '已选槽%d(%s)' % (slot, name))
        else:
            fb = a.get('fallback', 'none')
            if fb == 'slot':
                self._cur_slot = int(a.get('fallback_slot', 2))
                winput.tap(winput.vk_from_name(str(a.get('fallback_slot', 2))))
                if not self._sleep(self.human.secs('slot_settle')):
                    return
            # none：保持手持不变，不做判断

    def tick(self):
        # 启动延迟：给时间把准星对准目标（投料场景；种地默认 0 秒无需等待）
        if self._delay_left > 0:
            self._set_state(True, '对准目标，%.0f 秒后开始连按 E' % self._delay_left)
            step = min(0.5, self._delay_left)
            if not self._sleep(step):
                return
            self._delay_left -= step
            return
        # 手持物品耗尽检测（只读内存）：耗尽自动开背包补同种物品回原槽位
        now = time.time()
        if now - self._last_refill_check > 2.5:
            self._last_refill_check = now
            if self._refiller.check_and_refill(
                    self, self.cfg.get('e_tap', {}).get('refill', {})):
                return
        winput.tap(self.vk, down_secs=self.human.secs('key_down'))
        if not self._sleep(self.human.secs('tap_interval')):
            return
        if not self.human.relax(self._sleep):
            return
        if self.human.maybe_double_tap():
            # 偶发双击，更像真人手滑
            if not self._sleep(0.03):
                return
            winput.tap(self.vk, down_secs=self.human.secs('key_down'))
