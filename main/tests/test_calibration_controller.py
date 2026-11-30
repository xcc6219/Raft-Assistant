# -*- coding: utf-8 -*-
"""统一校准流程回归；所有真实输入均被拦截。"""
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'code')))
import calibration_controller as control
import winput


def wait_until(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.foreground = True
        self.sample_gate = None
        self.close_gate = None
        self.sample_entered = threading.Event()
        self.sessions = []
        self.controllers = []
        self.observe_calls = 0
        test = self

        class Session(object):
            def __init__(self, cfg, pid, on_captured=None):
                self.on_captured = on_captured
                self.round_count = 0
                self.valid_round_count = 0
                self.observed_object_count = 0
                self.candidate_count = 0
                self.ready_for_review = False
                self.error = None
                self.stop_reason = None
                self._stop = threading.Event()
                self.close_count = 0
                self.auto_validation = None
                test.sessions.append(self)

            def process_matches(self):
                return True

            def proposed_validation(self):
                return None

            def before_trial(self):
                test.events.append('before')
                return True

            def observe_waiting(self):
                test.observe_calls += 1
                return '对象 1 个；等待 F10 标记'

            def _sample(self, label):
                test.sample_entered.set()
                if test.sample_gate is not None:
                    test.sample_gate.wait(2)
                test.events.append('read-' + label)
                self.on_captured(label, 0.01)
                test.events.append('analysis-' + label)
                if label == 'bite':
                    self.round_count += 1
                    self.valid_round_count += 1
                    self.candidate_count = 1
                self.observed_object_count = 1
                return True

            def request_stop(self, reason='用户退出'):
                self.stop_reason = reason
                self._stop.set()

            def close(self):
                if test.close_gate is not None:
                    test.close_gate.wait(2)
                self.close_count += 1

        self.patches = [
            patch.object(control.memory_calibration, 'ManualCalibration', Session),
            patch.object(control.memory_calibration, '_check_ready'),
            patch.object(control.memory, 'find_process_id', return_value=123),
            patch.object(control.config, 'disk_approved_layout', return_value=None),
            patch.object(control, '_SYNC_SECONDS', 0.02),
            patch.object(winput, '_send', self.record_inputs),
        ]
        for item in self.patches:
            item.start()
        winput.set_input_guard(lambda: self.foreground)

    def tearDown(self):
        if self.sample_gate is not None:
            self.sample_gate.set()
        if self.close_gate is not None:
            self.close_gate.set()
        for controller in self.controllers:
            controller.close()
            self.assertTrue(wait_until(lambda: controller.closed))
        winput.set_input_guard(None)
        winput.release_all()
        for item in reversed(self.patches):
            item.stop()

    def record_inputs(self, inputs):
        for inp in inputs:
            if inp.type == winput.INPUT_MOUSE:
                if inp.mi.dwFlags == winput.MOUSEEVENTF_LEFTDOWN:
                    self.events.append('left')
                elif inp.mi.dwFlags == winput.MOUSEEVENTF_RIGHTDOWN:
                    self.events.append('right')

    def make_controller(self):
        cfg = {'fishing': {'memory': {'process_names': ['Raft']}, 'settle_ms': 20}}
        state = {}
        human = SimpleNamespace(secs=lambda name: 0)
        controller = control.CalibrationController(cfg, human, state, lambda: self.foreground)
        self.controllers.append(controller)
        self.assertTrue(wait_until(lambda: controller.closed or not controller.busy))
        return controller, state

    def trial_ready(self):
        controller, state = self.make_controller()
        self.assertTrue(controller.trial())
        self.assertTrue(wait_until(lambda: not controller.busy))
        return controller, state

    def test_trial_casts_then_captures_calm_baseline(self):
        controller, state = self.trial_ready()
        self.assertEqual(self.events, ['before', 'right', 'left', 'read-calm', 'analysis-calm'])
        self.assertIn('F10', state['calibration']['detail'])
        self.assertFalse(controller.closed)

    def test_bite_reads_then_hooks_before_analysis(self):
        controller, state = self.trial_ready()
        self.events.clear()
        self.assertTrue(controller.capture('bite'))
        self.assertTrue(wait_until(lambda: not controller.busy))
        self.assertEqual(self.events, ['read-bite', 'left', 'analysis-bite'])
        self.assertIn('已收竿', state['calibration']['detail'])

    def test_ready_owner_prompts_f2_and_json_review(self):
        controller, state = self.trial_ready()
        self.sessions[0].round_count = 5
        self.sessions[0].valid_round_count = 5
        self.sessions[0].ready_for_review = True
        self.assertTrue(controller.capture('bite'))
        self.assertTrue(wait_until(lambda: not controller.busy))
        self.assertIn('6轮一致字段', state['calibration']['detail'])
        self.assertIn('F2结束并发回JSON核验', state['calibration']['detail'])

    @staticmethod
    def _proposal(offsets=None):
        proposal = {'abi': 'unity-mono-x64-validated-v1', 'class_name': 'Bobber',
                    'assembly': 'Assembly-CSharp', 'instance_size': 104,
                    'offsets': offsets or {'native': 16, 'owner': 88, 'active': 96,
                                           'fish_on_hook': 97, 'fish_escaped': 98},
                    'approved': False, 'validated_rounds': 6,
                    'owner_hint': {'process_id': 123, 'owner': 77}}
        return proposal

    def test_ready_owner_auto_applies_when_disk_layout_matches(self):
        controller, state = self.trial_ready()
        proposal = self._proposal()
        self.sessions[0].ready_for_review = True
        self.sessions[0].proposed_validation = lambda: proposal
        approved = {key: proposal[key] for key in
                    ('abi', 'class_name', 'assembly', 'instance_size', 'offsets')}
        with patch.object(control.config, 'disk_approved_layout', return_value=approved), \
                patch.object(control.config, 'save_validation',
                             return_value=(True, 'config.json')) as save:
            self.assertTrue(controller.capture('bite'))
            self.assertTrue(wait_until(lambda: not controller.busy))
        save.assert_called_once()
        saved = save.call_args[0][0]
        self.assertTrue(saved['approved'])
        self.assertEqual(saved['validated_rounds'], 6)
        self.assertEqual(saved['owner_hint'], {'process_id': 123, 'owner': 77})
        self.assertIn('已自动更新', state['calibration']['detail'])
        self.assertIn('可直接钓鱼', state['calibration']['detail'])
        self.assertEqual(self.sessions[0].auto_validation['applied'], True)

    def test_ready_owner_keeps_manual_review_when_disk_layout_differs(self):
        controller, state = self.trial_ready()
        proposal = self._proposal(offsets=dict(
            {'native': 16, 'owner': 88, 'active': 96, 'fish_on_hook': 97,
             'fish_escaped': 98}, fish_on_hook=99))
        self.sessions[0].ready_for_review = True
        self.sessions[0].proposed_validation = lambda: proposal
        approved = {key: self._proposal()[key] for key in
                    ('abi', 'class_name', 'assembly', 'instance_size', 'offsets')}
        with patch.object(control.config, 'disk_approved_layout', return_value=approved), \
                patch.object(control.config, 'save_validation') as save:
            self.assertTrue(controller.capture('bite'))
            self.assertTrue(wait_until(lambda: not controller.busy))
        save.assert_not_called()
        self.assertIn('与已批准布局不一致', state['calibration']['detail'])
        self.assertEqual(self.sessions[0].auto_validation['applied'], False)

    def test_next_trial_waits_for_reel_animation(self):
        controller, _ = self.trial_ready()
        controller.cfg['fishing']['after_hook'] = {'wait_ms': [1000, 1000]}
        self.assertTrue(controller.capture('bite'))
        self.assertTrue(wait_until(lambda: not controller.busy))
        waits = []
        with patch.object(controller, '_wait', side_effect=lambda seconds: waits.append(seconds) or True):
            self.assertTrue(controller.trial())
            self.assertTrue(wait_until(lambda: not controller.busy))
        self.assertGreater(waits[0], 0.8, '下一竿应先等待配置中的收线动画时间')

    def test_manual_bite_does_not_click(self):
        controller, _ = self.make_controller()
        self.assertTrue(controller.capture('calm'))
        self.assertTrue(wait_until(lambda: not controller.busy))
        self.assertTrue(controller.capture('bite'))
        self.assertTrue(wait_until(lambda: not controller.busy))
        self.assertNotIn('left', self.events)
        self.assertNotIn('right', self.events)

    def test_idle_observation_never_clicks_and_f10_keeps_capture_hook_analysis_order(self):
        controller, _ = self.trial_ready()
        self.events.clear()
        self.assertTrue(wait_until(lambda: self.observe_calls > 0, 0.4))
        self.assertEqual(self.events, [])
        self.assertTrue(controller.capture('bite'))
        self.assertTrue(wait_until(lambda: not controller.busy))
        self.assertEqual(self.events, ['read-bite', 'left', 'analysis-bite'])

    def test_f5_stops_further_idle_observations(self):
        controller, _ = self.trial_ready()
        self.assertTrue(wait_until(lambda: self.observe_calls > 0, 0.4))
        controller.close()
        self.assertTrue(wait_until(lambda: controller.closed))
        calls = self.observe_calls
        time.sleep(0.15)
        self.assertEqual(self.observe_calls, calls)

    def test_f5_interrupts_trial_wait_before_cast(self):
        controller, _ = self.make_controller()
        with patch.object(control, '_SYNC_SECONDS', 5.0):
            self.assertTrue(controller.trial())
            self.assertTrue(wait_until(lambda: 'right' in self.events))
            started = time.monotonic()
            controller.close()
            self.assertLess(time.monotonic() - started, 0.1)
            self.assertTrue(wait_until(lambda: controller.closed, 0.3))
        self.assertEqual(self.events, ['before', 'right'])

    def test_f5_during_capture_prevents_callback_hook(self):
        controller, _ = self.trial_ready()
        self.events.clear()
        self.sample_entered.clear()
        self.sample_gate = threading.Event()
        self.assertTrue(controller.capture('bite'))
        self.assertTrue(self.sample_entered.wait(1))
        controller.close()
        self.sample_gate.set()
        self.assertTrue(wait_until(lambda: controller.closed))
        self.assertNotIn('left', self.events)

    def test_busy_rejects_reentry(self):
        controller, _ = self.make_controller()
        self.sample_gate = threading.Event()
        self.assertTrue(controller.trial())
        self.assertTrue(self.sample_entered.wait(1))
        self.assertFalse(controller.trial())
        self.assertFalse(controller.capture('bite'))

    def test_focus_loss_prevents_desktop_hook(self):
        controller, state = self.trial_ready()
        self.events.clear()
        self.sample_entered.clear()
        self.sample_gate = threading.Event()
        self.assertTrue(controller.capture('bite'))
        self.assertTrue(self.sample_entered.wait(1))
        self.foreground = False
        self.sample_gate.set()
        self.assertTrue(wait_until(lambda: controller.closed))
        self.assertNotIn('left', self.events)
        self.assertIn('焦点', state['calibration']['detail'])

    def test_close_waits_for_resources_in_worker(self):
        controller, _ = self.make_controller()
        self.close_gate = threading.Event()
        started = time.monotonic()
        controller.close()
        self.assertLess(time.monotonic() - started, 0.1)
        self.assertFalse(controller.closed)
        self.close_gate.set()
        self.assertTrue(wait_until(lambda: controller.closed))
        self.assertEqual(self.sessions[0].close_count, 1)

    def test_initialization_failure_closes_resources_and_preserves_error(self):
        with patch.object(control.memory_calibration, '_check_ready', side_effect=OSError('权限检查失败')):
            controller, state = self.make_controller()
            self.assertTrue(wait_until(lambda: controller.closed))
        self.assertEqual(self.sessions[0].close_count, 1)
        self.assertIn('权限检查失败', state['calibration']['detail'])


if __name__ == '__main__':
    unittest.main()
