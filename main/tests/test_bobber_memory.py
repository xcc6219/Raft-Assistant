# -*- coding: utf-8 -*-
"""Bobber 元数据与对象读取回归；仅使用独立构造的稀疏字节内存。"""
import os
import struct
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'code')))
import bobber_memory


META_BASE = 0x730000000
HEAP_BASE = 0x850000000


class SparseReader(object):
    """保留完整可读区域边界，区域内容只以 address -> byte 字典保存。"""

    def __init__(self):
        self.data = {}
        self.maps = [(META_BASE, 0x6000, False), (HEAP_BASE, 0x2000, True)]
        self.calls = []
        self.region_calls = []
        self.failed = []
        self.closed = False
        self.on_read = None

    def open(self):
        return not self.closed

    def close(self):
        self.closed = True

    def write(self, address, data):
        self.data.update((address + index, value) for index, value in enumerate(data))

    def pack(self, address, fmt, *values):
        self.write(address, struct.pack(fmt, *values))

    def read(self, address, size):
        self.calls.append((address, size))
        if self.on_read is not None:
            self.on_read(address, size)
        if any(address < stop and address + size > start for start, stop in self.failed):
            return None
        if not any(base <= address and address + size <= base + length
                   for base, length, _writable in self.maps):
            return None
        return bytes(self.data.get(address + index, 0) for index in range(size))

    def regions(self, writable_private=False):
        self.region_calls.append(writable_private)
        return iter((base, size) for base, size, writable in self.maps
                    if not writable_private or writable)


class MonoFixture(object):
    """x64 MonoClassField、MonoType、类父链和实例的最小真实布局。"""

    def __init__(self, offsets=None, instance_size=104, object_instance_size=24):
        self.reader = SparseReader()
        self.offsets = dict(owner=88, active=96, fish_on_hook=97,
                            fish_escaped=98, native=16)
        if offsets:
            self.offsets.update(offsets)
        self.instance_size = instance_size
        self.klass = META_BASE + 0x1000
        self.object_klass = META_BASE + 0x1200
        self.monobehaviour = META_BASE + 0x1400
        self.fields = META_BASE + 0x1800
        self.bool_type = META_BASE + 0x1a00
        self.ref_type = META_BASE + 0x1a20
        self.ptr_type = META_BASE + 0x1a40
        self.native_fields = META_BASE + 0x1c00
        self.image = META_BASE + 0x2000
        self.runtime = META_BASE + 0x2400
        self.vtable = META_BASE + 0x2500
        self.names = {}
        self._string_cursor = META_BASE + 0x100
        for name in ('Bobber', '', 'Object', 'UnityEngine', 'MonoBehaviour',
                     'Assembly-CSharp.dll', 'Assembly-CSharp', 'rodThrowable',
                     'active', 'fishIsOnHook', 'fishEscaped', 'm_CachedPtr'):
            self.string(name)
        self.reader.pack(self.image, '<Q', self.names['Assembly-CSharp.dll'])
        self.reader.pack(self.image + 0x10, '<Q', self.names['Assembly-CSharp'])
        self.make_class(self.object_klass, 'Object', 'UnityEngine', fields=self.native_fields,
                        instance_size=object_instance_size)
        self.make_class(self.monobehaviour, 'MonoBehaviour', 'UnityEngine',
                        parent=self.object_klass, instance_size=object_instance_size)
        self.make_class(self.klass, 'Bobber', '', parent=self.monobehaviour,
                        fields=self.fields, runtime=self.runtime)
        self.make_type(self.bool_type, 0x02)
        self.make_type(self.ref_type, 0x12)
        self.make_type(self.ptr_type, 0x18)
        for index, (field_name, key, type_address) in enumerate([
                ('rodThrowable', 'owner', self.ref_type),
                ('active', 'active', self.bool_type),
                ('fishIsOnHook', 'fish_on_hook', self.bool_type),
                ('fishEscaped', 'fish_escaped', self.bool_type)]):
            self.make_field(self.fields + index * 32, field_name, type_address,
                            self.klass, self.offsets[key])
        self.make_field(self.native_fields, 'm_CachedPtr', self.ptr_type,
                        self.object_klass, self.offsets['native'])
        self.reader.pack(self.runtime, '<H', 1)
        self.reader.pack(self.runtime + 8, '<Q', self.vtable)
        self.reader.pack(self.vtable, '<Q', self.klass)
        self.address = HEAP_BASE + 0x80
        self.make_object(self.address)

    def string(self, value, address=None):
        if address is None:
            if value in self.names:
                return self.names[value]
            address = self._string_cursor
            self._string_cursor += len(value.encode('ascii')) + 1
        self.reader.write(address, value.encode('ascii') + b'\0')
        self.names[value] = address
        return address

    def make_type(self, address, type_code, attrs=0):
        self.reader.pack(address, '<QII', 0, (type_code << 16) | attrs, 0)

    def make_field(self, address, name, type_address, parent, offset):
        self.reader.pack(address, '<QQQiI', type_address, self.names[name], parent, offset, 0)

    def make_class(self, address, name, namespace, parent=0, fields=0, runtime=0,
                   instance_size=None):
        reader = self.reader
        reader.pack(address + 0x1c, '<i', self.instance_size if instance_size is None else instance_size)
        reader.pack(address + 0x30, '<Q', parent)
        reader.pack(address + 0x40, '<Q', self.image)
        reader.pack(address + 0x48, '<Q', self.names[name])
        reader.pack(address + 0x50, '<Q', self.names[namespace])
        reader.pack(address + 0x98, '<Q', fields)
        reader.pack(address + 0xd0, '<Q', runtime)

    def make_object(self, address, active=1, fish_on_hook=0, fish_escaped=0,
                    owner=None, native=None, vtable=None):
        if owner is None:
            owner = HEAP_BASE + 0x1800
        if native is None:
            native = HEAP_BASE + 0x1c00
        reader = self.reader
        reader.write(address, bytes(self.instance_size))
        reader.pack(address, '<QQ', self.vtable if vtable is None else vtable, 0)
        reader.pack(address + self.offsets['native'], '<Q', native)
        reader.pack(address + self.offsets['owner'], '<Q', owner)
        for key, value in [('active', active), ('fish_on_hook', fish_on_hook),
                           ('fish_escaped', fish_escaped)]:
            reader.pack(address + self.offsets[key], '<B', value)
        return address


class BobberMemoryTests(unittest.TestCase):
    def make_reader(self, fixture=None, cancel=None, chunk_size=None, progress=None):
        fixture = fixture or MonoFixture()
        patcher = mock.patch('bobber_memory.memory.MemReader', return_value=fixture.reader)
        patcher.start()
        self.addCleanup(patcher.stop)
        reader = bobber_memory.BobberReader(123, cancel=cancel, progress=progress)
        if chunk_size is not None:
            reader.chunk_size = chunk_size
        self.addCleanup(reader.close)
        self.assertTrue(reader.open())
        return fixture, reader

    def test_valid_x64_fields_class_assembly_and_native_parent_chain(self):
        fixture, reader = self.make_reader()
        profile = reader.locate()
        self.assertEqual(profile['class_address'], fixture.klass)
        self.assertEqual(profile['class_name'], 'Bobber')
        self.assertEqual(profile['namespace'], '')
        self.assertIn(profile['assembly'], ('Assembly-CSharp', 'Assembly-CSharp.dll'))
        self.assertEqual(profile['offsets'], fixture.offsets)
        self.assertEqual(reader.profile, profile)
        vtables = profile.get('vtable_addresses', [profile.get('vtable_address')])
        self.assertIn(fixture.vtable, vtables)
        self.assertTrue(profile['field_descriptors'])

    def test_offsets_come_from_descriptors_instead_of_sample_object_constants(self):
        offsets = dict(owner=104, active=112, fish_on_hook=113, fish_escaped=114,
                       native=24)
        fixture, reader = self.make_reader(MonoFixture(offsets, instance_size=128,
                                                     object_instance_size=32))
        self.assertEqual(reader.locate()['offsets'], offsets)
        rows = reader.refresh_instances()
        row = next(row for row in rows if row['address'] == fixture.address)
        self.assertTrue(row['read_ok'])
        self.assertEqual(row['native'], HEAP_BASE + 0x1c00)
        self.assertEqual(row['owner'], HEAP_BASE + 0x1800)

    def test_native_offset_must_fit_the_declaring_unity_object_size(self):
        fixture = MonoFixture(offsets={'native': 24}, object_instance_size=24)
        _fixture, reader = self.make_reader(fixture)
        with self.assertRaises(OSError):
            reader.locate()

    def test_matching_class_name_in_wrong_assembly_is_rejected(self):
        fixture = MonoFixture()
        wrong_dll = fixture.string('Unrelated.Game.dll')
        wrong_name = fixture.string('Unrelated.Game')
        fixture.reader.pack(fixture.image, '<Q', wrong_dll)
        fixture.reader.pack(fixture.image + 0x10, '<Q', wrong_name)
        _fixture, reader = self.make_reader(fixture)
        with self.assertRaises(OSError):
            reader.locate()

    def test_one_bool_descriptor_with_wrong_mono_type_is_rejected(self):
        fixture = MonoFixture()
        not_bool = META_BASE + 0x1a60
        fixture.make_type(not_bool, 0x08)
        fixture.reader.pack(fixture.fields + 2 * 32, '<Q', not_bool)
        _fixture, reader = self.make_reader(fixture)
        with self.assertRaises(OSError):
            reader.locate()

    def test_static_bool_fields_are_rejected_as_instance_offsets(self):
        fixture = MonoFixture()
        fixture.make_type(fixture.bool_type, 0x02, attrs=0x10)
        _fixture, reader = self.make_reader(fixture)
        with self.assertRaises(OSError):
            reader.locate()

    def test_adjacent_field_descriptor_with_a_different_parent_is_rejected(self):
        fixture = MonoFixture()
        fixture.reader.pack(fixture.fields + 3 * 32 + 16, '<Q', fixture.object_klass)
        _fixture, reader = self.make_reader(fixture)
        with self.assertRaises(OSError):
            reader.locate()

    def test_native_field_from_unrelated_object_class_is_rejected(self):
        fixture = MonoFixture()
        fixture.reader.pack(fixture.monobehaviour + 0x30, '<Q', 0)
        _fixture, reader = self.make_reader(fixture)
        with self.assertRaises(OSError):
            reader.locate()

    def test_two_independently_valid_bobber_classes_are_ambiguous(self):
        fixture = MonoFixture()
        second_klass = META_BASE + 0x3000
        second_fields = META_BASE + 0x3200
        second_runtime = META_BASE + 0x3400
        second_vtable = META_BASE + 0x3500
        fixture.make_class(second_klass, 'Bobber', '', parent=fixture.monobehaviour,
                           fields=second_fields, runtime=second_runtime)
        for index, (name, key, type_address) in enumerate([
                ('rodThrowable', 'owner', fixture.ref_type),
                ('active', 'active', fixture.bool_type),
                ('fishIsOnHook', 'fish_on_hook', fixture.bool_type),
                ('fishEscaped', 'fish_escaped', fixture.bool_type)]):
            fixture.make_field(second_fields + index * 32, name, type_address,
                               second_klass, fixture.offsets[key])
        fixture.reader.pack(second_runtime, '<H', 1)
        fixture.reader.pack(second_runtime + 8, '<Q', second_vtable)
        fixture.reader.pack(second_vtable, '<Q', second_klass)
        _fixture, reader = self.make_reader(fixture)
        with self.assertRaises(OSError):
            reader.locate()

    def test_refresh_returns_all_instances_without_choosing_first_candidate(self):
        fixture = MonoFixture()
        second = fixture.make_object(HEAP_BASE + 0x180, active=1, fish_on_hook=1,
                                     owner=HEAP_BASE + 0x1810)
        fixture.make_object(fixture.address, active=0)
        readonly_decoy = META_BASE + 0x4000
        fixture.make_object(readonly_decoy, active=1, fish_on_hook=1)
        _fixture, reader = self.make_reader(fixture)
        reader.locate()
        fixture.reader.region_calls.clear()
        rows = reader.refresh_instances()
        self.assertEqual({row['address'] for row in rows}, {fixture.address, second})
        self.assertTrue(all(row['read_ok'] and row['reason'] == 'ok' for row in rows))
        self.assertEqual({row['active'] for row in rows}, {0, 1})
        self.assertTrue(fixture.reader.region_calls)
        self.assertTrue(all(fixture.reader.region_calls), '对象扫描只枚举可写私有区域')

    def test_known_object_reads_do_not_enumerate_or_scan_regions_again(self):
        fixture, reader = self.make_reader()
        reader.locate()
        reader.refresh_instances()
        fixture.reader.region_calls.clear()
        fixture.reader.calls.clear()
        fixture.reader.pack(fixture.address + fixture.offsets['fish_on_hook'], '<B', 1)
        rows = reader.read_instances()
        self.assertEqual([row['address'] for row in rows], [fixture.address])
        self.assertEqual(rows[0]['fish_on_hook'], 1)
        self.assertTrue(rows[0]['read_ok'])
        self.assertEqual(fixture.reader.region_calls, [])
        self.assertTrue(fixture.reader.calls)
        self.assertTrue(all(size <= fixture.instance_size
                            for _address, size in fixture.reader.calls))

    def test_explicit_object_list_reads_only_requested_addresses(self):
        fixture = MonoFixture()
        second = fixture.make_object(HEAP_BASE + 0x180, fish_on_hook=1)
        _fixture, reader = self.make_reader(fixture)
        reader.locate()
        reader.refresh_instances()
        rows = reader.read_instances([second])
        self.assertEqual([row['address'] for row in rows], [second])
        self.assertEqual(rows[0]['fish_on_hook'], 1)

    def test_reused_object_with_changed_vtable_keeps_identity_changed_diagnostic(self):
        fixture, reader = self.make_reader()
        reader.locate()
        reader.refresh_instances()
        fixture.reader.pack(fixture.address, '<Q', META_BASE + 0x2900)
        row = reader.read_instances()[0]
        self.assertEqual(row['address'], fixture.address)
        self.assertFalse(row['read_ok'])
        self.assertEqual(row['reason'], 'identity_changed')

    def test_destroyed_native_object_keeps_no_native_diagnostic(self):
        fixture, reader = self.make_reader()
        reader.locate()
        reader.refresh_instances()
        fixture.reader.pack(fixture.address + fixture.offsets['native'], '<Q', 0)
        row = reader.read_instances()[0]
        self.assertFalse(row['read_ok'])
        self.assertEqual(row['reason'], 'no_native')
        self.assertEqual(row['native'], 0)

    def test_non_boolean_state_keeps_invalid_bool_diagnostic(self):
        for key in ('active', 'fish_on_hook', 'fish_escaped'):
            with self.subTest(field=key):
                fixture, reader = self.make_reader()
                reader.locate()
                reader.refresh_instances()
                fixture.reader.pack(fixture.address + fixture.offsets[key], '<B', 2)
                row = reader.read_instances()[0]
                self.assertFalse(row['read_ok'])
                self.assertEqual(row['reason'], 'invalid_bool')

    def test_failed_object_read_keeps_unreadable_diagnostic(self):
        fixture, reader = self.make_reader()
        reader.locate()
        reader.refresh_instances()
        fixture.reader.failed.append((fixture.address, fixture.address + fixture.instance_size))
        row = reader.read_instances()[0]
        self.assertFalse(row['read_ok'])
        self.assertEqual(row['reason'], 'unreadable')
        self.assertEqual(row['address'], fixture.address)

    def test_native_pointer_change_is_identity_change_until_refresh_validates_it(self):
        fixture, reader = self.make_reader()
        reader.locate()
        before = reader.refresh_instances()
        new_native = HEAP_BASE + 0x1d00
        fixture.reader.pack(fixture.address + fixture.offsets['native'], '<Q', new_native)
        row = reader.read_instances()[0]
        self.assertFalse(row['read_ok'])
        self.assertEqual(row['reason'], 'identity_changed')
        refreshed = next(row for row in reader.refresh_instances(before=before)
                         if row['address'] == fixture.address)
        self.assertTrue(refreshed['read_ok'])
        self.assertEqual(refreshed['native'], new_native)
        self.assertTrue(refreshed['identity_changed'])

    def test_refresh_prunes_missing_invalid_cache_but_keeps_found_or_still_valid_objects(self):
        with self.subTest(case='old_object_disappears_and_new_object_is_found'):
            fixture, reader = self.make_reader()
            reader.locate()
            before = reader.refresh_instances()
            old_address = fixture.address
            fixture.reader.pack(old_address, '<Q', 0)
            new_address = fixture.make_object(HEAP_BASE + 0x180)
            rows = reader.refresh_instances(before=before)
            old_row = next(row for row in rows if row['address'] == old_address)
            self.assertFalse(old_row['read_ok'])
            self.assertEqual(old_row['reason'], 'identity_changed')
            self.assertNotIn(old_address, reader._known)
            self.assertNotIn(old_address, reader._identities)
            fixture.reader.calls.clear()
            self.assertEqual([row['address'] for row in reader.read_instances()], [new_address])
            self.assertNotIn((old_address, fixture.instance_size), fixture.reader.calls)
            again = reader.refresh_instances(before=rows)
            self.assertEqual([row['address'] for row in again], [new_address])
            self.assertEqual(set(reader._known), {new_address})
            self.assertEqual(set(reader._identities), {new_address})

        with self.subTest(case='still_found_no_native_remains_a_diagnostic'):
            fixture, reader = self.make_reader()
            reader.locate()
            before = reader.refresh_instances()
            fixture.reader.pack(fixture.address + fixture.offsets['native'], '<Q', 0)
            rows = reader.refresh_instances(before=before)
            self.assertEqual(rows[0]['reason'], 'no_native')
            self.assertIn(fixture.address, reader._known)
            self.assertEqual(reader.read_instances()[0]['reason'], 'no_native')

        with self.subTest(case='scan_misses_but_point_read_is_valid'):
            fixture, reader = self.make_reader()
            reader.locate()
            before = reader.refresh_instances()
            with mock.patch.object(reader, '_instance_search', return_value=[]):
                rows = reader.refresh_instances(before=before)
            self.assertTrue(rows[0]['read_ok'])
            self.assertIn(fixture.address, reader._known)
            self.assertIn(fixture.address, reader._identities)

    def test_no_cast_change_in_known_region_falls_back_to_other_private_regions(self):
        fixture = MonoFixture()
        other_base = HEAP_BASE + 0x3000
        fixture.reader.maps[1] = (HEAP_BASE, 0x1000, True)
        fixture.reader.maps.append((other_base, 0x1000, True))
        _fixture, reader = self.make_reader(fixture)
        reader.locate()
        before = reader.refresh_instances()
        other = fixture.make_object(other_base + 0x80)
        fixture.reader.calls.clear()
        rows = reader.refresh_instances(before=before)
        self.assertEqual({row['address'] for row in rows}, {fixture.address, other})
        self.assertTrue(any(other_base <= address < other_base + 0x1000
                            for address, _size in fixture.reader.calls))
        self.assertEqual(fixture.reader.calls.count((HEAP_BASE, 0x1000)), 1,
                         '全量回退应跳过已经快速扫描的区域')

    def test_known_region_change_does_not_skip_new_instance_in_another_region(self):
        for change in ('new_address', 'became_active', 'changed_owner'):
            with self.subTest(change=change):
                fixture = MonoFixture()
                other_base = HEAP_BASE + 0x3000
                fixture.reader.maps[1] = (HEAP_BASE, 0x1000, True)
                fixture.reader.maps.append((other_base, 0x1000, True))
                if change == 'became_active':
                    fixture.make_object(fixture.address, active=0)
                _fixture, reader = self.make_reader(fixture)
                reader.locate()
                before = reader.refresh_instances()
                if change == 'new_address':
                    fixture.make_object(HEAP_BASE + 0x180)
                elif change == 'became_active':
                    fixture.reader.pack(fixture.address + fixture.offsets['active'], '<B', 1)
                else:
                    fixture.reader.pack(fixture.address + fixture.offsets['owner'], '<Q',
                                        HEAP_BASE + 0x1850)
                other = fixture.make_object(other_base + 0x80)
                fixture.reader.calls.clear()
                rows = reader.refresh_instances(before=before)
                expected = {fixture.address, HEAP_BASE + 0x180, other} if change == 'new_address' else {
                    fixture.address, other}
                self.assertEqual({row['address'] for row in rows}, expected)
                self.assertTrue(all(row['read_ok'] for row in rows))
                self.assertEqual(fixture.reader.calls.count((HEAP_BASE, 0x1000)), 1)
                self.assertEqual(fixture.reader.calls.count((other_base, 0x1000)), 1)

    def test_cancellation_before_locate_raises_oserror_without_reads(self):
        cancelled = [False]
        fixture, reader = self.make_reader(cancel=lambda: cancelled[0])
        cancelled[0] = True
        with self.assertRaises(OSError):
            reader.locate()
        self.assertEqual(fixture.reader.calls, [])

    def test_cancellation_between_metadata_blocks_raises_oserror_promptly(self):
        cancelled = [False]
        fixture, reader = self.make_reader(cancel=lambda: cancelled[0], chunk_size=64)
        fixture.reader.on_read = lambda _address, _size: cancelled.__setitem__(0, True)
        with self.assertRaises(OSError):
            reader.locate()
        self.assertLessEqual(len(fixture.reader.calls), 2)

    def test_name_and_name_pointer_cross_scan_block_boundaries(self):
        fixture = MonoFixture()
        # 非整齐的区域起点使对齐指针也横跨64字节读取边界。
        fixture.reader.maps[0] = (META_BASE + 0x0b, 0x6000 - 0x0b, False)
        name_address = fixture.string('fishIsOnHook', META_BASE + 0x49)
        fixture.reader.pack(fixture.fields + 2 * 32 + 8, '<Q', name_address)
        _fixture, reader = self.make_reader(fixture, chunk_size=64)
        self.assertEqual(reader.locate()['class_address'], fixture.klass)
        rows = reader.refresh_instances()
        self.assertIn(fixture.address, [row['address'] for row in rows if row['read_ok']])

    def test_failed_metadata_region_is_reported_even_when_valid_chain_remains_readable(self):
        fixture = MonoFixture()
        failed_base, failed_size = 0x960000000, 0x300
        fixture.reader.maps.append((failed_base, failed_size, False))
        fixture.reader.failed.append((failed_base, failed_base + failed_size))
        _fixture, reader = self.make_reader(fixture)
        try:
            profile = reader.locate()
        except OSError:
            # 若实现拒绝在读取不完整时认定唯一性，也必须留下失败范围证据。
            profile = None
        failures = [stats for stats in reader.scan_stats if stats['failed_bytes']]
        self.assertTrue(failures)
        self.assertTrue(all(stats['failed_bytes'] >= failed_size for stats in failures))
        self.assertTrue(any([failed_base, failed_size] in stats['failed_ranges']
                            for stats in failures))
        self.assertTrue(all(stats['read_bytes'] > 0 for stats in failures))
        if profile is not None:
            self.assertEqual(profile['class_address'], fixture.klass)
            self.assertEqual(profile['scan_stats'], reader.scan_stats)

    def test_failed_large_metadata_read_retries_pages_and_counts_only_bad_page(self):
        fixture = MonoFixture()
        bad_page = META_BASE + 0x4000
        fixture.reader.failed.append((bad_page, bad_page + 0x1000))
        fish_name = fixture.string('fishIsOnHook', META_BASE + 0x3fe0)
        native_name = fixture.string('m_CachedPtr', META_BASE + 0x5009)
        fixture.reader.pack(fixture.fields + 2 * 32 + 8, '<Q', fish_name)
        fixture.reader.pack(fixture.native_fields + 8, '<Q', native_name)
        _fixture, reader = self.make_reader(fixture)
        profile = reader.locate()
        self.assertEqual(profile['class_address'], fixture.klass)
        self.assertEqual(len(reader.scan_stats), 2)
        for stats in reader.scan_stats:
            with self.subTest(stage=stats['stage']):
                self.assertEqual(stats['failed_bytes'], 0x1000)
                self.assertEqual(stats['failed_range_count'], 1)
                self.assertGreaterEqual(stats['large_read_retries'], 1)
                self.assertFalse(stats['failed_ranges_truncated'])
                self.assertEqual(stats['failed_ranges'], [[bad_page, 0x1000]])
                self.assertEqual(stats['read_bytes'], stats['total_bytes'] - 0x1000)
        self.assertIn((META_BASE, 0x6000), fixture.reader.calls)
        self.assertIn((META_BASE + 0x3000, 0x1000), fixture.reader.calls)
        self.assertIn((META_BASE + 0x5000, 0x1000), fixture.reader.calls)

    def test_failed_range_list_is_capped_but_total_count_is_not_truncated(self):
        fixture = MonoFixture()
        failed_base = 0xa70000000
        failed_regions = [(failed_base + index * 0x2000, 0x1000) for index in range(40)]
        fixture.reader.maps.extend((base, size, False) for base, size in failed_regions)
        fixture.reader.failed.extend((base, base + size) for base, size in failed_regions)
        _fixture, reader = self.make_reader(fixture)
        hits = reader._scan(failed_regions, {'marker': b'controlled-marker\0'}, '受控失败页扫描')
        self.assertEqual(hits, {'marker': []})
        stats = reader.scan_stats[-1]
        self.assertEqual(stats['failed_bytes'], 40 * 0x1000)
        self.assertEqual(stats['failed_range_count'], 40)
        self.assertEqual(stats['failed_ranges'], [[base, size] for base, size in failed_regions[:32]])
        self.assertTrue(stats['failed_ranges_truncated'])

    def test_scan_size_limit_raises_with_explicit_limit_reached_statistics(self):
        fixture, reader = self.make_reader()
        with mock.patch.object(bobber_memory, 'MAX_SCAN_BYTES', 64):
            with self.assertRaisesRegex(OSError, '上限|范围|扫描'):
                reader.locate()
        self.assertTrue(reader.scan_stats)
        stats = reader.scan_stats[-1]
        self.assertTrue(stats['limit_reached'])
        self.assertEqual(stats['scan_limit_bytes'], 64)
        self.assertGreater(stats['total_bytes'], 64)
        self.assertEqual(stats['read_bytes'], 0)
        self.assertEqual(fixture.reader.calls, [])

    def test_progress_callback_receives_single_readable_string_messages(self):
        messages = []
        _fixture, reader = self.make_reader(progress=messages.append)
        reader.locate()
        self.assertTrue(messages)
        self.assertTrue(all(isinstance(message, str) and message.strip() for message in messages))

    def test_close_releases_underlying_reader(self):
        fixture, reader = self.make_reader()
        reader.close()
        self.assertTrue(fixture.reader.closed)

    # ---------------- v1.10 增量快速路径与缓存复用 ----------------

    def test_fast_refresh_point_reads_known_without_rescanning_seen_regions(self):
        fixture, reader = self.make_reader()
        reader.locate()
        reader.refresh_instances()
        fixture.reader.calls.clear()
        fixture.reader.region_calls.clear()
        fixture.reader.pack(fixture.address + fixture.offsets['fish_on_hook'], '<B', 1)
        rows = reader.refresh_instances(thorough=False)
        self.assertEqual([row['address'] for row in rows], [fixture.address])
        self.assertTrue(rows[0]['read_ok'])
        self.assertEqual(rows[0]['fish_on_hook'], 1)
        self.assertTrue(fixture.reader.region_calls, '快速路径仍会枚举当前可写区域')
        self.assertTrue(all(size <= fixture.instance_size
                            for _address, size in fixture.reader.calls),
                        '快速路径只点读对象，不重扫已见区域')

    def test_fast_refresh_scans_newly_mapped_regions(self):
        fixture = MonoFixture()
        other_base = HEAP_BASE + 0x3000
        fixture.reader.maps[1] = (HEAP_BASE, 0x1000, True)
        _fixture, reader = self.make_reader(fixture)
        reader.locate()
        reader.refresh_instances()
        fixture.reader.maps.append((other_base, 0x1000, True))
        other = fixture.make_object(other_base + 0x80)
        fixture.reader.calls.clear()
        rows = reader.refresh_instances(thorough=False)
        self.assertEqual({row['address'] for row in rows}, {fixture.address, other})
        self.assertTrue(any(other_base <= address < other_base + 0x1000
                            for address, _size in fixture.reader.calls),
                        '新出现的可写区域应被补扫')
        self.assertIn((other_base, 0x1000), reader._regions_seen)

    def test_fast_refresh_falls_back_to_full_scan_when_all_known_objects_die(self):
        fixture, reader = self.make_reader()
        reader.locate()
        reader.refresh_instances()
        fixture.reader.pack(fixture.address, '<Q', 0)
        rows = reader.refresh_instances(thorough=False)
        self.assertFalse(rows[0]['read_ok'])
        self.assertEqual(reader.scan_stats[-1]['stage'],
                         '刷新全部可写私有区域的 Bobber（已知区域优先）')

    def test_failed_pages_are_rescanned_by_fast_path_retry_ranges(self):
        fixture = MonoFixture()
        fixture.reader.maps[1] = (HEAP_BASE, 0x2000, True)
        failed_base = HEAP_BASE + 0x1800
        _fixture, reader = self.make_reader(fixture)
        reader.locate()
        fixture.reader.failed.append((failed_base, failed_base + 0x100))
        reader.refresh_instances()
        # 失败按 4KB 页记账：第二页整体记为失败页
        self.assertEqual(reader._retry_ranges, [(HEAP_BASE + 0x1000, 0x1000)])
        self.assertIn((HEAP_BASE, 0x2000), reader._regions_seen,
                      '带失败页的区域仍标记已扫，失败页由 retry 范围单独重扫')
        self.assertTrue(any(row['address'] == fixture.address and row['read_ok']
                            for row in reader.known_instances()),
                        '失败页之外的已知对象仍可点读')
        fixture.reader.failed.clear()
        fixture.reader.calls.clear()
        reader.refresh_instances(thorough=False)
        self.assertTrue(any(HEAP_BASE + 0x1000 <= address < HEAP_BASE + 0x2000
                            for address, size in fixture.reader.calls),
                        '失败页应进入快速路径的补扫范围')

    def test_adopt_profile_seeds_known_rows_for_fast_refresh(self):
        fixture, first = self.make_reader()
        profile = first.locate()
        first.refresh_instances()
        known = first.known_instances()
        first.close()
        fixture.reader.closed = False
        second = bobber_memory.BobberReader(123)
        self.assertTrue(second.open())
        self.addCleanup(second.close)
        adopted = second.adopt_profile(profile, known)
        self.assertEqual(adopted['class_address'], fixture.klass)
        fixture.reader.calls.clear()
        rows = second.refresh_instances(thorough=False)
        self.assertTrue(rows and rows[0]['read_ok'])
        self.assertTrue(all(size <= fixture.instance_size
                            for _address, size in fixture.reader.calls),
                        '缓存复用后快速路径只点读，不重扫元数据与区域')

    def test_cast_response_new_address_requires_active_and_nonzero_owner(self):
        base = dict(read_ok=True, address=1, vtable=2, native=3, owner=4, active=1,
                    fish_on_hook=0, fish_escaped=0)
        self.assertTrue(bobber_memory.cast_response(base, None))
        self.assertFalse(bobber_memory.cast_response(dict(base, active=0), None),
                         '空闲池对象（active=0）不算响应')
        self.assertFalse(bobber_memory.cast_response(dict(base, owner=0), None),
                         'owner 未知的新地址不算响应')
        self.assertFalse(bobber_memory.cast_response(dict(base, read_ok=False), None))

    def test_cast_response_known_address_requires_visible_change(self):
        row = dict(read_ok=True, address=1, vtable=2, native=3, owner=4, active=1,
                   fish_on_hook=0, fish_escaped=0)
        self.assertFalse(bobber_memory.cast_response(dict(row), row),
                         '与抛竿前完全一致的对象不算响应')
        self.assertTrue(bobber_memory.cast_response(dict(row, native=5), row))
        self.assertTrue(bobber_memory.cast_response(dict(row, owner=6), row))
        self.assertTrue(bobber_memory.cast_response(dict(row, active=1), dict(row, active=0)))

    def test_adopt_profile_rejects_dead_cached_layout(self):
        fixture, first = self.make_reader()
        profile = first.locate()
        known = first.known_instances()
        first.close()
        # 模拟进程已退出：类名与 vtable 回指失效
        fixture.reader.closed = False
        fixture.reader.data.clear()
        second = bobber_memory.BobberReader(123)
        self.assertTrue(second.open())
        self.addCleanup(second.close)
        with self.assertRaisesRegex(OSError, '失效'):
            second.adopt_profile(profile, known)


if __name__ == '__main__':
    unittest.main()
