# -*- coding: utf-8 -*-
"""只读独立子进程的受控 Mono 布局，不连接游戏、不发送输入。"""
import ctypes
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'code'))
import memory
from bobber_memory import BobberReader
from test_bobber_memory import META_BASE, HEAP_BASE

_CHILD = r'''
import ctypes, json, struct, sys
from ctypes import wintypes
sys.path.insert(0, sys.argv[1])
from test_bobber_memory import MonoFixture, META_BASE, HEAP_BASE
kernel = ctypes.WinDLL('kernel32', use_last_error=True)
kernel.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
kernel.VirtualAlloc.restype = ctypes.c_void_p
kernel.VirtualProtect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
kernel.VirtualProtect.restype = wintypes.BOOL
kernel.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
kernel.VirtualFree.restype = wintypes.BOOL
fixture = MonoFixture()
allocations = []
try:
    for base, size, writable in fixture.reader.maps:
        address = kernel.VirtualAlloc(base, size, 0x3000, 0x04)
        if address != base:
            if address: kernel.VirtualFree(address, 0, 0x8000)
            raise RuntimeError('Controlled address range could not be reserved')
        allocations.append(address)
        buf = bytearray(size)
        for location, value in fixture.reader.data.items():
            if base <= location < base + size: buf[location - base] = value
        ctypes.memmove(address, bytes(buf), size)
        if not writable:
            old = wintypes.DWORD()
            if not kernel.VirtualProtect(address, size, 0x02, ctypes.byref(old)):
                raise ctypes.WinError(ctypes.get_last_error())
    print(json.dumps({'address': fixture.address, 'owner': HEAP_BASE + 0x1800}), flush=True)
    for line in sys.stdin:
        command = json.loads(line)
        if command.get('quit'): break
        if 'bite' in command:
            ctypes.c_ubyte.from_address(fixture.address + fixture.offsets['fish_on_hook']).value = int(command['bite'])
        if 'native' in command:
            ctypes.c_uint64.from_address(fixture.address + fixture.offsets['native']).value = command['native']
        print(json.dumps({'ok': True}), flush=True)
finally:
    for address in allocations: kernel.VirtualFree(address, 0, 0x8000)
'''


class ScopedReader(memory.MemReader):
    """测试仅枚举两个受控范围，读取仍走真实 ReadProcessMemory。"""
    def regions(self, writable_private=False):
        windows = [(META_BASE, 0x6000), (HEAP_BASE, 0x2000)]
        for base, size in super(ScopedReader, self).regions(writable_private=writable_private):
            for start, length in windows:
                left, right = max(base, start), min(base + size, start + length)
                if right > left:
                    yield left, right - left


@unittest.skipUnless(os.name == 'nt', 'Windows 只读进程接口')
class BobberProcessTests(unittest.TestCase):
    def setUp(self):
        # '-X utf8' 与 CREATE_NO_WINDOW 为 Python 3.7+ 才可用，测试保持 3.6 兼容。
        self.child = subprocess.Popen(
            [sys.executable, '-B', '-u', '-c', _CHILD, str(Path(__file__).parent)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding='utf-8', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.backend = None
        self.addCleanup(self.cleanup_child)
        line = self.child.stdout.readline()
        if not line:
            raise RuntimeError(self.child.stderr.read())
        self.info = json.loads(line)
        self.backend = BobberReader(self.child.pid)
        self.backend.reader = ScopedReader(self.child.pid)

    def cleanup_child(self):
        if self.backend is not None:
            self.backend.close()
        if self.child.poll() is None:
            try:
                self.child.stdin.write('{"quit":true}\n')
                self.child.stdin.flush()
                self.child.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                self.child.kill()
                self.child.wait(timeout=3)
        for pipe in (self.child.stdin, self.child.stdout, self.child.stderr):
            pipe.close()

    def change(self, **values):
        self.child.stdin.write(json.dumps(values) + '\n')
        self.child.stdin.flush()
        self.assertEqual(json.loads(self.child.stdout.readline()), {'ok': True})

    def test_real_process_metadata_and_six_boolean_transitions(self):
        profile = self.backend.locate()
        self.assertEqual(profile['class_name'], 'Bobber')
        self.assertEqual(profile['assembly'], 'Assembly-CSharp')
        self.assertEqual(profile['offsets']['fish_on_hook'], 97)
        address = self.info['address']
        self.assertGreater(address, 0xffffffff)
        rows = self.backend.refresh_instances()
        self.assertTrue(any(item['address'] == address and item['read_ok'] for item in rows))
        for _ in range(6):
            self.change(bite=False)
            calm = self.backend.read_instances([address])[0]
            self.change(bite=True)
            bite = self.backend.read_instances([address])[0]
            self.assertTrue(calm['read_ok'] and bite['read_ok'])
            self.assertEqual((calm['fish_on_hook'], bite['fish_on_hook']), (0, 1))
            self.assertEqual(calm['owner'], self.info['owner'])
            self.assertEqual(calm['native'], bite['native'])

    def test_real_process_identity_reuse_is_not_treated_as_same_instance(self):
        self.backend.locate()
        self.backend.refresh_instances()
        self.change(native=HEAP_BASE + 0x1100)
        row = self.backend.read_instances([self.info['address']])[0]
        self.assertFalse(row['read_ok'])
        self.assertEqual(row['reason'], 'identity_changed')


if __name__ == '__main__':
    unittest.main()
