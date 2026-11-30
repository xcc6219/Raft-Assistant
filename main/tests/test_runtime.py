# -*- coding: utf-8 -*-
"""运行层回归；所有 SendInput 与鼠标移动均被替身拦截。"""
import os
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'code')))

import main
import hud
import rhythm
import winput
from modules.base import BaseModule


def wait_until(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


class FakePreloader(object):
    """主流程测试替身：不启动真实的内存扫描线程。"""

    def __init__(self, cfg, cache, state=None):
        pass

    def start(self):
        pass

    def cancel_and_join(self, timeout=2.0):
        pass


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.send_patch = patch.object(winput, '_send', self.record_inputs)
        self.send_patch.start()
        self.cursor_patch = patch.object(winput.user32, 'SetCursorPos', return_value=True)
        self.cursor_patch.start()
        winput.set_input_guard(None)
        winput.set_thread_guard(None)
        winput.release_all()
        self.modules = []

    def tearDown(self):
        for module in self.modules:
            module.shutdown()
        winput.set_input_guard(None)
        winput.set_thread_guard(None)
        winput.release_all()
        self.cursor_patch.stop()
        self.send_patch.stop()

    def record_inputs(self, inputs):
        for inp in inputs:
            self.events.append((int(inp.type), int(inp.mi.dwFlags if inp.type == 0 else inp.ki.dwFlags)))

    def start_module(self, cls):
        module = cls('test', {}, None, {})
        self.modules.append(module)
        module.start()
        return module

    def test_deactivate_interrupts_long_sleep(self):
        entered = threading.Event()
        finished = threading.Event()
        results = []

        class Sleeper(BaseModule):
            def tick(self):
                entered.set()
                results.append(self._sleep(5))
                finished.set()

        module = self.start_module(Sleeper)
        module.activate()
        self.assertTrue(entered.wait(1))
        module.deactivate()
        self.assertTrue(finished.wait(0.3))
        self.assertEqual(results, [False])

    def test_restart_does_not_revive_old_tick(self):
        entered = threading.Event()
        resume = threading.Event()
        finished = threading.Event()
        results = []

        class OldTick(BaseModule):
            first = True

            def tick(self):
                if self.first:
                    self.first = False
                    entered.set()
                    resume.wait(1)
                    results.append(self._ok())
                    try:
                        winput.key_down(winput.vk_from_name('E'))
                    except winput.InputCancelled:
                        results.append('cancelled')
                    self._set_state(True, '旧流程')
                    finished.set()
                else:
                    self._sleep(0.02)

        module = self.start_module(OldTick)
        module.activate()
        self.assertTrue(entered.wait(1))
        module.deactivate()
        module.activate()
        resume.set()
        self.assertTrue(finished.wait(1))
        self.assertEqual(results, [False, 'cancelled'])
        self.assertEqual(self.events, [])
        self.assertNotEqual(module.state['test']['detail'], '旧流程')

    def test_activation_hook_does_not_block_hotkey_thread(self):
        entered = threading.Event()
        resume = threading.Event()

        class SlowActivation(BaseModule):
            def on_activate(self):
                entered.set()
                resume.wait(1)

            def tick(self):
                self._sleep(0.1)

        module = self.start_module(SlowActivation)
        start = time.monotonic()
        module.activate()
        self.assertLess(time.monotonic() - start, 0.15)
        self.assertTrue(entered.wait(1))
        module.deactivate()
        self.assertFalse(module.active.is_set())
        resume.set()

    def test_worker_error_releases_owned_mouse(self):
        class BrokenTick(BaseModule):
            def tick(self):
                winput.mouse_down('right')
                raise RuntimeError('expected test failure')

        module = self.start_module(BrokenTick)
        with patch('traceback.print_exc'):
            module.activate()
            self.assertTrue(wait_until(lambda: not module.active.is_set()
                                       and 'expected test failure' in module.state['test']['detail']))
        self.assertEqual(self.events, [(0, winput.MOUSEEVENTF_RIGHTDOWN),
                                      (0, winput.MOUSEEVENTF_RIGHTUP)])
        self.assertIn('expected test failure', module.state['test']['detail'])

    def test_old_finally_cannot_release_new_session_mouse(self):
        old, new = object(), object()
        winput.set_thread_guard(lambda: True, old)
        winput.mouse_down()
        winput.release_owned(old)
        winput.set_thread_guard(lambda: True, new)
        winput.mouse_down()
        winput.set_thread_guard(lambda: True, old)
        winput.mouse_up()
        self.assertEqual(len(self.events), 3)
        self.assertIn('left', winput._mouse_held)
        winput.set_thread_guard(lambda: True, new)
        winput.mouse_up()
        self.assertEqual(len(self.events), 4)

    def test_tap_releases_key_when_sleep_raises(self):
        with patch.object(winput.time, 'sleep', side_effect=RuntimeError('interrupted')):
            with self.assertRaises(RuntimeError):
                winput.tap(winput.vk_from_name('E'))
        self.assertEqual(len(self.events), 2)
        self.assertTrue(self.events[-1][1] & winput.KEYEVENTF_KEYUP)
        self.assertFalse(winput._held)

    def test_focus_guard_blocks_new_input_but_allows_release(self):
        winput.mouse_down()
        winput.set_input_guard(lambda: False)
        with self.assertRaises(winput.InputCancelled):
            winput.key_down(winput.vk_from_name('E'))
        with self.assertRaises(winput.InputCancelled):
            winput.move_to(100, 100)
        winput.mouse_up()
        self.assertEqual(self.events, [(0, winput.MOUSEEVENTF_LEFTDOWN),
                                      (0, winput.MOUSEEVENTF_LEFTUP)])

    def test_release_all_cannot_race_a_pending_down(self):
        entered = threading.Event()
        resume = threading.Event()
        original = self.record_inputs

        def slow_send(inputs):
            if inputs[0].type == winput.INPUT_KEYBOARD and not inputs[0].ki.dwFlags & winput.KEYEVENTF_KEYUP:
                entered.set()
                resume.wait(1)
            original(inputs)

        with patch.object(winput, '_send', slow_send):
            down_thread = threading.Thread(target=winput.key_down, args=(winput.vk_from_name('E'),))
            down_thread.start()
            self.assertTrue(entered.wait(1))
            release_thread = threading.Thread(target=winput.release_all)
            release_thread.start()
            resume.set()
            down_thread.join(1)
            release_thread.join(1)
        self.assertFalse(down_thread.is_alive())
        self.assertFalse(release_thread.is_alive())
        self.assertEqual(len(self.events), 2)
        self.assertTrue(self.events[-1][1] & winput.KEYEVENTF_KEYUP)
        self.assertFalse(winput._held)

    def test_relax_honors_cancellable_wait(self):
        human = rhythm.Humanizer({'humanize': {'pause_chance': 1.0}})
        waits = []

        def cancelled(seconds):
            waits.append(seconds)
            return False

        self.assertFalse(human.relax(cancelled))
        self.assertEqual(len(waits), 1)
        self.assertGreater(waits[0], 0)

    def test_fishing_activation_stops_conflicting_modules(self):
        class FakeModule(object):
            def __init__(self, active):
                self.active = threading.Event()
                if active:
                    self.active.set()

            def activate(self):
                self.active.set()

            def deactivate(self):
                self.active.clear()

        modules = {name: FakeModule(name != 'fishing')
                   for name in ('fishing', 'clicker', 'e_tap')}
        with patch.object(main, '_game_in_foreground', return_value=True):
            self.assertTrue(main._toggle_module(modules, 'fishing', {}))
        self.assertTrue(modules['fishing'].active.is_set())
        self.assertTrue(all(not modules[name].active.is_set()
                            for name in ('clicker', 'e_tap')))


    def test_selftest_warns_when_optional_item_capture_is_unavailable(self):
        self.assertEqual(self._selftest_with_unavailable_pixels(), 0)

    def test_main_routes_calibration_trial_and_bite_then_f5_stops(self):
        cfg = main.config.load_config()
        cfg['hotkeys'].pop('memrec', None)
        cfg['hotkeys']['calibration'] = winput.vk_from_name('F2')
        cfg['hud']['enabled'] = False
        cfg['debug']['log_intervention'] = False
        cfg['hotkey_guard']['enabled'] = False
        loop = [0]
        actions = []
        state_seen = []

        class Controller(object):
            closed = False

            def __init__(self, cfg, human, state, foreground_check, config_path=None):
                self.state = state
                state_seen.append(state)
                actions.append('start')

            def trial(self):
                actions.append('trial')

            def capture(self, label):
                actions.append(label)

            def close(self, wait=False):
                if self.closed:
                    return
                actions.append('stop')
                self.closed = True
                self.state['calibration'] = {'active': False, 'detail': '真实采样错误应保留'}

        presses = {1: 'F2', 3: 'F8', 5: 'F10', 7: 'F1', 9: 'F9', 11: 'F10', 13: 'F1'}

        def is_down(vk):
            name = presses.get(loop[0])
            return name is not None and vk == winput.vk_from_name(name)

        def advance(seconds):
            loop[0] += 1
            if loop[0] > 15:
                raise RuntimeError('main did not exit')

        with patch('builtins.print') as output, \
                patch.object(main, '_ts_print', output), \
                patch.object(main, '_setup_console'), patch.object(main, '_setup_logging'), \
                patch.object(main.screen, 'set_dpi_aware'), \
                patch.object(main.screen, 'screen_size', return_value=(1920, 1080)), \
                patch.object(main.screen, 'game_rect', return_value=(0, 0, 1920, 1080)), \
                patch.object(main.screen, 'virtual_full', return_value=(0, 0, 1920, 1080)), \
                patch.object(main, '_single_instance', return_value=True), \
                patch.object(main, '_game_in_foreground', return_value=True), \
                patch.object(main.config, 'load_config', return_value=cfg), \
                patch.object(main, 'CalibrationController', Controller), \
                patch.object(main.bobber_preloader, 'BobberPreloader', FakePreloader), \
                patch.object(winput, 'is_down', side_effect=is_down), \
                patch.object(main.time, 'sleep', side_effect=advance):
            result = main.main(['--no-hud'])
        self.assertEqual(result, 0)
        self.assertEqual(actions, ['start', 'trial', 'bite', 'stop'])
        self.assertEqual(state_seen[0]['calibration']['detail'], '真实采样错误应保留')
        self.assertEqual(self.events, [])

    def test_main_closed_calibration_keeps_key_gate_until_explicit_f2_exit(self):
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                self._run_closed_calibration_gate(confirmed)

    def _run_closed_calibration_gate(self, confirmed):
        cfg = main.config.load_config()
        cfg['hotkey_guard']['enabled'] = False
        cfg['hud']['enabled'] = False
        cfg['debug']['log_intervention'] = False
        activated = []
        loop = [0]

        class Mode(object):
            def __init__(self, name):
                self.name_key = name
                self.active = threading.Event()

            def start(self):
                pass

            def activate(self):
                activated.append(self.name_key)
                self.active.set()

            def deactivate(self):
                self.active.clear()

            def shutdown(self):
                self.deactivate()

        class ClosedController(object):
            closed = True

            def __init__(self, cfg, human, state, foreground_check, config_path=None):
                state['calibration'] = {'active': False, 'detail': '自动停止，等待 F2 确认退出'}

            def trial(self):
                pass

            def capture(self, label):
                pass

            def close(self, wait=False):
                pass

        if confirmed:
            keys = {1: 'F2', 3: 'F9', 5: 'F10', 7: 'F2', 9: 'F9', 11: 'F7', 13: 'F1', 15: 'F1'}
        else:
            keys = {1: 'F2', 3: 'F9', 5: 'F10', 7: 'F8', 9: 'F1', 11: 'F1'}

        def is_down(vk):
            return loop[0] in keys and vk == winput.vk_from_name(keys[loop[0]])

        def advance(seconds):
            loop[0] += 1
            if loop[0] > 20:
                raise RuntimeError('gate test did not exit')

        def factory(name):
            return lambda cfg, human, state, cache=None: Mode(name)

        with patch('builtins.print') as output, patch.object(main, '_ts_print', output), \
                patch.object(main, '_setup_console'), patch.object(main, '_setup_logging'), \
                patch.object(main.screen, 'set_dpi_aware'), \
                patch.object(main.screen, 'screen_size', return_value=(1920, 1080)), \
                patch.object(main.screen, 'game_rect', return_value=(0, 0, 1920, 1080)), \
                patch.object(main.screen, 'virtual_full', return_value=(0, 0, 1920, 1080)), \
                patch.object(main, '_single_instance', return_value=True), \
                patch.object(main, '_game_in_foreground', return_value=True), \
                patch.object(main.config, 'load_config', return_value=cfg), \
                patch.object(main, 'CalibrationController', ClosedController), \
                patch.object(main.bobber_preloader, 'BobberPreloader', FakePreloader), \
                patch.object(main, 'ETapModule', factory('e_tap')), \
                patch.object(main, 'FishingModule', factory('fishing')), \
                patch.object(main, 'ClickerModule', factory('clicker')), \
                patch.object(winput, 'is_down', side_effect=is_down), \
                patch.object(main.time, 'sleep', side_effect=advance):
            self.assertEqual(main.main(['--no-hud']), 0)
        self.assertEqual(activated, ['clicker'] if confirmed else [])
        self.assertEqual(self.events, [])

    def test_startup_check_requires_mapped_window_and_cleans_threads(self):
        self._startup_with_window(False, 1)

    def test_startup_check_starts_real_threads_and_cleans_window(self):
        self._startup_with_window(True, 0)

    def _startup_with_window(self, mapped, expected):
        created = []
        windows = []

        class Window(object):
            exists = True

            def winfo_exists(self):
                return self.exists

            def winfo_ismapped(self):
                return mapped and self.exists

        class TestHud(object):
            def __init__(self, cfg, state):
                self.available = True
                self.root = Window()
                self.error = None
                self.destroyed = False
                windows.append(self)

            def update(self, state):
                pass

            def pump(self):
                return True

            def destroy(self):
                self.root.exists = False
                self.root = None
                self.destroyed = True

        def factory(cls):
            def make(*args):
                module = cls(*args)
                created.append(module)
                return module
            return make

        cfg = main.config.load_config()
        send_before = winput._send
        with patch.object(main.config, 'load_config', return_value=cfg), \
                patch.object(main, 'ETapModule', factory(main.ETapModule)), \
                patch.object(main, 'FishingModule', factory(main.FishingModule)), \
                patch.object(main, 'ClickerModule', factory(main.ClickerModule)), \
                patch.object(hud, 'Hud', TestHud), patch('builtins.print'):
            result = main.run_startup_check(SimpleNamespace(config=None))
        self.assertEqual(result, expected)
        self.assertEqual(len(created), 3)
        self.assertTrue(all(not module.is_alive() for module in created))
        self.assertTrue(windows[0].destroyed)
        self.assertIs(winput._send, send_before)
        self.assertEqual(self.events, [])

    def test_startup_check_cleans_started_threads_after_constructor_error(self):
        created = []
        original = main.ETapModule

        def make(*args):
            module = original(*args)
            created.append(module)
            return module

        with patch.object(main, 'ETapModule', make), \
                patch.object(main, 'FishingModule', side_effect=RuntimeError('constructor failed')), \
                patch('builtins.print'):
            result = main.run_startup_check(SimpleNamespace(config=None))
        self.assertEqual(result, 1)
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].is_alive())
        self.assertEqual(self.events, [])

    def test_hud_tclerror_cleans_partially_created_root(self):
        if not hud.HAS_TK:
            self.skipTest('tkinter is unavailable')

        class PartialRoot(object):
            destroyed = False

            def title(self, value):
                raise hud.tk.TclError('widget initialization failed')

            def destroy(self):
                self.destroyed = True

        root = PartialRoot()
        with patch.object(hud.tk, 'Tk', return_value=root):
            panel = hud.Hud({}, {})
        self.assertFalse(panel.available)
        self.assertIsNone(panel.root)
        self.assertIn('widget initialization failed', panel.error)
        self.assertTrue(root.destroyed)

    def test_single_instance_conflict_fails_checks_and_tools(self):
        with patch('builtins.print') as output, \
                patch.object(main, '_ts_print', output), \
                patch.object(main, '_setup_console'), \
                patch.object(main, '_setup_logging'), \
                patch.object(main.screen, 'set_dpi_aware'), \
                patch.object(main, '_single_instance', return_value=False), \
                patch.object(main, 'run_startup_check') as check, \
                patch.object(main, 'dispatch_tool') as dispatch:
            self.assertEqual(main.main(['--check-startup']), 1)
            self.assertEqual(main.main(['--tool', 'memory-calibrate']), 1)
            self.assertEqual(main.main([]), 0)
        check.assert_not_called()
        dispatch.assert_not_called()
        self.assertEqual(self.events, [])

    def _selftest_with_unavailable_pixels(self):
        import ctypes
        import memory_calibration

        class SelfReader(object):
            def __init__(self, pid):
                self.pid = pid

            def open(self):
                return True

            def read_value(self, address, value_type):
                return ctypes.c_int32.from_address(address).value

            def close(self):
                pass

        cfg = {'fishing': {'memory': {'enabled': True}}, 'hotkeys': {}}
        with patch.object(main.config, 'load_config', return_value=cfg), \
                patch.object(main.memory, 'MemReader', SelfReader), \
                patch.object(main.screen, 'screen_size', return_value=(1920, 1080)), \
                patch.object(main.screen, 'grab', side_effect=OSError('no desktop capture')), \
                patch.object(memory_calibration, 'selftest_calibration', return_value=True), \
                patch('builtins.print'):
            return main.run_selftest(SimpleNamespace(config=None))


if __name__ == '__main__':
    unittest.main()
