# -*- coding: utf-8 -*-
"""主程序中的统一钓鱼校准：单线程采样与试钓，停止后不再发送输入。"""
import threading
import time

import config
import memory
import memory_calibration
import winput

_SYNC_SECONDS = 1.0


class CalibrationController(object):
    def __init__(self, cfg, human, state, foreground_check, config_path=None):
        self.cfg = cfg
        self.human = human
        self.state = state
        self.foreground_check = foreground_check
        self._config_path = config_path  # --config 自定义路径时，自动批准读写必须用它
        # 提示语用的键位显示名（从配置动态生成，改键后提示跟着变）
        hotkeys = self.cfg.get('hotkeys') or {}
        fallbacks = {'stop': 'F1', 'calibration': 'F2', 'fishing': 'F8',
                     'calm': 'F9', 'bite': 'F10', 'hud': 'F11'}
        self._keys = {}
        for name, fallback in fallbacks.items():
            vk = hotkeys.get(name)
            self._keys[name] = winput.key_name(vk) if vk is not None else fallback
        self._cancel = threading.Event()
        self._closed = threading.Event()
        self._condition = threading.Condition(threading.RLock())
        self._owner = object()
        self._session = None
        self._busy = True
        self._task = None
        self._trial_out = False
        self._hooked = False
        self._next_trial_at = 0.0
        self._terminal = None
        self._auto_applied = False
        self._publish('正在准备校准，请稍候')
        self._worker = threading.Thread(target=self._run, name='钓鱼校准')
        self._worker.daemon = True
        self._worker.start()

    @property
    def closed(self):
        return self._closed.is_set()

    @property
    def busy(self):
        with self._condition:
            return self._busy

    def _publish(self, detail):
        with self._condition:
            if not self._cancel.is_set():
                self.state['calibration'] = {'active': True, 'detail': detail}

    def _foreground(self):
        try:
            return bool(self.foreground_check())
        except Exception:
            return False

    def _allowed(self):
        return not self._cancel.is_set() and self._foreground()

    def _stop(self, detail):
        with self._condition:
            if self._terminal is None:
                self._terminal = detail
                self.state['calibration'] = {'active': False, 'detail': detail}
            self._cancel.set()
            self._task = None
            self._condition.notify_all()
        session = self._session
        if session is not None:
            try:
                session.request_stop(self._terminal)
            except Exception as exc:
                print('[校准] 请求停止失败: %s' % exc)
        winput.release_owned(self._owner)

    def close(self, wait=False):
        """立即取消输入和分块读取；资源关闭由校准线程完成。"""
        self._stop('校准已停止，%s 可重新开启' % self._keys['calibration'])
        if wait:
            self._closed.wait(0.5)

    def _wait(self, seconds):
        deadline = time.monotonic() + max(0.0, float(seconds))
        while not self._cancel.is_set():
            if not self._foreground():
                self._stop('游戏失去焦点，校准已停止；回到游戏后按 %s 重开' % self._keys['calibration'])
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            self._cancel.wait(min(remaining, 0.02))
        return False

    def _submit(self, task):
        with self._condition:
            if self._cancel.is_set():
                print('[校准] 本轮已停止，请按 %s 确认退出校准模式，再按 %s 可重新校准。'
                     % (self._keys['calibration'], self._keys['calibration']))
                return False
            if self._busy or self._session is None:
                print('[校准] 尚未就绪或正在采样，本次按键未执行，请等完成提示。')
                return False
            if task == 'trial' and self._trial_out:
                print('[校准] 本竿正在等待咬钩，请按 %s 标记；%s 可停止。'
                     % (self._keys['bite'], self._keys['stop']))
                return False
            if not self._foreground():
                self._publish('请先回到游戏前台，再按 %s 试钓或 %s/%s 标记'
                             % (self._keys['fishing'], self._keys['calm'],
                                self._keys['bite']))
                return False
            self._busy = True
            self._task = task
            self._condition.notify_all()
            return True

    def trial(self):
        return self._submit('trial')

    def capture(self, label):
        if label not in ('calm', 'bite'):
            raise ValueError('未知校准标签: %s' % label)
        return self._submit(label)

    def _on_captured(self, label, read_seconds):
        """先完成咬钩内存读取，再立即收竿，随后由采样器分析候选。"""
        if self._cancel.is_set():
            return
        if label == 'bite' and self._trial_out:
            if not self._allowed():
                self._stop('游戏失去焦点，已停止校准，未向其他窗口收竿')
                return
            winput.click('left', down_secs=self.human.secs('key_down'))
            self._trial_out = False
            self._hooked = True
            wait_ms = self.cfg.get('fishing', {}).get('after_hook', {}).get('wait_ms', [2500, 4000])
            self._next_trial_at = time.monotonic() + max(0.0, float(wait_ms[0])) / 1000.0
            self._publish('已收竿；正在分析本次候选（读取 %.2f 秒）' % read_seconds)
            print('[校准] 咬钩内存读取完成，已立即收竿；开始分析候选。')

    def _summary(self):
        return '%d 轮，正样本 %d 轮，对象 %d 个，owner 候选 %d 个' % (
            self._session.round_count, self._session.valid_round_count,
            self._session.observed_object_count, self._session.candidate_count)

    def _maybe_auto_apply(self):
        """六轮证据齐备时：仅当磁盘上已批准的布局与新证据完全一致才自动更新 validation。

        布局一致 = 游戏结构没变，新证据只是刷新 owner_hint 与轮数；
        布局变化或磁盘未批准 = 保持人工核验（发回 JSON），绝不自动启用。
        """
        if self._auto_applied:
            return
        proposal = self._session.proposed_validation()
        if proposal is None:
            self._publish('已取得6轮一致字段，%s结束并发回JSON核验；尚未批准自动钓鱼'
                             % self._keys['calibration'])
            return
        approved = config.disk_approved_layout(self._config_path)
        if approved is None:
            self._publish('已取得6轮一致字段，%s结束并发回JSON核验；尚未批准自动钓鱼'
                             % self._keys['calibration'])
            return
        if not config.layout_matches(approved, proposal):
            self._session.auto_validation = {'applied': False,
                                             'reason': '布局与已批准 validation 不一致'}
            self._publish('已取得6轮一致字段，但与已批准布局不一致；%s结束并发回JSON核验'
                             % self._keys['calibration'])
            return
        saved, detail = config.save_validation(
            dict(proposal, approved=True), expected=approved, path=self._config_path)
        if saved:
            self._auto_applied = True
            self._session.auto_validation = {
                'applied': True, 'saved_to': detail,
                'validated_rounds': proposal['validated_rounds'],
                'based_on_approved': approved}
            message = '证据与已批准布局一致，已自动更新 fishing.memory.validation'
            message += '（%d 轮）；%s 结束后 %s 可直接钓鱼' % (
                proposal['validated_rounds'], self._keys['calibration'], self._keys['fishing'])
            self._publish(message)
            print('[校准] %s（已写入 %s）' % (message, detail))
        else:
            self._session.auto_validation = {'applied': False, 'reason': detail}
            self._publish('自动更新 validation 未执行（%s）；仍按原流程发回 JSON 核验' % detail)
            print('[校准] 自动更新 validation 未执行: %s' % detail)

    def _sample(self, label):
        if not self._allowed():
            raise winput.InputCancelled('游戏失去焦点或校准已停止')
        self._publish('正在采集%s状态，请稍候' % ('平静' if label == 'calm' else '咬钩'))
        sampled = self._session._sample(label)
        if self._cancel.is_set():
            return False
        if self._session.error:
            self._stop('校准失败: %s' % self._session.error)
            return False
        if self._session._stop.is_set():
            self._stop(self._session.stop_reason or '本轮校准已停止')
            return False
        if sampled is False:
            self._publish('尚未形成配对；%s 试钓，平静读取完成后再按 %s'
                             % (self._keys['fishing'], self._keys['bite']))
            return False
        return True

    def _trial(self):
        remaining = self._next_trial_at - time.monotonic()
        if remaining > 0:
            self._publish('等待收线动画完成，再开始下一竿')
            if not self._wait(remaining):
                return
        self._publish('试钓：点读抛竿前对象')
        if not self._session.before_trial():
            self._stop(self._session.error or self._session.stop_reason or '抛竿前对象读取失败')
            return
        if not self._allowed():
            raise winput.InputCancelled('校准已停止或游戏失去焦点')
        self._publish('试钓：取消残留鱼线')
        winput.click('right', down_secs=min(0.09, self.human.secs('key_down')))
        if not self._wait(_SYNC_SECONDS):
            return
        self._publish('试钓：抛竿')
        winput.click('left', down_secs=self.human.secs('key_down'))
        self._trial_out = True
        settle = self.cfg.get('fishing', {}).get('settle_ms', 1500) / 1000.0
        if not self._wait(settle):
            return
        if self._sample('calm'):
            self._publish('等待咬钩：按 %s 标记并收竿；' % self._keys['bite'] + self._summary())

    def _initialize(self):
        names = self.cfg.get('fishing', {}).get('memory', {}).get('process_names') or \
            self.cfg.get('game_window', {}).get('process_names', ['Raft'])
        pid = memory.find_process_id(names)
        if pid is None:
            raise OSError('未找到 Raft 游戏进程，请先启动游戏')
        self._session = memory_calibration.ManualCalibration(
            self.cfg, pid, on_captured=self._on_captured)
        self._session.on_progress = self._publish
        if self._cancel.is_set():
            return
        memory_calibration._check_ready(self._session)
        self._publish('请手持鱼竿：%s 试钓，咬钩按 %s，%s 停止'
                             % (self._keys['fishing'], self._keys['bite'],
                                self._keys['stop']))

    def _run(self):
        winput.set_thread_guard(self._allowed, self._owner)
        try:
            self._initialize()
            with self._condition:
                self._busy = False
            last_process_check = time.monotonic()
            while not self._cancel.is_set():
                with self._condition:
                    if self._task is None:
                        self._condition.wait(0.1)
                    task, self._task = self._task, None
                if self._cancel.is_set():
                    break
                if task is not None:
                    self._hooked = False
                    if task == 'trial':
                        self._trial()
                    elif self._sample(task):
                        if self._session.ready_for_review:
                            self._maybe_auto_apply()
                        elif self._hooked:
                            self._publish('已收竿；%s；%s 下一竿' % (self._summary(), self._keys['fishing']))
                        elif self._trial_out:
                            self._publish('等待咬钩：按 %s 标记并收竿；' % self._keys['bite'] + self._summary())
                        else:
                            self._publish('标记完成；%s；%s 试钓 / %s 平静 / %s 咬钩' % (
                            self._summary(), self._keys['fishing'], self._keys['calm'],
                            self._keys['bite']))
                    with self._condition:
                        self._busy = False
                elif self._trial_out:
                    # 已排队的标记键优先；观测与采样仍由同一线程执行，不额外起任务。
                    with self._condition:
                        pending = self._task is not None or self._busy
                    if not pending and not self._cancel.is_set():
                        summary = self._session.observe_waiting()
                        if self._cancel.is_set():
                            break
                        if self._session.error:
                            self._stop('等候观测失败: %s' % self._session.error)
                        elif self._session._stop.is_set():
                            self._stop(self._session.stop_reason or '本轮校准已停止')
                        elif summary:
                            self._publish(summary + '；' + self._summary())
                if time.monotonic() - last_process_check >= 0.5:
                    last_process_check = time.monotonic()
                    if not self._session.process_matches():
                        self._stop('游戏进程退出或已更换，请重新启动校准')
        except winput.InputCancelled:
            if not self._cancel.is_set():
                self._stop('游戏失去焦点，校准已停止')
        except Exception as exc:
            self._stop('校准失败: %s' % exc)
            print('[校准] %s' % self._terminal)
        finally:
            if not self._cancel.is_set():
                self._stop('校准已结束')
            if self._session is not None:
                try:
                    self._session.close()
                except Exception as exc:
                    detail = '%s；资源清理失败: %s' % (self._terminal or '校准已结束', exc)
                    self.state['calibration'] = {'active': False, 'detail': detail}
            winput.release_owned(self._owner)
            winput.set_thread_guard(None)
            with self._condition:
                self._busy = False
            self._closed.set()
