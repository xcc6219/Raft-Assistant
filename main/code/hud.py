# -*- coding: utf-8 -*-
"""可选的状态悬浮窗（Tkinter，无边框、置顶、可拖动、不进任务栏）。

界面按用途分组：常用功能 / 钓鱼辅助 / 控制与退出；键位提示从配置动态生成。
无 tkinter 环境时自动降级为纯控制台输出，不影响其他功能。
"""
try:
    import tkinter as tk
    HAS_TK = True
except ImportError:
    HAS_TK = False

import winput

# 面板分组：（组标题, [(状态键, 显示名, 热键名), ...]）
# 热键名给 None 表示该行不标键（状态行）。
PANEL_SECTIONS = [
    ('功能', [
        ('e_tap', 'E 连点', 'e_tap'),
        ('fishing', '自动钓鱼', 'fishing'),
        ('clicker', '左键连点', 'clicker'),
    ]),
    ('钓鱼辅助', [
        ('preload', '内存预加载', None),
        ('calibration', '钓鱼定向校准', 'calibration'),
    ]),
]


def _key(cfg, name):
    vk = cfg.get('hotkeys', {}).get(name)
    try:
        return winput.key_name(vk)
    except Exception:
        return str(name)


def _hotkey_hint(cfg):
    return '定向校准：%s 试钓 · %s 平静 · %s 标记并收竿 · %s 停止\n' \
           '悬浮窗 %s · 退出=下方按钮' % (_key(cfg, 'fishing'), _key(cfg, 'calm'),
                                          _key(cfg, 'bite'), _key(cfg, 'stop'),
                                          _key(cfg, 'hud'))


class Hud(object):

    def __init__(self, cfg, state):
        self.available = False
        self.error = None
        self.root = None
        self.labels = {}
        # 点击「退出」按钮后置位，主循环读到即完全退出程序
        self.exit_requested = False
        if not HAS_TK:
            self.error = '当前 Python 未提供 tkinter'
            return
        try:
            self._build(cfg, state)
            self.available = True
        except tk.TclError as exc:
            self.error = str(exc)
            self.destroy()
        except Exception:
            self.destroy()
            raise

    def _build(self, cfg, state):
        hcfg = cfg.get('hud', {})
        self.root = tk.Tk()
        self.root.title('RAFT助手')
        self.root.overrideredirect(True)
        self.root.attributes('-topmost', True)
        try:
            self.root.attributes('-alpha', float(hcfg.get('opacity', 0.85)))
        except Exception:
            pass
        self.root.configure(bg='#0e1114')
        sw = self.root.winfo_screenwidth()
        self.root.geometry('+%d+%d' % (sw - 264, 40))
        title = tk.Label(self.root, text='状态面板', bg='#0e1114', fg='#7f8ea0',
                         font=('Microsoft YaHei UI', 9, 'bold'))
        title.pack(anchor='w', padx=10, pady=(8, 2))
        for section, items in PANEL_SECTIONS:
            header = tk.Label(self.root, text='— %s —' % section, bg='#0e1114',
                              fg='#3d4854', font=('Microsoft YaHei UI', 8))
            header.pack(anchor='w', padx=10, pady=(4, 0))
            for key, text, hotkey in items:
                prefix = '%s[%s]' % (text, _key(cfg, hotkey)) if hotkey else text
                lbl = tk.Label(self.root, text='%s  未启动' % prefix, bg='#0e1114',
                               fg='#556070', font=('Microsoft YaHei UI', 9),
                               wraplength=244, justify='left')
                lbl.pack(anchor='w', padx=14)
                self.labels[key] = (prefix, lbl)
        speed_hint = '（%s加速/%s减速）' % (_key(cfg, 'speed_up'), _key(cfg, 'speed_down'))
        self.speed_label = tk.Label(self.root, text='连点速度 1.0倍%s' % speed_hint,
                                    bg='#0e1114', fg='#5d6b7c',
                                    font=('Microsoft YaHei UI', 9))
        self.speed_label.pack(anchor='w', padx=10, pady=(6, 0))
        hint = tk.Label(self.root, text=_hotkey_hint(cfg), bg='#0e1114', fg='#5d6b7c',
                        font=('Microsoft YaHei UI', 8), wraplength=244, justify='left')
        hint.pack(anchor='w', padx=10, pady=(2, 4))
        # 退出按钮：鼠标点击即完全退出程序（不占用键盘，不与游戏按键冲突）
        btn = tk.Label(self.root, text='退 出', bg='#2a1512', fg='#e08a6a',
                       font=('Microsoft YaHei UI', 9, 'bold'), padx=14, pady=3,
                       cursor='hand2')
        btn.pack(anchor='w', padx=10, pady=(0, 8))
        btn.bind('<Button-1>', self._on_exit_click)
        self._drag = None
        title.bind('<Button-1>', self._start_drag)
        title.bind('<B1-Motion>', self._on_drag)

    def _on_exit_click(self, e=None):
        """退出按钮回调（Tk 主线程内执行）。"""
        self.exit_requested = True

    def _start_drag(self, e):
        self._drag = (e.x_root, e.y_root)

    def _on_drag(self, e):
        if not self._drag:
            return
        dx = e.x_root - self._drag[0]
        dy = e.y_root - self._drag[1]
        x = self.root.winfo_x() + dx
        y = self.root.winfo_y() + dy
        self.root.geometry('+%d+%d' % (x, y))
        self._drag = (e.x_root, e.y_root)

    def update(self, state):
        if not self.available or self.root is None:
            return
        for key, (text, lbl) in self.labels.items():
            st = state.get(key, {})
            fg = '#6fcf97' if st.get('active') else '#556070'
            lbl.config(text='%s  %s' % (text, st.get('detail', '未启动')), fg=fg)
        spd = state.get('speed', {}).get('detail', '1.0倍')
        self.speed_label.config(text='连点速度 %s' % spd)

    def toggle_visible(self):
        if not self.available or self.root is None:
            return
        if self.root.state() == 'withdrawn':
            self.root.deiconify()
        else:
            self.root.withdraw()

    def pump(self):
        """主循环中调用，刷新 Tk 事件。"""
        if self.available and self.root is not None:
            try:
                self.root.update_idletasks()
                self.root.update()
                return True
            except tk.TclError as exc:
                self.error = str(exc)
                self.available = False
        return False

    def window_status(self):
        if not self.available or self.root is None:
            return False, False
        try:
            return bool(self.root.winfo_exists()), bool(self.root.winfo_ismapped())
        except tk.TclError as exc:
            self.error = str(exc)
            self.available = False
            return False, False

    def destroy(self):
        if self.root is not None:
            try:
                self.root.destroy()
            except tk.TclError:
                pass
            self.root = None
        self.available = False
