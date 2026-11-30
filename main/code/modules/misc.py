# -*- coding: utf-8 -*-
"""通用辅助模块：左键连点。"""
import winput
from modules.base import BaseModule


class ClickerModule(BaseModule):
    """左键连点：在鼠标当前位置连续点击（烤架翻面、连续拾取等场景）。"""

    label = '左键连点'

    def __init__(self, cfg, human, state):
        super(ClickerModule, self).__init__('clicker', cfg, human, state)

    def tick(self):
        if not self._ok():
            return
        winput.click('left', down_secs=self.human.secs('key_down'))
        if not self._sleep(self.human.secs('click_interval')):
            return
        if not self.human.relax(self._sleep):
            return
        if self.human.maybe_double_tap():
            # 偶发双击，节奏更像真人手滑
            if not self._sleep(0.03):
                return
            winput.click('left', down_secs=self.human.secs('key_down'))
