# -*- coding: utf-8 -*-
"""后台预加载器状态机测试：全部使用替身，不读真实进程、不发输入。"""
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'code')))
import bobber_preloader


def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


class FakeReader(object):
    def __init__(self, pid, cancel=None, progress=None):
        self.pid = pid
        self.cancel = cancel
        self.progress = progress
        self.closed = False

    def locate(self):
        return {'class_address': 1, 'offsets': {'active': 1}, 'vtable_addresses': [2]}

    def refresh_instances(self, before=None, thorough=True):
        return [{'address': 3, 'vtable': 2, 'native': 4, 'owner': 5,
                 'active': 0, 'fish_on_hook': 0, 'fish_escaped': 0,
                 'read_ok': True, 'reason': 'ok'}]

    def known_instances(self):
        return [{'address': 3, 'vtable': 2, 'native': 4, 'owner': 5,
                 'active': 0, 'fish_on_hook': 0, 'fish_escaped': 0,
                 'read_ok': True, 'reason': 'ok'}]

    def close(self):
        self.closed = True


class PreloaderTests(unittest.TestCase):
    def setUp(self):
        self.pid = [None]
        self.readers = []
        self.locate_calls = []
        self.cache = {'pid': None, 'state': 'idle', 'profile': None, 'known': [],
                      'detail': ''}
        self.patches = [
            mock.patch.object(bobber_preloader.memory, 'find_process_id',
                              side_effect=lambda names: self.pid[0]),
            mock.patch.object(bobber_preloader.bobber_memory, 'BobberReader',
                              self.make_reader),
            mock.patch.object(bobber_preloader.bobber_memory, 'sanitize_profile',
                              side_effect=lambda profile: dict(profile)),
            mock.patch.object(bobber_preloader, 'POLL_SECONDS', 0.05),
            mock.patch.object(bobber_preloader, 'RETRY_SECONDS', 0.05),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def make_reader(self, pid, cancel=None, progress=None):
        reader = FakeReader(pid, cancel, progress)
        self.readers.append(reader)
        self.locate_calls.append(pid)
        return reader

    def start_preloader(self):
        preloader = bobber_preloader.BobberPreloader(
            {'fishing': {'memory': {'process_names': ['Raft']}}}, self.cache)
        preloader.start()
        self.addCleanup(preloader.cancel_and_join)
        return preloader

    def test_waits_idle_until_process_then_becomes_ready(self):
        self.pid[0] = None
        self.start_preloader()
        time.sleep(0.15)
        self.assertEqual(self.cache['state'], 'idle')
        self.assertEqual(len(self.locate_calls), 0, '没有游戏进程时不扫描')
        self.pid[0] = 123
        self.assertTrue(wait_until(lambda: self.cache['state'] == 'ready'))
        self.assertEqual(self.cache['pid'], 123)
        self.assertEqual(self.cache['known'][0]['address'], 3)
        time.sleep(0.15)
        self.assertEqual(len(self.locate_calls), 1, '就绪后保持等待，不重复定位')

    def test_relocates_after_process_restart(self):
        self.pid[0] = 123
        self.start_preloader()
        self.assertTrue(wait_until(lambda: self.cache['state'] == 'ready'))
        self.pid[0] = 124
        self.assertTrue(wait_until(lambda: self.cache['pid'] == 124
                                   and self.cache['state'] == 'ready'))
        self.assertEqual(self.locate_calls, [123, 124])
        self.assertTrue(self.readers[0].closed, '旧 reader 已关闭')

    def test_locate_failure_records_error_then_retries(self):
        self.pid[0] = 123
        attempts = [0]

        def failing_reader(pid, cancel=None, progress=None):
            attempts[0] += 1
            if attempts[0] == 1:
                raise OSError('受控定位失败')
            reader = FakeReader(pid, cancel, progress)
            self.readers.append(reader)
            return reader

        with mock.patch.object(bobber_preloader.bobber_memory, 'BobberReader',
                               failing_reader):
            self.start_preloader()
            self.assertTrue(wait_until(lambda: self.cache['state'] == 'error'))
            self.assertIn('受控定位失败', self.cache['detail'])
            self.assertTrue(wait_until(lambda: self.cache['state'] == 'ready'),
                            '失败后自动重试并成功')
            self.assertGreaterEqual(attempts[0], 2)

    def test_cancel_stops_thread_promptly(self):
        self.pid[0] = 123
        preloader = self.start_preloader()
        self.assertTrue(wait_until(lambda: self.cache['state'] == 'ready'))
        preloader.cancel_and_join(timeout=2.0)
        self.assertFalse(preloader._thread.is_alive())

    def test_publishes_state_for_hud_panel(self):
        state = {}
        self.pid[0] = 123
        preloader = bobber_preloader.BobberPreloader(
            {'fishing': {'memory': {'process_names': ['Raft']}}}, self.cache, state)
        preloader.start()
        self.addCleanup(preloader.cancel_and_join)
        self.assertTrue(wait_until(lambda: state.get('preload', {}).get('active')))
        self.assertIn('就绪', state['preload']['detail'])


if __name__ == '__main__':
    unittest.main()
