# -*- coding: utf-8 -*-
"""功能模块基类：热键启停 + 可中断后台线程。"""
import threading
import traceback

import winput


class BaseModule(threading.Thread):
    """所有功能模块的基类。

    - active: 热键切换的启用状态；
    - stop: 程序退出置位后线程结束；F5 取消当次激活，可再次开启；
    - state: 共享状态字典（供 HUD 悬浮窗显示），键为模块名。
    """

    label = '未命名'

    def __init__(self, name, cfg, human, state):
        super(BaseModule, self).__init__(name=name)
        self.daemon = True
        self.name_key = name
        self.cfg = cfg
        self.human = human
        self.state = state
        self.active = threading.Event()
        self.stop = threading.Event()
        self._lifecycle_lock = threading.RLock()
        self._wake = threading.Event()
        self._session = threading.Event()
        self._session.set()
        self._context = threading.local()
        self._set_state(False, '未启动')

    def _set_state(self, active, detail):
        with self._lifecycle_lock:
            token = getattr(self._context, 'token', None)
            if token is not None and (token is not self._session or token.is_set()):
                return  # 已取消的一轮不能覆盖新一轮或停止状态
            self.state[self.name_key] = {'active': bool(active), 'detail': str(detail)}

    def toggle(self):
        if self.active.is_set():
            self.deactivate()
        else:
            self.activate()

    def activate(self):
        with self._lifecycle_lock:
            if self.active.is_set() or self.stop.is_set():
                return
            self._session = threading.Event()
            self.active.set()
            self.state[self.name_key] = {'active': True, 'detail': '启动中'}
            self._wake.set()

    def deactivate(self):
        with self._lifecycle_lock:
            token = getattr(self._context, 'token', None)
            if token is not None and token is not self._session:
                return  # 旧工作轮次不能关闭用户刚重新开启的功能。
            if not self.active.is_set():
                return
            self.active.clear()
            self._session.set()
            try:
                self.on_deactivate()
            except Exception as cleanup_error:
                print('[%s] 停止清理异常: %s' % (self.name_key, cleanup_error))
            finally:
                winput.release_owned(self._session)
                self.state[self.name_key] = {'active': False, 'detail': '已停止'}

    def shutdown(self):
        self.stop.set()
        self.deactivate()
        self._wake.set()
        if self.ident is not None:
            self.join(timeout=2.0)

    def on_activate(self):
        pass

    def on_deactivate(self):
        pass

    def _ok(self):
        """本次激活仍有效；重新开启不会让已取消的旧流程复活。"""
        token = getattr(self._context, 'token', self._session)
        return (token is self._session and not token.is_set()
                and self.active.is_set() and not self.stop.is_set())

    def _sleep(self, secs):
        """等待本轮取消事件，停用时立即唤醒。"""
        token = getattr(self._context, 'token', self._session)
        if not self._ok():
            return False
        return not token.wait(max(0.0, float(secs))) and self._ok()

    def _fail_session(self, token, detail):
        with self._lifecycle_lock:
            if token is not self._session or token.is_set():
                return
            self.active.clear()
            token.set()
            try:
                self.on_deactivate()
            except Exception as cleanup_error:
                print('[%s] 停止清理异常: %s' % (self.name_key, cleanup_error))
            winput.release_owned(token)
            self.state[self.name_key] = {'active': False, 'detail': detail}

    def run(self):
        initialized = None
        while not self.stop.is_set():
            if self.active.is_set():
                token = self._session
                self._context.token = token
                winput.set_thread_guard(self._ok, token)
                try:
                    if not self._ok():
                        continue
                    if initialized is not token:
                        initialized = token
                        self._set_state(True, '运行中')
                        # 初始化也在工作线程执行，不阻塞热键轮询与 F5。
                        self.on_activate()
                    if self._ok():
                        self.tick()
                except winput.InputCancelled:
                    self._fail_session(token, '输入已暂停，请回到游戏后重新开启')
                except Exception as e:
                    self._fail_session(token, '出错: %s' % e)
                    try:
                        print('[%s] 模块异常，已自动停止: %s\n'
                              '  若游戏以管理员权限运行，工具也需以管理员运行。'
                              % (self.name_key, e))
                        traceback.print_exc()
                    except Exception:
                        pass
                finally:
                    winput.set_thread_guard(None)
                    self._context.token = None
            else:
                self._wake.wait(0.05)
                self._wake.clear()

    def tick(self):
        """子类实现单次动作（每次动作自带节奏与人性化间隔）。"""
        pass
