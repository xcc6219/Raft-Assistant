# -*- coding: utf-8 -*-
"""后台预加载：Raft 进程一出现就定位 Bobber 布局并发现对象，缩短 F7 到首竿的等待。

只读内存、不发送任何输入；结果写入与 FishingModule 共享的缓存 dict：
    {'pid': int|None, 'state': 'idle'|'working'|'ready'|'error',
     'profile': dict|None, 'known': [row, ...], 'detail': str}
游戏重启（PID 变化）后自动重新定位；工具退出时经 cancel 事件立即中止扫描。
"""
import threading
import time

import bobber_memory
import memory
import winput

POLL_SECONDS = 2.0
RETRY_SECONDS = 5.0


class BobberPreloader(object):
    def __init__(self, cfg, cache, state=None):
        self.cfg = cfg
        self.cache = cache
        self.state = state  # 共享状态 dict（悬浮窗显示 preload 行；可选）
        self._cancel = threading.Event()
        self._thread = threading.Thread(target=self._run, name='Bobber预加载')
        self._thread.daemon = True
        self._reader = None
        self._last_progress = 0.0

    def start(self):
        self._thread.start()

    def _set_state(self, detail, active=False):
        if self.state is not None:
            self.state['preload'] = {'active': bool(active), 'detail': str(detail)}

    def cancel_and_join(self, timeout=2.0):
        self._cancel.set()
        if self._reader is not None:
            try:
                self._reader.close()
            except Exception:
                pass
        self._thread.join(timeout)

    def _names(self):
        names = self.cfg.get('fishing', {}).get('memory', {}).get('process_names') or \
            self.cfg.get('game_window', {}).get('process_names', ['Raft'])
        return list(names)

    def _fishing_key(self):
        """自动钓鱼键的显示名（日志/悬浮窗提示用，跟随配置）。"""
        try:
            vk = (self.cfg.get('hotkeys') or {}).get('fishing')
            return winput.key_name(vk) if vk is not None else 'F8'
        except Exception:
            return 'F8'

    def _progress(self, detail):
        if self._cancel.is_set():
            return
        # 扫描进度每 1 秒打一次，阶段开始/结束/失败总是打印，控制日志量。
        now = time.monotonic()
        keep = now - self._last_progress >= 1.0 or \
            any(marker in detail for marker in ('准备', '完成', '失败', '就绪', '取消'))
        if keep:
            self._last_progress = now
            print('[预加载] %s' % detail)

    def _find(self):
        try:
            return memory.find_process_id(self._names())
        except Exception:
            return None

    def _run(self):
        while not self._cancel.is_set():
            pid = self._find()
            if pid is None:
                self.cache.update(pid=None, state='idle', profile=None, known=[],
                                  detail='等待 Raft 进程')
                self._set_state('等待 Raft 进程')
                self._cancel.wait(POLL_SECONDS)
                continue
            if self.cache.get('pid') == pid and self.cache.get('state') == 'ready':
                self._cancel.wait(POLL_SECONDS)
                continue
            try:
                # 开工前再核对一次：钓鱼模块可能刚把 ready 写进缓存，避免把它覆盖掉
                if self.cache.get('pid') == pid and self.cache.get('state') == 'ready':
                    self._cancel.wait(POLL_SECONDS)
                    continue
                self.cache.update(pid=pid, state='working', profile=None, known=[],
                                  detail='定位 Bobber 布局中')
                self._set_state('定位 Bobber 布局中…')
                reader = bobber_memory.BobberReader(
                    pid, cancel=self._cancel.is_set, progress=self._progress)
                self._reader = reader
                try:
                    profile = reader.locate()
                    rows = reader.refresh_instances()
                    known = reader.known_instances()
                    self.cache.update(pid=pid, state='ready',
                                      profile=bobber_memory.sanitize_profile(profile),
                                      known=known, detail='预加载就绪')
                    self._set_state('已就绪（%s 可立即抛竿）' % self._fishing_key(),
                                    active=True)
                    print('[预加载] Bobber 布局与对象已就绪（PID %d，%d 个有效对象），'
                          '按 %s 可立即抛竿' % (pid, len(known), self._fishing_key()))
                finally:
                    try:
                        reader.close()
                    except Exception:
                        pass
                    self._reader = None
                # 就绪后只等进程退出或缓存被换，期间不重复扫描。
                while not self._cancel.is_set():
                    if self._find() != pid:
                        break
                    self._cancel.wait(POLL_SECONDS)
                if not self._cancel.is_set():
                    self.cache.update(pid=None, state='idle', profile=None, known=[],
                                      detail='游戏已退出')
                    self._set_state('等待 Raft 进程')
                    print('[预加载] 游戏进程已退出，等待重新启动')
            except Exception as exc:
                if not self._cancel.is_set():
                    self.cache.update(pid=pid, state='error', profile=None, known=[],
                                      detail=str(exc))
                    self._set_state('定位失败（游戏重启后重试）')
                    print('[预加载] 定位失败: %s；游戏重启后自动重试' % exc)
                    self._cancel.wait(RETRY_SECONDS)
