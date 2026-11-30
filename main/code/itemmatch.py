# -*- coding: utf-8 -*-
"""物品识别：在快捷栏/背包中查找所需工具（整槽位模板比对，零依赖）。

模板 = 装有该物品的快捷栏槽位截图（用校准工具生成：
    python debug_coords.py --slot 2 --out items/rod.bmp
即把 2 号槽位（或任意放了目标物品的槽位）的整格图像存为模板）。

识别原理：对目标槽位抓图，与模板求平均绝对差异（RGB 三通道），小于阈值即命中。
识别前先用亮度方差快速跳过空槽。快捷栏与背包格子尺寸不同时自动最近邻缩放模板。
"""
import os

import config
import screen


class ItemMatcher(object):

    def __init__(self, cfg):
        self.cfg = cfg
        self._cache = {}       # 绝对路径 -> (buf, w, h) 或 None
        self._warned = set()   # 已提示过的路径
        self._pos_cache = {}   # (file, rect) -> (cx, cy)：面板搜索位置记忆

    # ---------------- 模板 ----------------

    def load_template(self, path):
        p = path
        if not os.path.isabs(p):
            p = os.path.join(config.project_root(), p)
        if p in self._cache:
            return self._cache[p]
        if not os.path.isfile(p):
            if p not in self._warned:
                print('[识别] 模板不存在（跳过）: %s（用校准工具 --slot 模式抓取）' % p)
                self._warned.add(p)
            self._cache[p] = None
            return None
        try:
            buf, w, h = screen.load_bmp(p)
            self._cache[p] = (buf, w, h)
            return buf, w, h
        except Exception as e:
            if p not in self._warned:
                print('[识别] 模板读取失败 %s: %s' % (p, e))
                self._warned.add(p)
            self._cache[p] = None
            return None

    # ---------------- 槽位几何 ----------------

    def slot_region(self, slot, geo):
        """快捷栏槽位区域（游戏窗口内相对坐标，随窗口移动/缩放自动适应）。

        geo 来自配置 hotbar 段；slot_width/slot_gap/bar_y_offset 支持
        0~1（或 -1~0）小数=按窗口宽/高比例，整数=像素。
        """
        _, _, ww, wh = screen.game_rect(self.cfg)

        cx = geo.get('bar_center_x', 0.5)
        if isinstance(cx, float) and 0 < cx < 1:
            cx = ww * cx
        slot_w = screen.resolve_coord(geo.get('slot_width', 0.0292), ww)
        gap = screen.resolve_coord(geo.get('slot_gap', 0.0031), ww)
        if slot_w <= 0:
            raise ValueError('快捷栏槽宽必须为正数')
        cx = cx + (slot - 4.5) * (slot_w + gap)
        cy = wh + screen.resolve_coord(geo.get('bar_y_offset', -0.0389), wh)
        half = max(6, slot_w // 2)
        return int(cx - half), int(cy - half), slot_w, slot_w

    # ---------------- 匹配 ----------------

    def _diff_match(self, tpl, tw, th, region, rw, rh, thr, step=1):
        """模板与区域比对（自动缩放对齐），返回 (命中?, 差异值)。"""
        if (tw, th) != (rw, rh):
            tpl, tw, th = screen.resize_nn(tpl, tw, th, rw, rh)
        diff = screen.mean_abs_diff(region, tpl, rw, rh, step=step)
        return diff < thr, diff

    def find_in_hotbar(self, templates, slots, geo, debug=False):
        """按模板优先级扫描快捷栏。templates: [{'file','threshold','name'}]。
        返回 (槽位号, 名称) 或 (None, None)。"""
        if not templates:
            return None, None
        empty_max = int(geo.get('empty_variance_max', 220))
        for t in templates:
            tpl = self.load_template(t.get('file', ''))
            if tpl is None:
                continue
            tbuf, tw, th = tpl
            thr = float(t.get('threshold', 18.0))
            name = t.get('name', t.get('file', '?'))
            for slot in slots:
                try:
                    x, y, w, h = self.slot_region(slot, geo)
                    buf, ww, hh = screen.grab_game_rel(x, y, w, h, self.cfg)
                except OSError:
                    continue
                # 空槽快速跳过
                _, _, _, _, var, _ = screen.region_stats(buf, ww, hh, step=1)
                if var < empty_max:
                    if debug:
                        print('[识别] 槽%d 为空（方差%d）' % (slot, var))
                    continue
                hit, diff = self._diff_match(tbuf, tw, th, buf, ww, hh, thr, step=1)
                if debug:
                    print('[识别] 槽%d vs %s 差异 %.1f（阈值 %.1f）%s'
                          % (slot, name, diff, thr, '命中' if hit else ''))
                if hit:
                    return int(slot), name
        return None, None

    def find_in_backpack(self, t, grid, debug=False):
        """背包已打开时扫描网格。t: 单个模板配置；grid: 背包网格几何。
        返回 (col, row) 或 None。"""
        tpl = self.load_template(t.get('file', ''))
        if tpl is None:
            return None
        tbuf, tw, th = tpl
        _, _, ww, wh = screen.game_rect(self.cfg)

        gx = screen.resolve_coord(grid.get('x', 0.30), ww)
        gy = screen.resolve_coord(grid.get('y', 0.28), wh)
        cell = screen.resolve_coord(grid.get('cell', 0.056), ww)
        gap = screen.resolve_coord(grid.get('gap', 0.006), ww)
        cols = int(grid.get('cols', 5))
        rows = int(grid.get('rows', 4))
        thr = float(t.get('threshold', 18.0))
        empty_max = int(grid.get('empty_variance_max', 220))
        name = t.get('name', t.get('file', '?'))
        for row in range(rows):
            for col in range(cols):
                x = gx + col * (cell + gap)
                y = gy + row * (cell + gap)
                try:
                    buf, w, h = screen.grab_game_rel(x, y, cell, cell, self.cfg)
                except OSError:
                    continue
                _, _, _, _, var, _ = screen.region_stats(buf, w, h, step=2)
                if var < empty_max:
                    continue
                hit, diff = self._diff_match(tbuf, tw, th, buf, w, h, thr, step=2)
                if debug:
                    print('[识别] 背包(%d,%d) vs %s 差异 %.1f（阈值 %.1f）%s'
                          % (col, row, name, diff, thr, '命中' if hit else ''))
                if hit:
                    return col, row
        return None

    def find_in_region(self, t, rect, step=4):
        """在屏幕矩形内滑窗搜索模板（鱼饵面板扫描等），返回 (中心x, 中心y) 或 None。

        t: 模板配置 {'file','threshold','name','size'}；size 为面板图标的
        期望边长（模板与面板尺寸不同时自动最近邻缩放）。
        找到后记忆位置：下次先验证记忆位置仍匹配（快），失败才重新全扫。
        """
        file = t.get('file', '')
        tpl = self.load_template(file)
        if tpl is None:
            return None
        tbuf, tw, th = tpl
        size = int(t.get('size', tw))
        if size > 0 and (tw, th) != (size, size):
            tbuf, tw, th = screen.resize_nn(tbuf, tw, th, size, size)
        x, y, w, h = [int(v) for v in rect]
        if tw > w or th > h:
            return None
        thr = float(t.get('threshold', 18.0))
        key = (file, x, y, w, h)
        cached = self._pos_cache.get(key)
        if cached is not None:
            cx, cy = cached
            px, py = cx - tw // 2, cy - th // 2
            try:
                buf, bw, bh = screen.grab_game_rel(px, py, tw, th, self.cfg)
                if screen.mean_abs_diff(buf, tbuf, tw, th, step=1) < thr:
                    return cached
            except OSError:
                pass
        try:
            buf, bw, bh = screen.grab_game_rel(x, y, w, h, self.cfg)
        except OSError:
            return None
        best = None
        bpx = bpy = 0
        for py in range(0, bh - th + 1, step):
            for px in range(0, bw - tw + 1, step):
                d = screen.sub_abs_diff(buf, bw, bh, px, py, tbuf, tw, th, s=2)
                if best is None or d < best:
                    best = d
                    bpx, bpy = px, py
        if best is not None and best < thr:
            pos = (x + bpx + tw // 2, y + bpy + th // 2)
            self._pos_cache[key] = pos
            return pos
        return None

    def backpack_cell_center(self, col, row, grid):
        """背包格子中心点（游戏窗口内相对坐标，拖拽用）。"""
        _, _, ww, wh = screen.game_rect(self.cfg)

        cell = screen.resolve_coord(grid.get('cell', 0.056), ww)
        gap = screen.resolve_coord(grid.get('gap', 0.006), ww)
        gx = screen.resolve_coord(grid.get('x', 0.30), ww)
        gy = screen.resolve_coord(grid.get('y', 0.28), wh)
        return gx + col * (cell + gap) + cell // 2, gy + row * (cell + gap) + cell // 2
