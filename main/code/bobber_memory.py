# -*- coding: utf-8 -*-
"""按已核验的 Unity Mono x64 元数据定位 Bobber；只读，不选择玩家实例。

所有对象字段偏移来自本次进程的 MonoClassField。这里固定的仅是已用真实
快照交叉核验的运行时 ABI；不匹配时明确退出，不回退猜数值或使用旧地址。
"""
import copy
import struct
import time

import memory

MAX_SCAN_BYTES = 8192 * 1024 * 1024
MAX_HITS = 4096
MAX_OBJECT_SIZE = 65536
_FIELD_SIZE = 32
_MAX_RETRY_RANGES = 256


def cast_response(row, previous):
    """相对抛竿前快照的本竿响应证据（钓鱼选对象与校准复核共用）。

    新地址必须同时 active=1 且 owner 非 0（空闲池对象不算响应）；
    已有地址的身份(vtable,native)、owner 变化或 active 0→1 都算响应。
    """
    if not isinstance(row, dict) or not row.get('read_ok'):
        return False
    if not isinstance(previous, dict):
        return row.get('active') == 1 and bool(row.get('owner'))
    return (row.get('vtable'), row.get('native')) != \
        (previous.get('vtable'), previous.get('native')) \
        or row.get('owner') != previous.get('owner') \
        or (row.get('active') == 1 and previous.get('active') == 0)


def sanitize_profile(profile):
    """缓存用：去掉体积大的诊断字段，保留定位与实例读取所需布局。"""
    if not isinstance(profile, dict):
        return None
    return {key: value for key, value in profile.items()
            if key not in ('scan_stats', 'diagnostics', 'metadata_scan_complete',
                           'field_descriptors')}


class BobberReader(object):
    def __init__(self, pid, cancel=None, progress=None):
        self.pid = int(pid)
        self.cancel = cancel
        self.progress = progress
        self.reader = memory.MemReader(self.pid)
        self.profile = {}
        self.scan_stats = []
        self.diagnostics = {'metadata_scan_complete': False, 'scan_stats': self.scan_stats}
        self.chunk_size = 8 * 1024 * 1024
        self._readable_regions = []
        self._known = {}
        self._identities = {}
        self._string_cache = {}
        # 增量扫描状态：已完整扫过的可写区域 + 上次扫描的失败小页（每次快速路径重扫）
        self._regions_seen = set()
        self._retry_ranges = []

    def _check_cancel(self):
        if self.cancel is not None and self.cancel():
            raise OSError('Bobber 定向读取已取消')

    def _say(self, message):
        if self.progress is not None:
            self.progress(message)

    def open(self):
        self._check_cancel()
        if not self.reader.open():
            raise OSError('无法只读打开进程 %d，请检查游戏是否退出或权限不一致' % self.pid)
        return True

    def close(self):
        self.reader.close()
        self._known.clear()
        self._identities.clear()

    def _read(self, address, size):
        self._check_cancel()
        if not isinstance(address, int) or address < 0x10000 or address + size >= 0x800000000000:
            return None
        data = self.reader.read(address, size)
        return data if data is not None and len(data) == size else None

    def _pointer(self, address):
        raw = self._read(address, 8)
        return struct.unpack('<Q', raw)[0] if raw is not None else None

    def _string(self, address):
        if address in self._string_cache:
            return self._string_cache[address]
        collected = b''
        value = None
        while len(collected) < 160:
            current = address + len(collected)
            length = min(160 - len(collected), 4096 - current % 4096)
            for base, size in self._readable_regions:
                if base <= current < base + size:
                    length = min(length, base + size - current)
                    break
            raw = self._read(current, length)
            if raw is None:
                break
            collected += raw
            if b'\0' in raw:
                token = collected.split(b'\0', 1)[0]
                if all(32 <= byte < 127 for byte in token):
                    value = token.decode('ascii')
                break
        self._string_cache[address] = value
        return value

    def _regions(self, writable_private=False):
        self._check_cancel()
        result = []
        for base, size in self.reader.regions(writable_private=writable_private):
            self._check_cancel()
            if size > 0:
                result.append((int(base), int(size)))
        return sorted(result)

    def _scan(self, regions, patterns, stage):
        """有限内存的多模式流式精确匹配；失败块不拿旧内容继续拼接。"""
        self._check_cancel()
        if not 16 <= int(self.chunk_size) <= 8 * 1024 * 1024:
            raise ValueError('扫描块大小必须在 16 字节至 8MB 之间')
        total = sum(size for _, size in regions)
        stats = {'stage': stage, 'total_bytes': total, 'read_bytes': 0,
                 'failed_bytes': 0, 'failed_ranges': [], 'hits': 0,
                 'failed_range_count': 0, 'failed_ranges_truncated': False,
                 'large_read_retries': 0,
                 'scan_limit_bytes': MAX_SCAN_BYTES, 'hit_limit': MAX_HITS,
                 'limit_reached': False, 'cancelled': False}
        self.scan_stats.append(stats)
        if total > MAX_SCAN_BYTES:
            stats['limit_reached'] = True
            raise OSError('%s 范围超过 8192MiB 上限，未扫描；不能据不完整范围确认结果' % stage)
        refs = {key: [] for key in patterns}
        seen = {key: set() for key in patterns}
        overlap = max(len(pattern) for pattern in patterns.values()) - 1
        carry, previous_end = b'', None

        def consume(address, raw, length):
            nonlocal carry, previous_end
            self._check_cancel()
            if raw is None:
                stats['failed_bytes'] += length
                stats['failed_range_count'] += 1
                if len(stats['failed_ranges']) < 32:
                    stats['failed_ranges'].append([address, length])
                else:
                    stats['failed_ranges_truncated'] = True
                carry = b''
            else:
                if previous_end != address:
                    carry = b''
                stats['read_bytes'] += len(raw)
                blob = carry + raw
                origin = address - len(carry)
                for key, pattern in patterns.items():
                    position = 0
                    while True:
                        self._check_cancel()
                        hit = blob.find(pattern, position)
                        if hit < 0:
                            break
                        matched = origin + hit
                        if matched not in seen[key]:
                            if stats['hits'] >= MAX_HITS:
                                stats['limit_reached'] = True
                                raise OSError('%s 命中超过 %d 上限，拒绝不完整结果' % (stage, MAX_HITS))
                            seen[key].add(matched)
                            refs[key].append(matched)
                            stats['hits'] += 1
                        position = hit + 1
                carry = blob[-overlap:] if overlap else b''
            previous_end = address + length

        last_report = time.monotonic()
        self._say('%s：准备读取 %.1f MiB' % (stage, total / 1048576.0))
        try:
            for base, size in regions:
                if previous_end != base:
                    carry = b''
                offset = 0
                while offset < size:
                    self._check_cancel()
                    step = min(int(self.chunk_size), size - offset)
                    raw = self._read(base + offset, step)
                    if raw is None and step > 4096:
                        stats['large_read_retries'] += 1
                        retry = 0
                        while retry < step:
                            address = base + offset + retry
                            amount = min(4096 - address % 4096, step - retry)
                            consume(address, self._read(address, amount), amount)
                            retry += amount
                    else:
                        consume(base + offset, raw, step)
                    offset += step
                    previous_end = base + offset
                    if time.monotonic() - last_report >= 0.25:
                        self._say('%s：已读 %.1f MiB，读取失败 %.1f MiB' % (
                            stage, stats['read_bytes'] / 1048576.0, stats['failed_bytes'] / 1048576.0))
                        last_report = time.monotonic()
        except OSError:
            stats['cancelled'] = bool(self.cancel is not None and self.cancel())
            raise
        self._say('%s完成：读取 %.1f MiB，失败 %.1f MiB，命中 %d' % (
            stage, stats['read_bytes'] / 1048576.0, stats['failed_bytes'] / 1048576.0, stats['hits']))
        return refs

    def _descriptor(self, address):
        raw = self._read(address, _FIELD_SIZE)
        if raw is None or address % 8:
            return None
        type_address, name_address, parent, offset = struct.unpack_from('<QQQi', raw)
        name = self._string(name_address)
        type_raw = self._read(type_address, 16)
        if name is None or not name or type_raw is None:
            return None
        flags = struct.unpack_from('<I', type_raw, 8)[0]
        return {'address': address, 'type_address': type_address, 'name_address': name_address,
                'parent': parent, 'name': name, 'offset': offset,
                'type_code': (flags >> 16) & 0xff, 'attributes': flags & 0xffff}

    def _class(self, address):
        raw = self._read(address, 0x110)
        if raw is None:
            return None
        image, name, namespace = struct.unpack_from('<QQQ', raw, 0x40)
        size = struct.unpack_from('<i', raw, 0x1c)[0]
        name, namespace = self._string(name), self._string(namespace)
        if name is None or namespace is None or not 16 <= size <= MAX_OBJECT_SIZE:
            return None
        return {'address': address, 'name': name, 'namespace': namespace,
                'image': image, 'size': size, 'parent': struct.unpack_from('<Q', raw, 0x30)[0],
                'runtime_info': struct.unpack_from('<Q', raw, 0xd0)[0], 'raw': raw}

    def _assembly(self, image):
        raw = self._read(image, 0x80)
        if raw is None:
            return False
        matches = []
        for offset in range(0, len(raw), 8):
            text = self._string(struct.unpack_from('<Q', raw, offset)[0])
            if text is not None and text.replace('\\', '/').rsplit('/', 1)[-1] in (
                    'Assembly-CSharp', 'Assembly-CSharp.dll'):
                matches.append(offset)
        return len(matches) >= 2

    def _neighbors(self, center):
        first = self._descriptor(center)
        if first is None:
            return []
        result = {center: first}
        for direction in (-1, 1):
            for index in range(1, 129):
                address = center + direction * index * _FIELD_SIZE
                descriptor = self._descriptor(address)
                if descriptor is None or descriptor['parent'] != first['parent']:
                    break
                result[address] = descriptor
        return [result[address] for address in sorted(result)]

    def _table_linked(self, klass, fields):
        if not fields:
            return False
        first = fields[0]['address']
        return any(struct.unpack_from('<Q', klass['raw'], offset)[0] == first
                   for offset in range(0, 0x110, 8))

    def _native_field(self, klass, descriptors):
        ancestor = klass
        seen = set()
        for _ in range(32):
            if ancestor['address'] in seen:
                return None
            seen.add(ancestor['address'])
            if ancestor['name'] == 'Object' and ancestor['namespace'] == 'UnityEngine':
                matches = []
                for descriptor in descriptors:
                    if descriptor['parent'] != ancestor['address'] or descriptor['attributes'] & 0x10:
                        continue
                    if descriptor['type_code'] not in (0x18, 0x19):
                        continue
                    if descriptor['offset'] < 16 or descriptor['offset'] + 8 > ancestor['size']:
                        continue
                    fields = self._neighbors(descriptor['address'])
                    if self._table_linked(ancestor, fields):
                        matches.append(descriptor)
                return matches[0] if len(matches) == 1 else None
            ancestor = self._class(ancestor['parent'])
            if ancestor is None:
                return None
        return None

    def _validate_profile(self, fish, native_descriptors):
        klass = self._class(fish['parent'])
        if klass is None or klass['name'] != 'Bobber' or klass['namespace'] != '' \
                or not self._assembly(klass['image']):
            return None
        fields = self._neighbors(fish['address'])
        if not self._table_linked(klass, fields):
            return None
        by_name = {field['name']: field for field in fields}
        required = ('active', 'fishIsOnHook', 'fishEscaped', 'rodThrowable')
        if any(name not in by_name for name in required):
            return None
        active, fish, escaped, owner = [by_name[name] for name in required]
        booleans = (active, fish, escaped)
        if any(field['type_code'] != 2 or field['attributes'] & 0x10 for field in booleans):
            return None
        if not (active['address'] + 32 == fish['address'] == escaped['address'] - 32
                and active['offset'] + 1 == fish['offset'] == escaped['offset'] - 1):
            return None
        if owner['type_code'] != 0x12 or owner['attributes'] & 0x10:
            return None
        native = self._native_field(klass, native_descriptors)
        if native is None:
            return None
        offsets = {'active': active['offset'], 'fish_on_hook': fish['offset'],
                   'fish_escaped': escaped['offset'], 'owner': owner['offset'], 'native': native['offset']}
        if any(offset < 16 or offset + (8 if key in ('native', 'owner') else 1) > klass['size']
               for key, offset in offsets.items()):
            return None
        if offsets['native'] % 8 or offsets['owner'] % 8 \
                or offsets['owner'] + 8 > offsets['active'] \
                or offsets['native'] + 8 > offsets['owner']:
            return None
        runtime = self._read(klass['runtime_info'], 8)
        if runtime is None:
            return None
        maximum = struct.unpack_from('<H', runtime)[0]
        if maximum > 64:
            return None
        slots = self._read(klass['runtime_info'] + 8, (maximum + 1) * 8)
        if slots is None:
            return None
        vtables = []
        for index in range(maximum + 1):
            pointer = struct.unpack_from('<Q', slots, index * 8)[0]
            if pointer != klass['address'] and self._pointer(pointer) == klass['address']:
                vtables.append(pointer)
        if not vtables:
            return None
        return {'abi': 'unity-mono-x64-validated-v1', 'class_name': 'Bobber', 'namespace': '',
                'assembly': 'Assembly-CSharp', 'class_address': klass['address'],
                'image_address': klass['image'], 'runtime_info_address': klass['runtime_info'],
                'instance_size': klass['size'], 'vtable_addresses': sorted(set(vtables)),
                'vtable_address': min(vtables), 'offsets': offsets,
                'field_descriptors': {'active': active, 'fish_on_hook': fish,
                                      'fish_escaped': escaped, 'owner': owner, 'native': native}}

    def locate(self):
        self.open()
        self.profile = {}
        self.scan_stats = []
        self.diagnostics = {'metadata_scan_complete': False, 'scan_stats': self.scan_stats}
        self._known.clear()
        self._identities.clear()
        self._string_cache.clear()
        self._regions_seen.clear()
        self._retry_ranges = []
        self._readable_regions = self._regions()
        if not self._readable_regions:
            raise OSError('进程没有可读区域，无法验证 Mono 元数据')
        names = self._scan(self._readable_regions,
                           {'fish': b'fishIsOnHook\0', 'native': b'm_CachedPtr\0'}, '查找字段名')
        if not names['fish'] or not names['native']:
            raise OSError('未找到 fishIsOnHook 或 m_CachedPtr；当前游戏运行时不受支持或读取范围不完整')
        patterns = {(kind, address): struct.pack('<Q', address)
                    for kind, addresses in names.items() for address in addresses}
        refs = self._scan(self._readable_regions, patterns, '验证字段指针引用')
        fish_fields, native_fields = {}, {}
        for (kind, name_address), addresses in refs.items():
            for address in addresses:
                if address % 8:
                    continue
                descriptor = self._descriptor(address - 8)
                if descriptor is None or descriptor['name_address'] != name_address:
                    continue
                expected = 'fishIsOnHook' if kind == 'fish' else 'm_CachedPtr'
                if descriptor['name'] == expected:
                    (fish_fields if kind == 'fish' else native_fields)[descriptor['address']] = descriptor
        profiles = {}
        for descriptor in fish_fields.values():
            profile = self._validate_profile(descriptor, list(native_fields.values()))
            if profile is not None:
                profiles[profile['class_address']] = profile
        if len(profiles) != 1:
            raise OSError('Bobber 字段、布尔类型、程序集或继承链验证失败' if not profiles else
                          '发现多个合法 Bobber 类，存在歧义，不能自动选择')
        self.profile = next(iter(profiles.values()))
        self.profile['scan_stats'] = self.scan_stats
        self.diagnostics['metadata_scan_complete'] = all(
            not stats['failed_bytes'] and not stats['limit_reached'] and not stats['cancelled']
            for stats in self.scan_stats)
        self.profile['metadata_scan_complete'] = self.diagnostics['metadata_scan_complete']
        self.profile['diagnostics'] = self.diagnostics
        self._known.clear()
        self._identities.clear()
        self._say('已验证 Assembly-CSharp.Bobber 字段；尚未选择玩家实例')
        return self.profile

    def _read_instance(self, address, check_identity=True):
        row = {'address': int(address), 'vtable': None, 'native': None, 'owner': None,
               'active': None, 'fish_on_hook': None, 'fish_escaped': None,
               'read_ok': False, 'reason': 'unreadable'}
        raw = self._read(row['address'], self.profile['instance_size'])
        if raw is None:
            return row
        row['vtable'] = struct.unpack_from('<Q', raw)[0]
        offsets = self.profile['offsets']
        for key in ('native', 'owner'):
            row[key] = struct.unpack_from('<Q', raw, offsets[key])[0]
        for key in ('active', 'fish_on_hook', 'fish_escaped'):
            row[key] = raw[offsets[key]]
        identity = (row['vtable'], row['native'])
        prior = self._identities.get(row['address'])
        if row['vtable'] not in self.profile['vtable_addresses'] or (
                check_identity and prior is not None and identity != prior and row['native']):
            row['reason'] = 'identity_changed'
        elif not row['native']:
            row['reason'] = 'no_native'
        elif row['native'] < 0x10000 or row['native'] >= 0x800000000000 or row['native'] % 8:
            row['reason'] = 'invalid_native'
        elif row['owner'] and (row['owner'] < 0x10000 or row['owner'] >= 0x800000000000
                               or row['owner'] % 8):
            row['reason'] = 'invalid_owner'
        elif any(row[key] not in (0, 1) for key in ('active', 'fish_on_hook', 'fish_escaped')):
            row['reason'] = 'invalid_bool'
        else:
            row['read_ok'], row['reason'] = True, 'ok'
            row['identity_changed'] = prior is not None and identity != prior
        return row

    def read_instances(self, addresses=None):
        self._check_cancel()
        if not self.profile:
            raise OSError('尚未验证 Bobber 元数据，请先 locate')
        targets = list(self._known) if addresses is None else list(addresses)
        rows = [self._read_instance(int(address)) for address in dict.fromkeys(targets)]
        for row in rows:
            if row['read_ok'] and row['address'] not in self._identities:
                self._identities[row['address']] = (row['vtable'], row['native'])
        return rows

    def _instance_search(self, regions, stage):
        if not regions:
            return []
        refs = self._scan(regions, {value: struct.pack('<Q', value)
                                   for value in self.profile['vtable_addresses']}, stage)
        return sorted({address for addresses in refs.values() for address in addresses if address % 8 == 0})

    @staticmethod
    def _overlaps(region, failure):
        base, size = region
        fbase, fsize = failure
        return base < fbase + fsize and fbase < base + size

    def _remember_scan(self, regions, stats):
        """标记本次完整扫描的区域；失败小页记录为 retry 范围，每次快速路径重扫。

        失败列表截断时未列出的失败页不再重扫（残留盲区远小于千分之一已读字节，
        且有“响应证据不足→全量重扫”兜底）。
        """
        self._regions_seen.update(regions)
        self._retry_ranges = [tuple(item) for item in
                              (stats.get('failed_ranges') or [])[:_MAX_RETRY_RANGES]]

    def refresh_instances(self, before=None, thorough=True):
        """发现全部 Bobber 实例；thorough=False 走增量快速路径（点读已知+补扫新增）。

        快速路径在“已知对象全灭且无新发现”时自动回退全量扫描；
        上一次全量扫描的失败小页（_retry_ranges）每次快速路径都会重扫，避免永久盲区。
        """
        self._check_cancel()
        if not self.profile:
            raise OSError('尚未验证 Bobber 元数据，请先 locate')
        regions = self._regions(writable_private=True)
        known_addresses = set(self._known) | {row['address'] for row in (before or [])
                                              if isinstance(row, dict)
                                              and row.get('address') is not None}
        discovered = set()
        rows = None
        if not thorough and known_addresses:
            self._say('增量点读已知 Bobber 对象（跳过已扫区域的全量扫描）')
            rows = [self._read_instance(address, check_identity=False)
                    for address in sorted(known_addresses)]
            if self._regions_seen:
                # 只补扫自上次全量扫描后新出现的区域与上次的失败小页；
                # _regions_seen 为空（刚 adopt 缓存）时纯点读，全灭才回退全量。
                extra_regions = [region for region in regions
                                 if region not in self._regions_seen]
                extra_regions += [region for region in self._retry_ranges
                                  if any(self._overlaps((base, size), region)
                                         for base, size in regions)]
                if extra_regions:
                    found = set(self._instance_search(
                        extra_regions, '补扫新增/失败页区域的 Bobber'))
                    self._remember_scan(extra_regions, self.scan_stats[-1])
                    discovered = found
                    rows.extend(self._read_instance(address, check_identity=False)
                                for address in sorted(found - known_addresses))
            if not any(row.get('read_ok') for row in rows) and not discovered:
                self._say('增量点读未发现存活对象，回退全量扫描')
                rows = None
        if rows is None:
            priority = [(base, size) for base, size in regions
                        if any(base <= address < base + size for address in known_addresses)]
            prioritized = set(priority)
            remainder = [region for region in regions if region not in prioritized]
            addresses = self._instance_search(
                priority + remainder, '刷新全部可写私有区域的 Bobber（已知区域优先）')
            self._remember_scan(regions, self.scan_stats[-1])
            discovered = set(addresses)
            # 全量路径只读“扫描发现 ∪ 当前缓存”：before 行只作优先级提示，
            # 不当作读取目标（避免把上竿已失效对象混进本轮结果）。
            rows = [self._read_instance(address, check_identity=False)
                    for address in sorted(discovered | set(self._known))]
        # 消失且点读无效的旧对象只在本次返回诊断，不进入下一轮默认点读缓存。
        self._known = {row['address']: row for row in rows
                       if row['address'] in discovered or row['read_ok']}
        self._identities = {address: identity for address, identity in self._identities.items()
                            if address in self._known}
        for row in rows:
            if row['read_ok']:
                self._identities[row['address']] = (row['vtable'], row['native'])
        return rows

    def known_instances(self):
        """当前默认点读缓存中仍有效的对象行（跨激活缓存用）。"""
        return [copy.deepcopy(row) for row in self._known.values() if row.get('read_ok')]

    def adopt_profile(self, profile, known_rows=None):
        """同一 PID 复用已核验布局：活体校验通过后跳过元数据重扫。

        known_rows 只作点读种子（不当作任何“抛竿前对照”）；
        类名或 vtable 回指校验失败说明缓存属于已退出的进程，必须重新 locate。
        """
        self._check_cancel()
        self.open()
        if not isinstance(profile, dict) or not profile.get('offsets') \
                or not profile.get('vtable_addresses') or not profile.get('class_address'):
            raise OSError('缓存布局字段不完整')
        self.profile = copy.deepcopy(profile)
        self.scan_stats = []
        self.diagnostics = {'metadata_scan_complete': True, 'scan_stats': self.scan_stats,
                            'adopted': True}
        self._known.clear()
        self._identities.clear()
        self._string_cache.clear()
        self._readable_regions = self._regions()
        self._regions_seen.clear()
        self._retry_ranges = []
        klass = self._class(self.profile['class_address'])
        if klass is None or klass['name'] != 'Bobber' or klass['namespace'] != '':
            raise OSError('缓存类元数据已失效（进程可能已重启）')
        vtable = self.profile['vtable_addresses'][0]
        if self._pointer(vtable) != self.profile['class_address']:
            raise OSError('缓存 vtable 已失效（进程可能已重启）')
        for row in (known_rows or []):
            if isinstance(row, dict) and row.get('address') is not None:
                self._known[int(row['address'])] = copy.deepcopy(row)
        self._say('复用预加载的 Bobber 布局（已通过活体校验）')
        return self.profile
