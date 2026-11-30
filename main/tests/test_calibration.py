# -*- coding: utf-8 -*-
"""Targeted object calibration tests. All output stays in temporary folders."""
import copy
import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'code')))
import memory
import memory_calibration as calibration


def obj(address=100, owner=77, native=1000, hook=False, **changes):
    result = dict(address=address, vtable=500, native=native, owner=owner,
                  active=False, fish_on_hook=hook, fish_escaped=True,
                  read_ok=True, reason=None)
    result.update(changes)
    return result


class Backend(object):
    def __init__(self):
        self.profile = {'kind': 'controlled-test', 'resolution_chain': ['test metadata'],
                        'abi': 'unity-mono-x64-validated-v1', 'class_name': 'Bobber',
                        'assembly': 'Assembly-CSharp', 'instance_size': 80,
                        'offsets': {'native': 16, 'owner': 24, 'active': 32,
                                    'fish_on_hook': 33, 'fish_escaped': 34}}
        self.before = None
        self.cached = []
        self.calm = []
        self.bite = []
        self.calls = []
        self.on_read = None
        self.closed = False

    def open(self):
        self.calls.append('open')
        return True

    def locate(self):
        self.calls.append('locate')
        return self.profile

    def refresh_instances(self, before=None, thorough=False):
        self.calls.append(('refresh', copy.deepcopy(before)))
        self.cached = copy.deepcopy(self.calm)
        return copy.deepcopy(self.calm)

    def read_instances(self, addresses=None):
        self.calls.append(('read', addresses))
        before = self.cached if self.before is None else self.before
        result = copy.deepcopy(before if addresses is None else self.bite)
        if self.on_read is not None:
            self.on_read(addresses)
        return result

    def close(self):
        self.closed = True


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='raft_bobber_calibration_test_')
        self.addCleanup(self.temp.cleanup)
        self.pid_patch = mock.patch.object(memory, 'find_process_id', return_value=123)
        self.pid_patch.start()
        self.addCleanup(self.pid_patch.stop)
        self.path = os.path.join(self.temp.name, 'evidence.json')
        self.backend = Backend()
        self.session = calibration.ManualCalibration({}, 123, self.path, backend=self.backend)
        self.addCleanup(self.session.close)
        calibration._check_ready(self.session)

    def trial(self, calm, bite, before=None):
        self.backend.before = before or []
        self.backend.calm = calm
        self.backend.bite = bite
        self.session.before_trial()
        self.session._sample('calm')
        self.session._sample('bite')

    def report(self):
        with open(self.path, encoding='utf-8') as source:
            return json.load(source)

    def test_prepare_locates_once_and_exports_schema_two(self):
        calibration._check_ready(self.session)
        self.trial([obj()], [obj(hook=True)])
        report = self.report()
        self.assertEqual(self.backend.calls.count('locate'), 1)
        self.assertEqual(report['schema_version'], 2)
        self.assertEqual(report['profile']['resolution_chain'], ['test metadata'])
        self.assertFalse(report['verified'])
        self.assertFalse(report['auto_enable'])
        self.assertFalse(report['trials'][0]['calm']['objects'][0]['active'])
        self.assertTrue(report['trials'][0]['calm']['objects'][0]['fish_escaped'])
        self.assertEqual(self.session.valid_round_count, 1)
        self.assertFalse(os.path.exists(os.path.join(self.temp.name, 'main')),
                         '没有旧输出时不应创建归档目录')

    def test_calm_refreshes_instances_bite_only_reads_cached_trial_addresses(self):
        self.trial([obj(200, native=2000)], [obj(200, native=2000, hook=True)], [obj()])
        refresh = [call for call in self.backend.calls if isinstance(call, tuple) and call[0] == 'refresh']
        reads = [call for call in self.backend.calls if isinstance(call, tuple) and call[0] == 'read']
        self.assertEqual(refresh, [('refresh', None), ('refresh', [obj()])])
        self.assertEqual(reads, [('read', None), ('read', [200])])
        self.assertEqual(self.session.observed_object_count, 1)

    def test_fast_calm_without_response_resamples_thoroughly_in_same_round(self):
        # 第一轮正样本建立 _last_round_positive；第二轮快速点读拿不到响应证据
        # （受控对象无 active 翻转）时，必须同轮立即全量重采，而不是记一轮失败。
        self.trial([obj()], [obj(hook=True)])
        self.backend.calls.clear()
        self.backend.before = [obj()]
        self.session.before_trial()
        self.session._sample('calm')
        refreshes = [call for call in self.backend.calls
                     if isinstance(call, tuple) and call[0] == 'refresh']
        self.assertEqual(len(refreshes), 2, '无响应证据时同轮立即全量重采一次')
        self.assertEqual(self.session._calm_samples_done, 2)

    def test_same_owner_accumulates_six_independent_rounds_across_new_objects(self):
        for number in range(6):
            address, native = 200 + number * 16, 2000 + number
            self.trial([obj(address, native=native)], [obj(address, native=native, hook=True)])
        report = self.report()
        self.assertEqual(self.session.round_count, 6)
        self.assertEqual(self.session.valid_round_count, 6)
        self.assertEqual(self.session.candidate_count, 1)
        self.assertTrue(report['candidates'][0]['ready_for_review'])
        self.assertEqual(report['candidates'][0]['positive_round_count'], 6)
        self.assertTrue(self.session.ready_for_review)
        proposal = report['proposed_validation']
        self.assertFalse(proposal['approved'])
        self.assertEqual(proposal['validated_rounds'], 6)
        self.assertEqual(proposal['offsets'], self.backend.profile['offsets'])
        self.assertEqual(proposal['owner_hint'], {'process_id': 123, 'owner': 77})
        self.assertNotIn('address', proposal)

    def test_multiple_positive_objects_are_all_kept_and_mark_ambiguity(self):
        for _ in range(3):
            self.trial([obj(100), obj(200, owner=88)],
                       [obj(100, hook=True), obj(200, owner=88, hook=True)])
        report = self.report()
        self.assertEqual(len(report['candidates']), 2)
        self.assertTrue(all(trial['ambiguous'] for trial in report['trials']))
        self.assertFalse(any(row['ready_for_review'] for row in report['candidates']))
        self.assertTrue(self.session._stop.is_set())
        self.assertEqual(self.session.round_count, 3)
        self.assertIn('未得到可归属', self.session.stop_reason)

    def test_ambiguous_history_does_not_block_six_later_unique_positive_rounds(self):
        self.trial([obj(100), obj(200, owner=88)],
                   [obj(100, hook=True), obj(200, owner=88, hook=True)])
        for number in range(6):
            address = 300 + number * 16
            self.trial([obj(address, native=2000 + number)],
                       [obj(address, native=2000 + number, hook=True)])
        report = self.report()
        row = report['candidates'][0]
        self.assertEqual(row['ambiguous_rounds'], [1])
        self.assertEqual(row['positive_round_count'], 7)
        self.assertTrue(row['ready_for_review'])
        self.assertEqual(row['unique_positive_rounds'], [2, 3, 4, 5, 6, 7])
        self.assertEqual(row['validated_round_count'], 6)
        self.assertTrue(self.session.ready_for_review)
        self.assertEqual(report['proposed_validation']['validated_rounds'], 6)
        self.assertFalse(report['proposed_validation']['approved'])
        self.assertTrue(report['trials'][0]['ambiguous'])
        self.assertTrue(all(trial['diagnostic_only'] for trial in report['trials']))

    def test_owner_zero_never_becomes_a_review_candidate(self):
        for _ in range(3):
            self.trial([obj(owner=0)], [obj(owner=0, hook=True)])
        report = self.report()
        self.assertEqual(report['candidates'], [])
        self.assertTrue(report['candidate_history'][0]['diagnostic_only'])
        self.assertTrue(self.session._stop.is_set())
        self.assertEqual(self.session.round_count, 3)
        self.assertIn('未得到可归属', self.session.stop_reason)

    def test_rejections_distinguish_identity_owner_read_and_missing_hook(self):
        cases = [('identity_changed', obj(native=9999, hook=True)),
                 ('owner_changed', obj(owner=88, hook=True)),
                 ('read_failed', obj(read_ok=False, reason='page unreadable')),
                 ('on_hook_not_observed', obj(hook=False))]
        for reason, bite in cases:
            with self.subTest(reason=reason):
                backend = Backend()
                session = calibration.ManualCalibration({}, 123,
                    os.path.join(self.temp.name, reason + '.json'), backend=backend)
                self.addCleanup(session.close)
                backend.calm, backend.bite = [obj()], [bite]
                session.prepare()
                session.before_trial()
                session._sample('calm')
                session._sample('bite')
                self.assertIn(reason, session.trials[-1]['comparisons'][0]['reasons'])

    def test_last_nonempty_evidence_survives_three_failed_rounds(self):
        self.trial([obj()], [obj(hook=True)])
        for _ in range(3):
            self.trial([obj()], [obj(hook=False)])
        report = self.report()
        self.assertEqual(report['candidates'], [])
        self.assertEqual(len(report['trials']), 4)
        self.assertEqual(report['last_nonempty_candidates']['rows'][0]['owner'], 77)
        self.assertTrue(report['last_nonempty_candidates']['diagnostic_only'])
        self.assertFalse(report['last_nonempty_candidates']['rows'][0]['current'])
        self.assertFalse(report['last_nonempty_candidates']['rows'][0]['ready_for_review'])
        self.assertTrue(report['last_nonempty_objects']['diagnostic_only'])
        self.assertIn('\u8fde\u7eed3\u8f6e', self.session.stop_reason)

    def test_capture_callback_precedes_analysis_and_preserves_pre_hook_bytes(self):
        events = []
        self.backend.calm, self.backend.bite = [obj()], [obj(hook=True)]
        self.session.before_trial()
        self.session._sample('calm')
        original = self.session._analyze_trial

        def captured(label, seconds):
            events.append('hook')
            self.backend.bite[0]['fish_on_hook'] = False

        def analyze(trial):
            events.append('analysis')
            return original(trial)

        self.session.on_captured = captured
        self.session._analyze_trial = analyze
        self.session._sample('bite')
        self.assertEqual(events, ['hook', 'analysis'])
        self.assertTrue(self.session.trials[0]['bite']['objects'][0]['fish_on_hook'])
        self.assertEqual(self.session.valid_round_count, 1)

    def test_cancel_after_read_skips_hook_and_preserves_observation(self):
        self.backend.calm, self.backend.bite = [obj()], [obj(hook=True)]
        self.session.before_trial()
        self.session._sample('calm')
        callback = mock.Mock()
        self.session.on_captured = callback
        self.backend.on_read = lambda addresses: self.session.request_stop()
        self.session._sample('bite')
        callback.assert_not_called()
        self.session.close()
        self.assertTrue(self.report()['trials'][0]['bite']['objects'][0]['fish_on_hook'])
        self.assertIsNone(self.session.error)

    def test_prepare_reports_progress_without_creating_candidate_output(self):
        backend = Backend()
        path = os.path.join(self.temp.name, 'not-sampled.json')
        session = calibration.ManualCalibration({}, 123, path, backend=backend)
        self.addCleanup(session.close)
        progress = []
        session.on_progress = progress.append
        session.prepare()
        self.assertGreaterEqual(len(progress), 2)
        self.assertFalse(os.path.exists(path))

    def test_initial_discovery_populates_first_before_and_survives_no_trial_exit(self):
        backend = Backend()
        existing = obj(400, native=4000)
        backend.calm = [existing]
        path = os.path.join(self.temp.name, 'initial-discovery.json')
        session = calibration.ManualCalibration({}, 123, path, backend=backend)
        self.addCleanup(session.close)
        calibration._check_ready(session)
        backend.calm = [obj(500, native=5000)]
        session.before_trial()
        self.assertEqual(session.trials[0]['before']['objects'], [existing])
        self.assertEqual(len([call for call in backend.calls if isinstance(call, tuple)
                              and call[0] == 'refresh']), 1)
        session.close()
        with open(path, encoding='utf-8') as source:
            report = json.load(source)
        self.assertEqual(report['initial_objects'], [existing])
        self.assertEqual(report['round_count'], 0)
        self.assertIsNone(report['proposed_validation'])

    def test_prepare_only_exit_saves_initial_diagnostic_without_rounds(self):
        backend = Backend()
        backend.calm = [obj(600, native=6000)]
        path = os.path.join(self.temp.name, 'prepare-only.json')
        session = calibration.ManualCalibration({}, 123, path, backend=backend)
        self.addCleanup(session.close)
        calibration._check_ready(session)
        session.close()
        with open(path, encoding='utf-8') as source:
            report = json.load(source)
        self.assertEqual(report['initial_objects'], [obj(600, native=6000)])
        self.assertEqual(report['round_count'], 0)
        self.assertFalse(report['verified'])
        self.assertIsNone(report['proposed_validation'])

    def test_initial_refresh_failure_preserves_profile_and_scan_diagnostics(self):
        backend = Backend()
        backend.scan_stats = [{'stage': 'initial_objects', 'read_failed_bytes': 4096}]
        backend.refresh_instances = mock.Mock(side_effect=OSError('initial discovery failed'))
        path = os.path.join(self.temp.name, 'initial-failure.json')
        session = calibration.ManualCalibration({}, 123, path, backend=backend)
        self.addCleanup(session.close)
        with self.assertRaises(OSError):
            calibration._check_ready(session)
        with open(path, encoding='utf-8') as source:
            report = json.load(source)
        self.assertEqual(report['profile']['class_name'], 'Bobber')
        self.assertEqual(report['scan_statistics']['scan_stats'], backend.scan_stats)
        self.assertIn('initial discovery failed', report['error'])

    def test_incomplete_profile_cannot_propose_validation(self):
        for _ in range(6):
            self.trial([obj()], [obj(hook=True)])
        self.backend.profile['offsets'].pop('native')
        self.session._export()
        self.assertFalse(self.session.ready_for_review)
        self.assertIsNone(self.report()['proposed_validation'])

    def test_output_write_probe_precedes_expensive_prepare(self):
        with mock.patch.object(self.session, 'prepare') as prepare, \
                mock.patch.object(calibration.tempfile, 'NamedTemporaryFile',
                                  side_effect=PermissionError('output not writable')):
            with self.assertRaises(PermissionError):
                calibration._check_ready(self.session)
        prepare.assert_not_called()

    def test_failed_locate_preserves_scan_statistics_list(self):
        backend = Backend()
        backend.profile = {}
        backend.scan_stats = [{'stage': 'metadata', 'truncated': True, 'read_failed_bytes': 4096}]
        backend.locate = mock.Mock(side_effect=OSError('metadata not resolved'))
        path = os.path.join(self.temp.name, 'failed-locate.json')
        session = calibration.ManualCalibration({}, 123, path, backend=backend)
        self.addCleanup(session.close)
        with self.assertRaises(OSError):
            calibration._check_ready(session)
        with open(path, encoding='utf-8') as source:
            report = json.load(source)
        self.assertEqual(report['scan_statistics']['scan_stats'], backend.scan_stats)
        self.assertFalse(report['verified'])

    def test_backend_identity_and_native_failures_keep_specific_reasons(self):
        for reason in ('identity_changed', 'no_native', 'invalid_native', 'invalid_bool', 'invalid_owner'):
            row = calibration.ManualCalibration._comparison(obj(), obj(read_ok=False, reason=reason))
            self.assertIn('read_failed', row['reasons'])
            self.assertIn(reason, row['reasons'])

    def test_controlled_native_selftest_uses_only_temporary_output(self):
        with mock.patch.object(calibration.config, 'project_root',
                               side_effect=AssertionError('selftest must use temp output')):
            self.assertTrue(calibration.selftest_calibration())

    def test_waiting_observations_keep_only_changes_without_rounds_or_callbacks(self):
        self.backend.calm = [obj()]
        self.session.before_trial()
        self.session._sample('calm')
        callback = mock.Mock()
        self.session.on_captured = callback
        self.backend.bite = [obj()]
        self.session.observe_waiting()
        self.assertEqual(self.session.trials[0]['observations'], [])
        self.backend.bite = [obj(hook=True)]
        self.session.observe_waiting()
        self.session.observe_waiting()
        self.backend.bite = [obj(hook=False)]
        self.session.observe_waiting()
        observations = self.report()['trials'][0]['observations']
        self.assertEqual([row['objects'][0]['fish_on_hook'] for row in observations], [True, False])
        self.assertEqual(self.session.round_count, 0)
        self.assertEqual(self.session.valid_round_count, 0)
        callback.assert_not_called()
        self.assertEqual(len([call for call in self.backend.calls if isinstance(call, tuple)
                              and call[0] == 'refresh']), 2)

    def test_waiting_read_failure_is_preserved_and_stops_without_hook(self):
        self.backend.calm = [obj()]
        self.session.before_trial()
        self.session._sample('calm')
        callback = mock.Mock()
        self.session.on_captured = callback
        self.backend.bite = [obj(read_ok=False, reason='unreadable')]
        self.session.observe_waiting()
        self.assertTrue(self.session._stop.is_set())
        self.assertFalse(self.report()['trials'][0]['observations'][-1]['objects'][0]['read_ok'])
        callback.assert_not_called()
        calls_before = len(self.backend.calls)
        self.session.observe_waiting()
        self.assertEqual(len(self.backend.calls), calls_before)

    def test_dead_calm_diagnostic_does_not_block_a_new_valid_object(self):
        dead = obj(100, read_ok=False, reason='no_native', native=0)
        self.backend.calm = [dead, obj(200)]
        self.session.before_trial()
        self.session._sample('calm')
        self.backend.bite = [obj(200, hook=True)]
        self.session.observe_waiting()
        self.assertFalse(self.session._stop.is_set())
        self.assertEqual(self.backend.calls[-1], ('read', [200]))
        self.assertEqual(self.report()['trials'][0]['calm']['objects'][0], dead)
        self.backend.bite = [dead, obj(200, hook=True)]
        self.session._sample('bite')
        self.assertEqual(self.backend.calls[-1], ('read', [100, 200]))
        self.assertEqual(len(self.report()['trials'][0]['bite']['objects']), 2)
        self.assertEqual(self.session.valid_round_count, 1)

    def test_partial_waiting_target_failure_continues_with_other_valid_target(self):
        self.backend.calm = [obj(100), obj(200, owner=88)]
        self.session.before_trial()
        self.session._sample('calm')
        self.backend.bite = [obj(100, read_ok=False, reason='unreadable'), obj(200, owner=88, hook=True)]
        summary = self.session.observe_waiting()
        self.assertFalse(self.session._stop.is_set())
        self.assertIsNotNone(summary)
        report = self.report()
        self.assertFalse(report['trials'][0]['observations'][-1]['objects'][0]['read_ok'])
        self.assertTrue(any(row['reason'] == 'read_failed' for row in report['rejections']))

    def test_no_valid_calm_target_stops_without_reading_invalid_rows_again(self):
        self.backend.calm = [obj(read_ok=False, reason='no_native', native=0)]
        self.session.before_trial()
        self.session._sample('calm')
        calls = len(self.backend.calls)
        self.session.observe_waiting()
        self.assertTrue(self.session._stop.is_set())
        self.assertEqual(len(self.backend.calls), calls)

    def test_existing_evidence_is_archived_as_exact_bytes_once(self):
        original = b'\xef\xbb\xbf{\r\n "schema_version": 1, "old_evidence": true\r\n}\r\n'
        with open(self.path, 'wb') as output:
            output.write(original)
        self.trial([obj()], [obj(hook=True)])
        self.session.close()
        self.session.close()
        previous = self.report()['previous_evidence']
        archived = os.path.join(self.temp.name, *previous['path'].split('/'))
        with open(archived, 'rb') as source:
            self.assertEqual(source.read(), original)
        self.assertEqual(previous['sha256'], hashlib.sha256(original).hexdigest())
        self.assertEqual(len(os.listdir(os.path.dirname(archived))), 1)

    def test_archive_failure_does_not_overwrite_original_evidence(self):
        original = b'{"important": "original"}'
        with open(self.path, 'wb') as output:
            output.write(original)
        native_open = open

        def guarded_open(path, mode='r', *args, **kwargs):
            if mode == 'xb':
                raise PermissionError('controlled archive denied')
            return native_open(path, mode, *args, **kwargs)

        with mock.patch('memory_calibration.open', side_effect=guarded_open, create=True):
            self.assertFalse(self.session.before_trial())
            self.session.close()
        with open(self.path, 'rb') as source:
            self.assertEqual(source.read(), original)
        self.assertIsNotNone(self.session.error)


if __name__ == '__main__':
    unittest.main()
