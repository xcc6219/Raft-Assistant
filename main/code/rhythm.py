# -*- coding: utf-8 -*-
"""人性化时序：随机间隔、微停顿、偶发重复操作，让自动操作的节奏接近真人。"""
import random
import threading
import time


class Humanizer(object):
    """所有时间参数来自配置 humanize 段，均可用配置文件调整。"""

    def __init__(self, cfg):
        h = cfg.get('humanize', {})
        self._ranges = {
            # 种地/连点类：两次动作之间的间隔
            'tap_interval': h.get('tap_interval_ms', [220, 420]),
            # 键盘按下持续时间
            'key_down': h.get('key_down_ms', [30, 90]),
            # 点击类：两次点击之间的间隔
            'click_interval': h.get('click_interval_ms', [160, 320]),
            # 偶发微停顿（模拟走神/看手机）
            'pause': h.get('pause_ms', [400, 1400]),
            # 周期性长休息时长
            'break_duration': h.get('break_duration_ms', [3000, 10000]),
            # 鼠标分段移动每步间隔
            'move_step_delay': h.get('move_step_delay_ms', [12, 28]),
            # 钓鱼：咬钩后起竿延迟（反应时间）
            'fishing_hook_delay': h.get('fishing_hook_delay_ms', [80, 260]),
            # 钓鱼：收竿/重抛之间的等待
            'fishing_recast': h.get('fishing_recast_delay_ms', [1500, 3000]),
            # 机器投料：两步之间的等待
            'machine_step': h.get('machine_step_ms', [350, 800]),
            # 切换物品栏槽位后的稳定时间
            'slot_settle': h.get('slot_settle_ms', [250, 450]),
        }
        self.pause_chance = float(h.get('pause_chance', 0.08))
        self.double_tap_chance = float(h.get('double_tap_chance', 0.03))
        self.move_steps_range = tuple(h.get('move_steps', [2, 4]))
        # 周期性长休息：模拟真人隔几分钟就停手歇一歇（防检测经验：社区工具
        # ServerError-500 的 AHK 脚本即采用"随机间隔 + 每 5 分钟大延时"）
        self.break_every = h.get('break_every_sec', [180, 480])
        self._next_break = time.monotonic() + random.uniform(float(self.break_every[0]),
                                                             float(self.break_every[1]))
        self._break_lock = threading.Lock()
        # 运行中可调的速度档位（F3 加速 / F4 减速）：只作用于"节奏类"间隔，
        # 钓鱼咬钩/收线时序、按键按下时长、微停顿与长休息不随速度变化
        self.speed = 1.0
        self.speed_levels = [0.5, 0.75, 1.0, 1.5, 2.0, 3.0]

    def ms(self, name, default=(100, 200)):
        """返回某类间隔的随机毫秒数（float，范围含小数）。"""
        lo, hi = self._ranges.get(name, tuple(default))
        return random.uniform(float(lo), float(hi))


    _SPEED_SCALED = ('tap_interval', 'click_interval', 'machine_step')

    def secs(self, name, default=(0.1, 0.2)):
        """间隔（秒）。节奏类间隔受速度档位缩放，其余不受影响。"""
        s = self.ms(name, default) / 1000.0
        if name in self._SPEED_SCALED:
            s /= self.speed
        return s

    def cycle_speed(self, direction):
        """速度档位切换（+1 加速 / -1 减速），返回新档位。"""
        if direction > 0:
            for lv in self.speed_levels:
                if lv > self.speed:
                    self.speed = lv
                    break
            else:
                self.speed = self.speed_levels[-1]
        else:
            for lv in reversed(self.speed_levels):
                if lv < self.speed:
                    self.speed = lv
                    break
            else:
                self.speed = self.speed_levels[0]
        return self.speed

    def maybe_pause(self, wait=None):
        """按配置概率偶发微停顿。"""
        if random.random() < self.pause_chance:
            secs = self.ms('pause') / 1000.0
            if wait is not None:
                return wait(secs)
            time.sleep(secs)
        return True

    def maybe_double_tap(self):
        """按配置概率返回 True，调用方可模拟手滑双击。"""
        return random.random() < self.double_tap_chance

    def periodic_break(self, wait=None):
        """每隔几分钟（随机）休息几秒，模拟真人挂机节奏。返回 True 表示刚休息过。"""
        with self._break_lock:
            if time.monotonic() < self._next_break:
                return False
            dur = self.ms('break_duration') / 1000.0
            self._next_break = time.monotonic() + dur + random.uniform(
                float(self.break_every[0]), float(self.break_every[1]))
        if wait is not None:
            return wait(dur)
        time.sleep(dur)
        return True

    def relax(self, wait=None):
        """动作间隙的人性化组合：偶发微停顿 + 周期性长休息。"""
        if not self.maybe_pause(wait):
            return False
        self.periodic_break(wait)
        return wait(0) if wait is not None else True

    def move_steps(self):
        lo, hi = self.move_steps_range
        return random.randint(int(lo), int(hi))
