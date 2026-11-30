# -*- coding: utf-8 -*-
"""依据已验证元数据定位浮标对象，保留逐竿原始证据；不自动确认或改配置。"""
import copy
import ctypes
import datetime
import hashlib
import json
import os
import tempfile
import threading
import time

import bobber_memory
import config
import memory
import winput


def _now():
    return datetime.datetime.now().isoformat(timespec='milliseconds')


class ManualCalibration(object):
    def __init__(self, cfg, pid, output_path=None, on_captured=None, backend=None):
        self.cfg = copy.deepcopy(cfg)
        self.pid = int(pid)
        self.names = self.cfg.get('fishing', {}).get('memory', {}).get('process_names') or \
            self.cfg.get('game_window', {}).get('process_names', ['Raft'])
        self.output_path = output_path or os.path.join(config.project_root(), '内存特征候选.json')
        self.on_captured = on_captured
        self.on_progress = None
        self.backend = backend
        self._stop = threading.Event()
        self._prepared = False
        self._closed = False
        self._profile = {}
        self._initial_snapshot = None
        self._scan_statistics = {}
        self._trials = []
        self._current_trial = None
        self._groups = {}
        self._current_keys = set()
        self._rejections = []
        self._last_nonempty_objects = None
        self._last_nonempty_candidates = None
        self._last_observation_signature = None
        self._previous_evidence = None
        self._archive_checked = False
        self._output_blocked = False
        self._no_positive_rounds = 0
        self._calm_samples_done = 0
        self._last_round_positive = True
        self.auto_validation = None
        settings = self.cfg.get('memory_calibration', {}) or {}
        self.max_unmatched_rounds = settings.get('max_unmatched_rounds', 3)
        if isinstance(self.max_unmatched_rounds, bool) or \
                not isinstance(self.max_unmatched_rounds, int) or self.max_unmatched_rounds <= 0:
            raise ValueError('memory_calibration.max_unmatched_rounds 必须是正整数')
        self.error = None
        self.stop_reason = None

    @property
    def profile(self):
        return copy.deepcopy(self._profile)

    @property
    def trials(self):
        return copy.deepcopy(self._trials)

    @property
    def round_count(self):
        return sum(bool(trial.get('analysis_done')) for trial in self._trials)

    @property
    def valid_round_count(self):
        return sum(bool(trial.get('positive_owners')) and not trial.get('ambiguous', False)
                   for trial in self._trials)

    @property
    def candidate_count(self):
        return len(self._candidate_rows(current_only=True))

    @property
    def observed_object_count(self):
        if self._current_trial is None:
            return 0
        return len((self._current_trial.get('calm') or {}).get('objects', []))

    @property
    def ready_for_review(self):
        return self._proposed_validation() is not None

    def process_matches(self):
        return memory.find_process_id(self.names) == self.pid

    def _key(self, name, fallback):
        """提示语用的键位显示名（从配置动态生成，改键后提示跟着变）。"""
        vk = (self.cfg.get('hotkeys') or {}).get(name)
        return winput.key_name(vk) if vk is not None else fallback

    def _cancelled(self):
        return self._stop.is_set()

    def request_stop(self, reason='用户退出'):
        if not self._stop.is_set() or self.stop_reason is None:
            self.stop_reason = reason
        self._stop.set()

    def _progress(self, detail):
        if self._cancelled():
            return
        print('[定向校准] %s' % detail)
        if self.on_progress is not None:
            self.on_progress(str(detail))

    def _check_process(self):
        if self._cancelled():
            raise OSError(self.stop_reason or '校准已取消')
        if not self.process_matches():
            raise OSError('游戏进程退出或 PID 变化；本轮证据不可跨进程使用')

    def _backend_evidence(self):
        if self.backend is None:
            return
        profile = getattr(self.backend, 'profile', None)
        if isinstance(profile, dict) and profile:
            self._profile = copy.deepcopy(profile)
        for attribute in ('statistics', 'stats', 'scan_statistics', 'scan_stats'):
            value = getattr(self.backend, attribute, None)
            if isinstance(value, (dict, list)):
                self._scan_statistics[attribute] = copy.deepcopy(value)

    def prepare(self):
        if self._prepared:
            self._check_process()
            return self.profile
        self._check_process()
        if self.backend is None:
            from bobber_memory import BobberReader
            self.backend = BobberReader(self.pid, cancel=self._cancelled, progress=self._progress)
        self._progress('定位 Mono 元数据与浮标类型，请稍候')
        try:
            if not self.backend.open():
                raise OSError('无法打开游戏只读进程')
            profile = self.backend.locate()
            self._check_process()
            if not isinstance(profile, dict) or not profile:
                raise OSError('浮标类型及字段元数据未通过验证')
            self._profile = copy.deepcopy(profile)
            self._progress('建立抛竿前对象缓存，请稍候')
            started, marked_at = time.monotonic(), _now()
            initial = self.backend.refresh_instances(before=None)
            self._initial_snapshot = self._snapshot('initial', initial, started, marked_at)
            self._check_process()
        except Exception as exc:
            self._backend_evidence()
            if not self._cancelled():
                self._record_failure('prepare', exc)
                self._export()
            raise
        self._profile = copy.deepcopy(profile)
        self._backend_evidence()
        self._prepared = True
        self._progress('浮标类型与字段解析完成；等待 %s 试钓' % self._key('fishing', 'F7'))
        return self.profile

    @staticmethod
    def _snapshot(label, objects, started, marked_at):
        return {'label': label, 'marked_at': marked_at, 'captured_at': _now(),
                'read_seconds': round(time.monotonic() - started, 6),
                'objects': copy.deepcopy(list(objects or []))}

    def _remember_objects(self, trial, snapshot):
        if snapshot['objects']:
            self._last_nonempty_objects = {
                'diagnostic_only': True, 'not_current_evidence': True,
                'trial_id': trial['trial_id'], 'sample': copy.deepcopy(snapshot)}

    def before_trial(self):
        """抛竿输入前点读缓存对象；下一次 calm 必须重新发现本竿对象。"""
        if self._cancelled():
            return False
        trial = {'trial_id': len(self._trials) + 1, 'pid': self.pid,
                 'diagnostic_only': True, 'started_at': _now(), 'before': None,
                 'calm': None, 'bite': None, 'comparisons': [], 'positive_owners': [],
                 'observations': [],
                 'ambiguous': False, 'analysis_done': False, 'status': 'before_trial'}
        if self._current_trial is not None and not self._current_trial.get('analysis_done'):
            self._current_trial['status'] = 'abandoned_by_new_trial'
        self._trials.append(trial)
        self._current_trial = trial
        self._current_keys = set()
        self._last_observation_signature = None
        started, marked_at = time.monotonic(), _now()
        try:
            self.prepare()
            objects = self.backend.read_instances()
            snapshot = self._snapshot('before', objects, started, marked_at)
            trial['before'] = snapshot
            self._remember_objects(trial, snapshot)
            self._check_process()
            self._backend_evidence()
            return self._export()
        except Exception as exc:
            if self._cancelled():
                trial['status'] = 'cancelled_before_trial'
            else:
                self._record_failure('before', exc)
            self._export()
            return False

    def _record_failure(self, stage, exc):
        self.error = str(exc)
        self._rejections.append({'trial_id': (self._current_trial or {}).get('trial_id'),
                                 'stage': stage, 'reason': 'backend_error', 'detail': str(exc),
                                 'time': _now()})
        self.request_stop('定向校准失败: %s' % exc)
        print('[定向校准] %s' % self.stop_reason)

    def _sample(self, label):
        started, marked_at = time.monotonic(), _now()
        trial = self._current_trial
        try:
            if self._cancelled():
                return False
            if label not in ('calm', 'bite'):
                raise ValueError('未知校准标签: %s' % label)
            if label == 'calm' and (trial is None or trial.get('bite') is not None):
                if not self.before_trial():
                    return False
                trial = self._current_trial
                started, marked_at = time.monotonic(), _now()
            if trial is None or (label == 'bite' and trial.get('calm') is None):
                self._rejections.append({'trial_id': (trial or {}).get('trial_id'),
                                         'stage': label, 'reason': 'calm_not_observed',
                                         'time': _now()})
                print('[定向校准] 请先按 %s 试钓或 %s 采集平静对象。'
                      % (self._key('fishing', 'F7'), self._key('calm', 'F9')))
                self._export()
                return False
            if trial.get(label) is not None:
                print('[定向校准] 本竿 %s 已采样；请按 %s 开始下一竿。'
                      % (label, self._key('fishing', 'F7')))
                return False
            self._check_process()
            if label == 'calm':
                before = (trial.get('before') or {}).get('objects', [])
                # 首次平静采样必全量；之后走增量点读，若拿不到相对抛竿前的
                # 响应证据（新地址/身份变化/active 翻转），同轮立即全量重采，
                # 避免把“没扫到新对象”误记成一轮无正样本。
                fast = self._calm_samples_done > 0 and self._last_round_positive
                objects = self.backend.refresh_instances(
                    before=copy.deepcopy(before), thorough=not fast)
                self._calm_samples_done += 1
                if fast and not self._has_response(objects, before):
                    self._progress('增量点读未发现本竿响应证据，本轮改全量扫描')
                    objects = self.backend.refresh_instances(
                        before=copy.deepcopy(before), thorough=True)
            else:
                addresses = [item['address'] for item in trial['calm']['objects']
                             if item.get('address') is not None]
                objects = self.backend.read_instances(addresses=addresses)
            snapshot = self._snapshot(label, objects, started, marked_at)
            trial[label] = snapshot
            trial['status'] = label + '_captured'
            self._remember_objects(trial, snapshot)
            self._backend_evidence()
            self._check_process()
            if self.on_captured is not None:
                self.on_captured(label, snapshot['read_seconds'])
            if self._cancelled():
                trial['status'] = 'cancelled_after_read'
                self._export()
                return False
            if label == 'bite':
                self._analyze_trial(trial)
            else:
                trial['status'] = 'waiting_for_bite'
                self._last_observation_signature = self._observation_signature(snapshot['objects'])
            snapshot['analysis_finished_at'] = _now()
            snapshot['seconds'] = round(time.monotonic() - started, 6)
            if not self._export():
                return False
            print('[定向校准] %s采样完成：读取 %.3f 秒，%d 轮，正样本 %d 轮，'
                  '对象 %d 个，候选 owner %d 个。'
                  % ('平静' if label == 'calm' else '咬钩', snapshot['read_seconds'],
                     self.round_count, self.valid_round_count,
                     self.observed_object_count, self.candidate_count))
            return True
        except Exception as exc:
            if self._cancelled():
                if trial is not None:
                    trial['status'] = 'cancelled_after_read'
            else:
                self._record_failure(label, exc)
            self._export()
            return False

    @staticmethod
    def _has_response(objects, before):
        """平静采样是否包含相对抛竿前的本竿响应证据（与钓鱼选对象同口径）。"""
        previous = {row.get('address'): row for row in before
                    if isinstance(row, dict) and row.get('address') is not None}
        return any(bobber_memory.cast_response(row, previous.get(row.get('address')))
                   for row in (objects or []))

    @staticmethod
    def _observation_signature(objects):
        fields = ('address', 'vtable', 'native', 'owner', 'active', 'fish_on_hook',
                  'fish_escaped', 'read_ok', 'reason')
        rows = [{field: item.get(field) for field in fields} for item in objects]
        rows.sort(key=lambda item: int(item.get('address') or 0))
        return json.dumps(rows, sort_keys=True, separators=(',', ':'))

    def observe_waiting(self):
        """等候时只点读本竿对象；状态变化才存档，不贴标签、不计轮、不调用收竿。"""
        trial = self._current_trial
        if self._cancelled() or trial is None or trial.get('calm') is None or trial.get('bite') is not None:
            return None
        started, marked_at = time.monotonic(), _now()
        try:
            self._check_process()
            addresses = [item['address'] for item in trial['calm']['objects']
                         if item.get('read_ok') and item.get('address') is not None]
            if not addresses:
                raise OSError('本竿平静采样未发现有效对象，原始无效对象已保留')
            objects = self.backend.read_instances(addresses=addresses)
            if self._cancelled():
                return None
            observed = {item.get('address') for item in objects}
            objects = list(objects) + [{'address': address, 'read_ok': False,
                                       'reason': 'missing_cached_object'}
                                      for address in addresses if address not in observed]
            snapshot = self._snapshot('observation', objects, started, marked_at)
            self._check_process()
            signature = self._observation_signature(snapshot['objects'])
            failed = [item for item in objects if not item.get('read_ok')]
            valid = [item for item in objects if item.get('read_ok') and item.get('address') in addresses]
            if signature != self._last_observation_signature:
                trial['observations'].append(snapshot)
                self._last_observation_signature = signature
                self._remember_objects(trial, snapshot)
                for item in failed:
                    self._rejections.append({'trial_id': trial['trial_id'], 'stage': 'observation',
                        'address': item.get('address'), 'reason': 'read_failed',
                        'backend_reason': item.get('reason')})
                if not self._export():
                    return None
            if not valid:
                raise OSError('本竿有效观测目标已全部失效: %s' % ', '.join(
                    sorted({str(item.get('reason') or 'read_failed') for item in failed})))
            hooks = sum(bool(item.get('fish_on_hook')) for item in valid)
            return '等候观测：有效对象 %d/%d 个，上钩字段 %d 个%s；%s 标记并收竿' % (
                len(valid), len(addresses), hooks, '（多对象，待人工标记）' if len(valid) > 1 else '',
                    self._key('bite', 'F10'))
        except Exception as exc:
            if not self._cancelled():
                self._record_failure('observation', exc)
                self._export()
            return None

    @staticmethod
    def _comparison(calm, bite):
        reasons = []
        if not calm.get('read_ok') or bite is None or not bite.get('read_ok'):
            reasons.append('read_failed')
            for item in (calm, bite):
                reason = (item or {}).get('reason')
                if reason in ('identity_changed', 'no_native', 'invalid_native',
                              'invalid_owner', 'invalid_bool') and reason not in reasons:
                    reasons.append(reason)
        if bite is not None and calm.get('read_ok') and bite.get('read_ok'):
            if not calm.get('vtable') or not calm.get('native'):
                reasons.append('identity_invalid')
            if (calm.get('vtable'), calm.get('native')) != (bite.get('vtable'), bite.get('native')):
                reasons.append('identity_changed')
            if calm.get('owner') != bite.get('owner'):
                reasons.append('owner_changed')
            if calm.get('fish_on_hook') not in (False, 0):
                reasons.append('calm_on_hook')
            if bite.get('fish_on_hook') not in (True, 1):
                reasons.append('on_hook_not_observed')
        return {'address': calm.get('address'), 'calm': copy.deepcopy(calm),
                'bite': copy.deepcopy(bite), 'positive': not reasons, 'reasons': reasons}

    @staticmethod
    def _group_key(item):
        owner = int(item.get('owner') or 0)
        if owner:
            return 'owner:%d' % owner
        return 'object:%s:%s:%s' % (item.get('address'), item.get('vtable'), item.get('native'))

    def _analyze_trial(self, trial):
        bites = {}
        for item in trial['bite']['objects']:
            bites.setdefault(item.get('address'), []).append(item)
        comparisons = []
        calm_addresses = {item.get('address') for item in trial['calm']['objects']}
        for calm in trial['calm']['objects']:
            matches = bites.get(calm.get('address'), [])
            comparison = self._comparison(calm, matches[0] if len(matches) == 1 else None)
            if len(matches) > 1:
                comparison['reasons'].append('duplicate_bite_address')
                comparison['positive'] = False
            comparisons.append(comparison)
        for bite in trial['bite']['objects']:
            if bite.get('address') not in calm_addresses:
                comparisons.append({'address': bite.get('address'), 'calm': None,
                    'bite': copy.deepcopy(bite), 'positive': False,
                    'reasons': ['calm_not_observed']})
        if not comparisons:
            comparisons.append({'address': None, 'calm': None, 'bite': None,
                                'positive': False, 'reasons': ['no_objects_observed']})
        trial['comparisons'] = comparisons
        positives = [row for row in comparisons if row['positive']]
        trial['ambiguous'] = len(positives) > 1
        trial['positive_owners'] = sorted({int(row['calm'].get('owner') or 0)
                                          for row in positives if row['calm'].get('owner')})
        self._last_round_positive = bool(trial['positive_owners']) and not trial['ambiguous']
        trial['analysis_done'] = True
        trial['status'] = 'ambiguous' if trial['ambiguous'] else ('positive' if positives else 'no_positive')
        self._current_keys = set()
        for row in positives:
            item = row['calm']
            key = self._group_key(item)
            owner = int(item.get('owner') or 0)
            group = self._groups.setdefault(key, {'key': key, 'pid': self.pid, 'owner': owner,
                    'diagnostic_only': True, 'field': 'fish_on_hook',
                    'positive_rounds': [], 'ambiguous_rounds': [], 'observations': []})
            if trial['trial_id'] not in group['positive_rounds']:
                group['positive_rounds'].append(trial['trial_id'])
            if trial['ambiguous'] and trial['trial_id'] not in group['ambiguous_rounds']:
                group['ambiguous_rounds'].append(trial['trial_id'])
            group['observations'].append({'trial_id': trial['trial_id'],
                'address': item.get('address'), 'vtable': item.get('vtable'),
                'native': item.get('native'), 'owner': owner, 'calm': False, 'bite': True})
            self._current_keys.add(key)
        if trial['positive_owners'] and not trial['ambiguous']:
            self._no_positive_rounds = 0
        else:
            self._no_positive_rounds += 1
        for row in comparisons:
            for reason in row['reasons']:
                self._rejections.append({'trial_id': trial['trial_id'], 'stage': 'pair_analysis',
                    'address': row.get('address'), 'reason': reason,
                    'backend_reason': (row.get('bite') or row.get('calm') or {}).get('reason')})
        rows = self._candidate_rows(current_only=True)
        if rows:
            historical = copy.deepcopy(rows)
            for row in historical:
                row['historical_ready_for_review'] = row['ready_for_review']
                row['current'] = False
                row['ready_for_review'] = False
            self._last_nonempty_candidates = {'diagnostic_only': True, 'not_current_evidence': True,
                                              'trial_id': trial['trial_id'], 'rows': historical}
        if self._no_positive_rounds >= self.max_unmatched_rounds:
            self.request_stop('连续%d轮未得到可归属的字段翻转，已停止；可能未见上钩字段、'
                              'owner 不明或多对象歧义，请核查逐轮证据。' % self.max_unmatched_rounds)

    def _candidate_rows(self, current_only=False):
        rows = []
        for key, group in sorted(self._groups.items()):
            if current_only and (key not in self._current_keys or not group['owner']):
                continue
            row = copy.deepcopy(group)
            row['current'] = key in self._current_keys
            row['positive_round_count'] = len(row['positive_rounds'])
            ambiguous = set(row['ambiguous_rounds'])
            row['unique_positive_rounds'] = [number for number in row['positive_rounds']
                                             if number not in ambiguous]
            row['validated_round_count'] = len(row['unique_positive_rounds'])
            current_unique = (self._current_trial is not None
                              and self._current_trial['trial_id'] in row['unique_positive_rounds'])
            row['ready_for_review'] = bool(row['owner'] and row['current']
                and row['validated_round_count'] >= 6 and current_unique
                and self._validation_layout() is not None)
            rows.append(row)
        return rows

    def _validation_layout(self):
        profile = self._profile
        for name in ('abi', 'class_name', 'assembly'):
            if not isinstance(profile.get(name), str) or not profile[name]:
                return None
        size = profile.get('instance_size')
        if isinstance(size, bool) or not isinstance(size, int) or not 16 <= size <= 65536:
            return None
        offsets = profile.get('offsets')
        required = ('native', 'owner', 'active', 'fish_on_hook', 'fish_escaped')
        if not isinstance(offsets, dict):
            return None
        for name in required:
            offset = offsets.get(name)
            width = 8 if name in ('native', 'owner') else 1
            if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= size - width:
                return None
        return {'abi': profile['abi'], 'class_name': profile['class_name'],
                'assembly': profile['assembly'], 'instance_size': size,
                'offsets': {name: offsets[name] for name in required}}

    def _proposed_validation(self):
        layout = self._validation_layout()
        if layout is None:
            return None
        ready = [row for row in self._candidate_rows(current_only=True) if row['ready_for_review']]
        if len(ready) != 1:
            return None
        proposal = copy.deepcopy(layout)
        proposal.update(approved=False, validated_rounds=ready[0]['validated_round_count'],
                        owner_hint={'process_id': self.pid, 'owner': ready[0]['owner']})
        return proposal

    def proposed_validation(self):
        """待核验描述（公开包装；供控制器做自动批准判定）。"""
        return self._proposed_validation()

    def _report(self):
        self._backend_evidence()
        rows = self._candidate_rows(current_only=True)
        return {'schema_version': 2, 'diagnostic_only': True, 'pid': self.pid,
                'process_names': self.names, 'updated_at': _now(),
                'session_status': 'stopped' if self._cancelled() else 'collecting',
                'stop_reason': self.stop_reason, 'error': self.error,
                'verified': False, 'auto_enable': False, 'current_process_session_only': True,
                'previous_evidence': copy.deepcopy(self._previous_evidence),
                'profile': self.profile, 'scan_statistics': copy.deepcopy(self._scan_statistics),
                'initial_objects': copy.deepcopy((self._initial_snapshot or {}).get('objects', [])),
                'initial_discovery': {key: copy.deepcopy(value)
                                      for key, value in (self._initial_snapshot or {}).items()
                                      if key != 'objects'},
                'ready_for_review': self.ready_for_review,
                'proposed_validation': self._proposed_validation(),
                'auto_validation': copy.deepcopy(self.auto_validation),
                'round_count': self.round_count, 'valid_round_count': self.valid_round_count,
                'observations_total': sum(len(trial['observations']) for trial in self._trials),
                'observed_object_count': self.observed_object_count,
                'consecutive_unmatched_rounds': self._no_positive_rounds,
                'max_unmatched_rounds': self.max_unmatched_rounds,
                'trials': copy.deepcopy(self._trials), 'rejections': copy.deepcopy(self._rejections),
                'candidates_total': len(rows), 'candidates': rows,
                'candidate_history': self._candidate_rows(),
                'last_nonempty_objects': copy.deepcopy(self._last_nonempty_objects),
                'last_nonempty_candidates': copy.deepcopy(self._last_nonempty_candidates),
                'limitations': [
                    '解析链证明字段来源，不等于已验证实际游戏语义；全部输出仅供复核。',
                    'active 与 fish_escaped 只记录原始布尔值，不作绝对筛选条件。',
                    'owner=0 只按对象身份保留诊断；多对象正样本标为歧义，不任取首个。',
                    '跨抛竿允许对象地址改变，聚合仅属于当前 PID，不生成跨进程地址配置。',
                    '历史非空证据不代表现在仍有效；仅当新证据布局与磁盘上已批准的 '
                    'validation 完全一致时才会自动更新 config.json，并在本文件 auto_validation 留痕。']}

    def _archive_previous(self, folder):
        if self._archive_checked:
            return
        if not os.path.exists(self.output_path):
            self._archive_checked = True
            return
        with open(self.output_path, 'rb') as source:
            original = source.read()
        archive_folder = os.path.join(folder, 'main', 'results', 'calibration_sessions')
        os.makedirs(archive_folder, exist_ok=True)
        filename = '%s_pid%d_before.json' % (
            datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f'), self.pid)
        archive_path = os.path.join(archive_folder, filename)
        created = False
        try:
            with open(archive_path, 'xb') as archived:
                created = True
                archived.write(original)
                archived.flush()
                os.fsync(archived.fileno())
            with open(archive_path, 'rb') as archived:
                if archived.read() != original:
                    raise OSError('旧证据归档字节校验失败')
        except Exception:
            if created and os.path.isfile(archive_path):
                os.remove(archive_path)
            raise
        self._previous_evidence = {
            'path': os.path.relpath(archive_path, folder).replace(os.sep, '/'),
            'sha256': hashlib.sha256(original).hexdigest(), 'size_bytes': len(original)}
        self._archive_checked = True

    def _export(self):
        if not self._trials and not self._rejections and self._initial_snapshot is None:
            return True
        if self._output_blocked:
            return False
        folder = os.path.dirname(os.path.abspath(self.output_path))
        temp_path = None
        try:
            os.makedirs(folder, exist_ok=True)
            self._archive_previous(folder)
            # 清理上次进程被终止可能残留的临时文件（前缀为本模块专用）
            for name in os.listdir(folder):
                if name.startswith('.raft_bobber_') and name.endswith('.tmp'):
                    try:
                        os.remove(os.path.join(folder, name))
                    except OSError:
                        pass
            descriptor, temp_path = tempfile.mkstemp(prefix='.raft_bobber_', suffix='.tmp', dir=folder)
            with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
                json.dump(self._report(), output, ensure_ascii=False, indent=2)
            os.replace(temp_path, self.output_path)
            return True
        except Exception as exc:
            self._output_blocked = True
            self.error = '证据归档或保存失败，原文件未覆盖: %s' % exc
            self.request_stop(self.error)
            print('[定向校准] %s' % self.error)
            return False
        finally:
            if temp_path is not None and os.path.exists(temp_path):
                os.remove(temp_path)

    def close(self):
        if self._closed:
            return
        self.request_stop(self.stop_reason or '用户退出')
        try:
            self._backend_evidence()
            if self.backend is not None:
                self.backend.close()
        finally:
            self._closed = True
            self._export()


def _check_ready(session):
    folder = os.path.dirname(os.path.abspath(session.output_path))
    with tempfile.NamedTemporaryFile(prefix='.raft_write_check_', dir=folder, delete=True) as probe:
        probe.write(b'write-check')
        probe.flush()
    session.prepare()


def selftest_calibration():
    """读取本进程明确受控的 native 缓冲；不定位游戏、不覆盖根目录用户证据。"""
    class NativeObject(ctypes.Structure):
        _fields_ = [('vtable', ctypes.c_uint64), ('native', ctypes.c_uint64),
                    ('owner', ctypes.c_uint64), ('active', ctypes.c_ubyte),
                    ('fish_on_hook', ctypes.c_ubyte), ('fish_escaped', ctypes.c_ubyte)]

    class ControlledBackend(object):
        def __init__(self, value):
            self.value = value
            self.address = ctypes.addressof(value)
            self.reader = memory.MemReader(memory.current_pid())
            self.profile = {'kind': 'controlled_native_buffer', 'is_game_profile': False,
                            'offsets': {name: getattr(NativeObject, name).offset
                                        for name, _ in NativeObject._fields_}}

        def open(self):
            return self.reader.open()

        def locate(self):
            return self.profile

        def refresh_instances(self, before=None, thorough=False):
            return self.read_instances([self.address])

        def read_instances(self, addresses=None):
            raw = self.reader.read(self.address, ctypes.sizeof(self.value))
            if raw is None or len(raw) != ctypes.sizeof(self.value):
                raise OSError('受控 native 缓冲读取失败')
            value = NativeObject.from_buffer_copy(raw)
            return [{'address': self.address, 'vtable': value.vtable, 'native': value.native,
                     'owner': value.owner, 'active': bool(value.active),
                     'fish_on_hook': bool(value.fish_on_hook),
                     'fish_escaped': bool(value.fish_escaped), 'read_ok': True, 'reason': None}]

        def close(self):
            self.reader.close()

    session = None
    try:
        value = NativeObject()
        value.vtable = ctypes.addressof(value)
        value.native, value.owner = ctypes.addressof(value), 77
        backend = ControlledBackend(value)
        with tempfile.TemporaryDirectory(prefix='raft_bobber_selftest_') as folder:
            session = ManualCalibration({}, memory.current_pid(),
                os.path.join(folder, 'controlled-native-evidence.json'), backend=backend)
            session.process_matches = lambda: True
            session.prepare()
            def captured(label, seconds):
                if label == 'bite':
                    value.fish_on_hook = 0
            session.on_captured = captured
            for _ in range(6):
                value.fish_on_hook = 0
                if not session.before_trial() or not session._sample('calm'):
                    raise AssertionError(session.error or session.stop_reason)
                value.fish_on_hook = 1
                if not session._sample('bite'):
                    raise AssertionError(session.error or session.stop_reason)
            session.close()
            with open(session.output_path, encoding='utf-8') as source:
                report = json.load(source)
            assert report['schema_version'] == 2 and report['round_count'] == 6
            assert report['candidates'][0]['positive_round_count'] == 6
            assert report['proposed_validation'] is None  # 受控缓冲不是已验证游戏 ABI。
            assert report['trials'][-1]['bite']['objects'][0]['fish_on_hook']
            assert not report['verified'] and not report['auto_enable']
        print('[OK] 本进程受控 native 读取、六轮对象配对、回调及临时 schema2 证据检查通过。')
        return True
    except Exception as exc:
        print('[FAIL] 受控定向对象校准自检: %s' % exc)
        return False
    finally:
        if session is not None:
            session.close()


