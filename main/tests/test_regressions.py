# -*- coding: utf-8 -*-
"""离线回归：不连接游戏，不发送真实键盘或鼠标输入。"""
import copy
import ctypes
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'code'))
import config
import memory
import rhythm
import screen
import winput
from modules.fishing import FishingModule


class FishingRegressionTests(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.cfg['debug']['show_fishing_diff'] = False
        self.rect = (20, 30, 100, 100)
        self.window = mock.patch.object(screen, 'game_rect', side_effect=lambda cfg=None: self.rect)
        self.window.start()
        self.addCleanup(self.window.stop)
        # 每一项测试都阻止真实输入，意外到达输入层也只能写入mock。
        self.sender = mock.patch.object(winput, '_send')
        self.sender.start()
        self.addCleanup(self.sender.stop)
        self.f = FishingModule(self.cfg, rhythm.Humanizer(self.cfg), {})
        self.f.activate()
        self.f.on_activate()
        self.addCleanup(self.f.shutdown)


    def frame(self, value, width=2, height=2):
        return bytes([value, value, value, 255]) * (width * height), width, height

    def test_old_session_abort_cannot_stop_new_session(self):
        old = self.f._session
        self.f.deactivate()
        self.f.activate()
        self.f._context.token = old
        self.f.deactivate()
        self.assertTrue(self.f.active.is_set())
        self.f._context.token = None





    def test_empty_slot_check_uses_game_window_coordinates(self):
        with mock.patch.object(self.f._matcher, 'slot_region', return_value=(10, 20, 2, 2)), \
                mock.patch.object(screen, 'grab_game_rel', return_value=self.frame(0)) as grab:
            self.assertTrue(self.f._slot_is_empty(2))
        grab.assert_called_once_with(10, 20, 2, 2, self.cfg)


class ConfigAndMemoryTests(unittest.TestCase):
    def test_targeted_calibration_failure_limit_is_positive_integer(self):
        for value in (0, -1, True, 'three'):
            cfg = copy.deepcopy(config.DEFAULTS)
            cfg['memory_calibration'] = {'max_unmatched_rounds': value}
            with self.subTest(value=value), self.assertRaises(ValueError):
                config._validate(cfg)

    def test_defaults_only_use_memory_for_fishing(self):
        with tempfile.TemporaryDirectory() as temp:
            cfg = config.load_config(os.path.join(temp, 'absent.json'))
        self.assertNotIn('regions', cfg['fishing'])
        self.assertTrue(cfg['fishing']['memory']['enabled'])

    def test_invalid_hotbar_memory_feature_is_rejected(self):
        for key, value in [('address', -1), ('type', 'bogus'),
                           ('signature', {'hex': 'ZZ', 'value_offset': 0})]:
            cfg = copy.deepcopy(config.DEFAULTS)
            cfg['hotbar_memory'][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                config._validate(cfg)

    def test_high_address_read_uses_native_pointer_width(self):
        buf = ctypes.create_string_buffer(b'RAFT-memory-regression')
        reader = memory.MemReader(memory.current_pid())
        try:
            self.assertEqual(reader.read(ctypes.addressof(buf), 22), b'RAFT-memory-regression')
        finally:
            reader.close()


if __name__ == '__main__':
    unittest.main()
