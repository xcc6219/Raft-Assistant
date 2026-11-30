# -*- coding: utf-8 -*-
"""普通钓鱼接入定向 Bobber 读取；所有输入均由替身拦截。"""
import copy
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'code')))
import bobber_memory
import config
import memory
import rhythm
import winput
from modules.fishing import FishingModule


LAYOUT = {'abi': 'unity-mono-x64-validated-v1', 'class_name': 'Bobber',
          'assembly': 'Assembly-CSharp', 'instance_size': 104,
          'offsets': {'native': 16, 'owner': 88, 'active': 96,
                      'fish_on_hook': 97, 'fish_escaped': 98}}


def obj(address=0x200080, owner=0x301800, native=0x401c00, hook=0, active=1, **changes):
    result = {'address': address, 'vtable': 0x102500, 'native': native, 'owner': owner,
              'active': active, 'fish_on_hook': hook, 'fish_escaped': 0,
              'read_ok': True, 'reason': 'ok'}
    result.update(changes)
    return result


class Backend(object):
    def __init__(self):
        self.profile = copy.deepcopy(LAYOUT)
        self.before = []
        self.calm = [obj()]
        self.values = [[obj(hook=1)] for _ in range(3)]
        self.calls = []
        self.on_read = None
        self.closed = 0

    def locate(self):
        self.calls.append(('locate',))
        return copy.deepcopy(self.profile)

    def read_instances(self, addresses=None):
        self.calls.append(('read', addresses))
        if self.on_read is not None:
            self.on_read(addresses)
        if addresses is None:
            return copy.deepcopy(self.before)
        return copy.deepcopy(self.values.pop(0) if self.values else self.calm)

    def refresh_instances(self, before=None, thorough=False):
        self.calls.append(('refresh', copy.deepcopy(before)))
        return copy.deepcopy(self.before if before is None else self.calm)

    def close(self):
        self.closed += 1


class TargetFishingTests(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.cfg['debug']['show_fishing_diff'] = False
        self.cfg['fishing']['memory'] = {'enabled': True, 'process_names': ['Raft'],
            'validation': dict(copy.deepcopy(LAYOUT), approved=True, validated_rounds=6,
                               owner_hint={'process_id': 999, 'owner': 0x999000})}
        self.cfg['fishing']['sync_on_start'] = False
        self.cfg['fishing']['detect']['consecutive'] = 3
        self.backend = Backend()
        self.reader_patch = mock.patch.object(bobber_memory, 'BobberReader', return_value=self.backend)
        self.factory = self.reader_patch.start()
        self.addCleanup(self.reader_patch.stop)
        self.pid_patch = mock.patch.object(memory, 'find_process_id', return_value=123)
        self.pid = self.pid_patch.start()
        self.addCleanup(self.pid_patch.stop)
        self.input_patch = mock.patch.object(winput, '_send')
        self.input_patch.start()
        self.addCleanup(self.input_patch.stop)
        self.click_patch = mock.patch.object(winput, 'click')
        self.click = self.click_patch.start()
        self.addCleanup(self._stop_click_patch)
        self.f = FishingModule(self.cfg, rhythm.Humanizer(self.cfg), {})
        self.f.activate()
        self.f.on_activate()
        self.f._select_slots = lambda: True
        self.f._select_bait = lambda: True
        self.f._sleep = lambda seconds: self.f._ok()
        self.f.human.relax = lambda wait=None: self.f._ok()
        self.addCleanup(self.f.shutdown)

    def buttons(self):
        return [call[0][0] for call in self.click.call_args_list]

    def _stop_click_patch(self):
        try:
            self.click_patch.stop()
        except RuntimeError:
            pass  # 测试内部已手动停止（Python 3.6/3.7 的 stop 不幂等）

    def test_approved_layout_dynamically_finds_and_hooks_bobber(self):
        self.f.tick()
        self.assertEqual(self.buttons(), ['left', 'left'])
        self.factory.assert_called_once()
        self.assertIn(('refresh', []), self.backend.calls)
        self.assertEqual([call[1] for call in self.backend.calls if call[0] == 'read'],
                         [None, [0x200080], [0x200080], [0x200080]])

    def test_initial_discovery_seeds_cache_before_cast_snapshot(self):
        self.f.tick()
        self.assertEqual(self.backend.calls[:3], [('locate',), ('refresh', None), ('read', None)])

    def test_unapproved_or_insufficient_rounds_stop_before_reader_or_input(self):
        for validation in ({}, dict(LAYOUT, approved=False, validated_rounds=20),
                           dict(LAYOUT, approved=True, validated_rounds=5)):
            with self.subTest(validation=validation):
                self.f.fc['memory']['validation'] = copy.deepcopy(validation)
                self.f.tick()
                self.assertFalse(self.f.active.is_set())
                self.assertIn('F2', self.f.state['fishing']['detail'])
                self.f.activate()
                self.f.on_activate()
        self.factory.assert_not_called()
        self.click.assert_not_called()

    def test_disabled_mode_never_starts_reader_or_sends_input(self):
        self.f.fc['memory']['enabled'] = False
        self.f.tick()
        self.assertFalse(self.f.active.is_set())
        self.factory.assert_not_called()
        self.click.assert_not_called()

    def test_mismatched_layout_stops_before_any_input(self):
        for field, value in [('abi', 'different'), ('class_name', 'Wrong'),
                             ('assembly', 'Wrong'), ('instance_size', 112),
                             ('offsets', dict(LAYOUT['offsets'], fish_on_hook=99))]:
            with self.subTest(field=field):
                self.backend.profile = dict(copy.deepcopy(LAYOUT), **{field: value})
                self.f.tick()
                self.assertFalse(self.f.active.is_set())
                self.f.activate()
                self.f.on_activate()
        self.click.assert_not_called()

    def test_same_pid_owner_hint_selects_among_responding_instances(self):
        target = obj(active=0)
        other = obj(address=0x200180, owner=0x301850, active=0)
        self.backend.before = [target, other]
        self.backend.calm = [dict(target, active=1), dict(other, active=1)]
        self.f.fc['memory']['validation']['owner_hint'] = {'process_id': 123, 'owner': target['owner']}
        self.f.tick()
        self.assertEqual(self.buttons(), ['left', 'left'])
        self.assertIn(('read', [target['address']]), self.backend.calls)

    def test_unchanged_hint_match_without_response_is_not_selected(self):
        # 与抛竿前相比没有任何响应证据的旧对象，即使 owner 与提示一致也不能选中
        # （快速路径下防止把“上竿遗留对象”静默当作本竿对象）。
        target, other = obj(), obj(address=0x200180, owner=0x301850)
        self.backend.before = [target, other]
        self.backend.calm = [target, other]
        self.f.fc['memory']['validation']['owner_hint'] = {'process_id': 123, 'owner': target['owner']}
        self.f.tick()
        self.assertEqual(self.buttons(), ['left'])
        self.assertFalse(self.f.active.is_set())

    def test_cross_pid_hint_is_ignored_and_new_identity_is_selected(self):
        old = obj(address=0x200180, owner=0x301850)
        self.backend.before = [old]
        self.backend.calm = [old, obj()]
        self.f.fc['memory']['validation']['owner_hint'] = {'process_id': 122, 'owner': old['owner']}
        self.f.tick()
        self.assertEqual(self.buttons(), ['left', 'left'])
        self.assertIn(('read', [0x200080]), self.backend.calls)

    def test_valid_hint_with_mismatched_responder_stops_instead_of_selecting_it(self):
        # 联机安全：提示有效但响应对象 owner 都不匹配（队友浮标/鱼竿已更换）时，
        # 不任取外部对象，明确停止并提示重新校准。
        self.f.fc['memory']['validation']['owner_hint'] = {'process_id': 123, 'owner': 0x999000}
        self.f.tick()
        self.assertEqual(self.buttons(), ['left'])
        self.assertFalse(self.f.active.is_set())
        self.assertIn('owner 与已核验提示不符', self.f.state['fishing']['detail'])

    def test_valid_hint_with_no_responders_stops_with_zero_objects(self):
        # 提示有效但没有任何响应证据：全量复核后仍为零 → 明确报 0 个并停止。
        unchanged = obj(active=1)
        self.backend.before = [unchanged]
        self.backend.calm = [unchanged]
        self.f.fc['memory']['validation']['owner_hint'] = {'process_id': 123, 'owner': unchanged['owner']}
        self.f.tick()
        self.assertEqual(self.buttons(), ['left'])
        self.assertFalse(self.f.active.is_set())
        self.assertIn('本竿可归属对象有 0 个', self.f.state['fishing']['detail'])

    def test_multiple_responses_or_duplicate_hint_owner_are_not_selected(self):
        self.backend.calm = [obj(), obj(address=0x200180, native=0x401d00)]
        self.f.fc['memory']['validation']['owner_hint'] = {'process_id': 123, 'owner': 0x301800}
        self.f.tick()
        self.assertEqual(self.buttons(), ['left'])
        self.assertFalse(self.f.active.is_set())

    def test_no_hint_and_multiple_owners_are_not_selected(self):
        self.backend.calm = [obj(), obj(address=0x200180, owner=0x301850)]
        self.f.tick()
        self.assertEqual(self.buttons(), ['left'])
        self.assertFalse(self.f.active.is_set())

    def test_unchanged_object_without_owner_hint_is_not_selected(self):
        self.backend.before = [obj()]
        self.f.tick()
        self.assertEqual(self.buttons(), ['left'])
        self.assertFalse(self.f.active.is_set())

    def test_active_and_owner_changes_are_unique_cast_responses(self):
        for before in (obj(active=0), obj(owner=0x301850)):
            with self.subTest(before=before):
                self.backend.before = [before]
                self.backend.values = [[obj(hook=1)] for _ in range(3)]
                self.f.tick()
                self.assertTrue(self.f.active.is_set())
        self.assertEqual(self.buttons(), ['left', 'left', 'left', 'left'])

    def test_bad_native_owner_or_read_status_cannot_be_selected(self):
        for bad in (obj(native=0), obj(owner=0), obj(read_ok=False), obj(native=0x101)):
            with self.subTest(bad=bad):
                self.backend.calm = [bad]
                self.f.tick()
                self.assertFalse(self.f.active.is_set())
                self.f.activate()
                self.f.on_activate()
        self.assertEqual(self.buttons(), ['left'] * 4)

    def test_poll_identity_owner_destroyed_and_read_failures_stop_without_reel(self):
        for bad in (obj(hook=1, native=0), obj(hook=1, owner=0x301850),
                    obj(hook=1, vtable=0x102600), obj(hook=1, read_ok=False)):
            with self.subTest(bad=bad):
                self.backend.values = [[bad]]
                self.f.tick()
                self.assertFalse(self.f.active.is_set())
                self.f.activate()
                self.f.on_activate()
        self.assertEqual(self.buttons(), ['left'] * 4)

    def test_calm_must_arm_before_three_consecutive_hook_reads(self):
        self.backend.calm = [obj(hook=1)]
        self.backend.values = [[obj(hook=value)] for value in (1, 1, 0, 1, 1, 1)]
        self.f.tick()
        self.assertEqual(self.buttons(), ['left', 'left'])
        self.assertEqual(len([call for call in self.backend.calls if call == ('read', [0x200080])]), 6)

    def test_next_rod_discovers_a_different_address(self):
        self.f.tick()
        second = obj(address=0x200180, native=0x401d00)
        self.backend.before = [obj()]
        self.backend.calm = [second]
        self.backend.values = [[dict(second, fish_on_hook=1)] for _ in range(3)]
        self.f.tick()
        self.assertEqual(self.buttons(), ['left', 'left', 'left', 'left'])
        self.assertIn(('read', [second['address']]), self.backend.calls)
        self.assertEqual(len([call for call in self.backend.calls if call[0] == 'locate']), 1)

    def test_pid_change_before_next_rod_sends_no_more_clicks(self):
        self.f.tick()
        self.pid.return_value = 124
        self.f.tick()
        self.assertEqual(self.buttons(), ['left', 'left'])
        self.assertFalse(self.f.active.is_set())

    def test_cancel_during_poll_does_not_hook_or_timeout_cancel(self):
        self.backend.on_read = lambda addresses: self.f.deactivate() if addresses else None
        self.f.tick()
        self.assertEqual(self.buttons(), ['left'])
        self.assertFalse(self.f.active.is_set())

    def test_before_read_failure_prevents_cast(self):
        self.backend.on_read = mock.Mock(side_effect=OSError('controlled read failure'))
        self.f.tick()
        self.click.assert_not_called()
        self.assertFalse(self.f.active.is_set())

    def test_poll_oserror_does_not_reel_or_cancel(self):
        def read(addresses):
            if addresses:
                raise OSError('controlled point-read failure')
        self.backend.on_read = read
        self.f.tick()
        self.assertEqual(self.buttons(), ['left'])
        self.assertFalse(self.f.active.is_set())

    def test_before_snapshot_is_taken_after_equipment_immediately_before_cast(self):
        events = []
        self.f._select_slots = lambda: events.append('slots') or True
        self.f._select_bait = lambda: events.append('bait') or True
        self.backend.on_read = lambda addresses: events.append('before' if addresses is None else 'poll')
        refresh = self.backend.refresh_instances
        self.backend.refresh_instances = lambda before=None, thorough=False: \
            events.append('refresh') or refresh(before)
        self.click.side_effect = lambda button, **kwargs: events.append(button)
        self.f.tick()
        start = events.index('slots')
        self.assertEqual(events[start:start + 5], ['slots', 'bait', 'before', 'left', 'refresh'])

    def test_real_input_guard_blocks_hook_after_focus_loss(self):
        # 保留真实 click 的守卫逻辑，最终 SendInput 仍由 setUp 的 _send 替身拦截。
        self.click_patch.stop()
        foreground = [True]
        winput.set_input_guard(lambda: foreground[0])
        self.addCleanup(winput.set_input_guard, None)
        self.backend.on_read = lambda addresses: foreground.__setitem__(0, False) if addresses else None
        self.f.start()
        deadline = time.monotonic() + 1.0
        while self.f.active.is_set() and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertFalse(self.f.active.is_set())
        self.assertEqual(winput._send.call_count, 2, '只允许抛竿的 down/up，失焦后不得提竿')

    def test_timeout_still_cancels_with_right_button(self):
        self.f.fc['timeout_ms'] = [0, 0]
        self.f.tick()
        self.assertEqual(self.buttons(), ['left', 'right'])


class TargetConfigTests(unittest.TestCase):
    def test_fishing_defaults_only_contain_target_reader_configuration(self):
        self.assertEqual(config.DEFAULTS['fishing']['memory'],
                         {'enabled': True, 'process_names': ['Raft'], 'validation': {}})

    def test_legacy_addresses_cannot_authorize_and_hotbar_configuration_survives(self):
        with tempfile.TemporaryDirectory(prefix='raft_target_config_') as folder:
            path = os.path.join(folder, 'config.json')
            with open(path, 'w', encoding='utf-8') as output:
                json.dump({'fishing': {'memory': {'enabled': True, 'address': 12345,
                    'type': 'int32', 'bite_when': '1', 'signature': {'hex': 'AB'},
                    'process_id': 99}}, 'hotbar_memory': {'address': 67890}}, output)
            loaded = config.load_config(path)
        self.assertEqual(loaded['fishing']['memory'],
                         {'enabled': True, 'process_names': ['Raft'], 'validation': {}})
        self.assertEqual(loaded['hotbar_memory']['address'], 67890)

    def test_invalid_validation_container_or_approved_type_is_rejected(self):
        for validation in ('approved', [], {'approved': 'true'}, {'approved': 1}):
            cfg = copy.deepcopy(config.DEFAULTS)
            cfg['fishing']['memory']['validation'] = validation
            with self.subTest(validation=validation), self.assertRaises(ValueError):
                config._validate(cfg)

    def test_approved_layout_configuration_is_valid(self):
        cfg = copy.deepcopy(config.DEFAULTS)
        cfg['fishing']['memory'] = {'enabled': True, 'process_names': ['Raft'],
            'validation': dict(copy.deepcopy(LAYOUT), approved=True, validated_rounds=6)}
        config._validate(cfg)

    def test_duplicate_hotkeys_are_rejected_at_startup(self):
        # 防按键冲突：两个功能绑定同一个物理键时配置校验必须拒绝。
        cfg = copy.deepcopy(config.DEFAULTS)
        cfg['hotkeys']['e_tap'] = cfg['hotkeys']['fishing']
        with self.assertRaises(ValueError):
            config._validate(cfg)

    def test_unknown_hotkey_names_are_silently_dropped(self):
        # 旧配置残留（如已移除的 walk）不报错、不影响启动。
        cfg = copy.deepcopy(config.DEFAULTS)
        cfg['hotkeys']['walk'] = 'F9'
        config._validate(cfg)
        self.assertNotIn('walk', cfg['hotkeys'])


class ValidationWriteTests(unittest.TestCase):
    """自动写入 config.json 的磁盘闸门与原子写（全部落在临时目录）。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='raft_validation_write_')
        self.addCleanup(self.temp.cleanup)
        self.root_patch = mock.patch.object(config, 'project_root',
                                            return_value=self.temp.name)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.path = os.path.join(self.temp.name, 'config.json')

    def write(self, data):
        with open(self.path, 'w', encoding='utf-8') as output:
            json.dump(data, output, ensure_ascii=False, indent=2)

    def read(self):
        with open(self.path, encoding='utf-8') as source:
            return json.load(source)

    def test_save_validation_only_touches_validation_key(self):
        self.write({'fishing': {'memory': {'enabled': True, 'process_names': ['Raft'],
                                           'validation': {}}}, 'hotkeys': {'e_tap': 'F6'}})
        validation = dict(copy.deepcopy(LAYOUT), approved=True, validated_rounds=6,
                          owner_hint={'process_id': 1, 'owner': 2})
        ok, path = config.save_validation(validation)
        self.assertTrue(ok)
        self.assertEqual(path, self.path)
        data = self.read()
        self.assertEqual(data['hotkeys'], {'e_tap': 'F6'})
        self.assertEqual(data['fishing']['memory']['enabled'], True)
        self.assertEqual(data['fishing']['memory']['validation'], validation)

    def test_save_validation_refuses_when_disk_approval_was_revoked(self):
        approved = dict(copy.deepcopy(LAYOUT), approved=True, validated_rounds=6,
                        owner_hint={'process_id': 1, 'owner': 2})
        self.write({'fishing': {'memory': {'enabled': True, 'validation': approved}}})
        expected = {key: approved[key] for key in
                    ('abi', 'class_name', 'assembly', 'instance_size', 'offsets')}
        revoked = dict(approved, approved=False)
        self.write({'fishing': {'memory': {'enabled': True, 'validation': revoked}}})
        ok, reason = config.save_validation(dict(approved, validated_rounds=8), expected=expected)
        self.assertFalse(ok)
        self.assertIn('撤销', reason)
        self.assertFalse(self.read()['fishing']['memory']['validation']['approved'])

    def test_save_validation_refuses_when_disk_layout_changed(self):
        approved = dict(copy.deepcopy(LAYOUT), approved=True, validated_rounds=6,
                        owner_hint={'process_id': 1, 'owner': 2})
        changed = dict(approved, instance_size=112)
        self.write({'fishing': {'memory': {'enabled': True, 'validation': changed}}})
        expected = {key: approved[key] for key in
                    ('abi', 'class_name', 'assembly', 'instance_size', 'offsets')}
        ok, reason = config.save_validation(dict(approved, validated_rounds=8), expected=expected)
        self.assertFalse(ok)
        self.assertIn('撤销', reason)
        self.assertEqual(self.read()['fishing']['memory']['validation']['instance_size'], 112)

    def test_save_validation_rejects_merged_config_that_fails_validation(self):
        # 磁盘上残留非法内容（手工编辑）时，不得把新 validation 合并落盘。
        original = {'fishing': {'memory': {'enabled': True,
                                           'validation': {'approved': True}}},
                    'hotkeys': {'e_tap': '不存在的按键'}}
        self.write(original)
        validation = dict(copy.deepcopy(LAYOUT), approved=True, validated_rounds=6,
                          owner_hint={'process_id': 1, 'owner': 2})
        ok, reason = config.save_validation(validation)
        self.assertFalse(ok)
        self.assertIn('未通过校验', reason)
        self.assertEqual(self.read(), original, '拒绝写入时磁盘文件保持原样')

    def test_save_validation_aborts_when_file_changes_before_replace(self):
        self.write({'fishing': {'memory': {'enabled': True, 'validation': {}}}})
        validation = dict(copy.deepcopy(LAYOUT), approved=True, validated_rounds=6,
                          owner_hint={'process_id': 1, 'owner': 2})
        original_stat = os.stat
        seen = [0]

        def stat_with_change(path):
            result = original_stat(path)
            if path == self.path:
                seen[0] += 1
                if seen[0] >= 2:
                    # 模拟写入前的复核 stat 发现文件已被外部修改
                    modified = list(result)
                    modified[8] += 1.0  # st_mtime
                    return os.stat_result(modified)
            return result

        with mock.patch.object(config.os, 'stat', side_effect=stat_with_change):
            ok, reason = config.save_validation(validation)
        self.assertFalse(ok)
        self.assertIn('外部修改', reason)
        self.assertEqual(self.read()['fishing']['memory']['validation'], {})

    def test_disk_approved_layout_reads_only_approved_disk_state(self):
        approved = dict(copy.deepcopy(LAYOUT), approved=True, validated_rounds=6,
                        owner_hint={'process_id': 1, 'owner': 2})
        self.write({'fishing': {'memory': {'enabled': True, 'validation': approved}}})
        layout = config.disk_approved_layout()
        self.assertEqual(layout['class_name'], 'Bobber')
        self.assertEqual(layout['offsets'], LAYOUT['offsets'])
        self.write({'fishing': {'memory': {'enabled': True,
                                           'validation': dict(approved, approved=False)}}})
        self.assertIsNone(config.disk_approved_layout())

    def test_layout_matches_compares_offsets_order_insensitively(self):
        layout = {'abi': 'unity-mono-x64-validated-v1', 'class_name': 'Bobber',
                  'assembly': 'Assembly-CSharp', 'instance_size': 104,
                  'offsets': {'native': 16, 'owner': 88, 'active': 96,
                              'fish_on_hook': 97, 'fish_escaped': 98}}
        proposal = dict(layout, offsets=dict(layout['offsets'],
                                             fish_escaped=98, fish_on_hook=97))
        self.assertTrue(config.layout_matches(layout, proposal))
        proposal = dict(layout, instance_size=112)
        self.assertFalse(config.layout_matches(layout, proposal))


if __name__ == '__main__':
    unittest.main()
