# -*- coding: utf-8 -*-
"""只读游戏内存：读取与扫描（不写入、不注入、不修改任何值）。

仅使用 OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION) +
ReadProcessMemory + VirtualQueryEx。
用途：读取游戏状态（咬钩标志等）做可靠检测；动作仍走键鼠模拟。
扫描原理：按字节模式（struct 打包）在可读已提交内存中查找候选地址（C 速度），
再用 changed/unchanged 等条件在候选集上收敛（经典"改一次筛一次"流程）。
"""
import ctypes
import struct
from ctypes import wintypes

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400

MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100
_PAGE_READABLE = (0x02, 0x04, 0x08, 0x20, 0x40, 0x80)
_PAGE_WRITABLE = (0x04, 0x08, 0x40, 0x80)

TYPE_FMT = {'int32': ('<i', 4), 'int16': ('<h', 2), 'int8': ('<b', 1),
            'float': ('<f', 4)}

MAX_CANDIDATES = 3000000  # 候选上限：超过说明初始值太"常见"，提示换时机/数值

class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
        ('th32ProcessID', wintypes.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
        ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
        ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', ctypes.c_long),
        ('dwFlags', wintypes.DWORD), ('szExeFile', ctypes.c_wchar * 260)]


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ('BaseAddress', ctypes.c_void_p), ('AllocationBase', ctypes.c_void_p),
        ('AllocationProtect', wintypes.DWORD), ('RegionSize', ctypes.c_size_t),
        ('State', wintypes.DWORD), ('Protect', wintypes.DWORD),
        ('Type', wintypes.DWORD)]


# ctypes 未声明签名时默认使用 32 位 int；HANDLE、指针和 SIZE_T 必须保留原生位宽。
# 使用独立 DLL 对象，避免其他模块的原型设置互相覆盖。
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
kernel32.GetCurrentProcessId.argtypes = []
kernel32.GetCurrentProcessId.restype = wintypes.DWORD
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.ReadProcessMemory.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t)]
kernel32.ReadProcessMemory.restype = wintypes.BOOL
kernel32.VirtualQueryEx.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(MEMORY_BASIC_INFORMATION),
    ctypes.c_size_t]
kernel32.VirtualQueryEx.restype = ctypes.c_size_t
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wintypes.BOOL
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def current_pid():
    return int(kernel32.GetCurrentProcessId())


def find_process_id(names):
    """按进程名找 PID（第一个匹配，大小写不限；配置名可带或不带 .exe 后缀）。"""
    names = set(str(n).lower().replace('.exe', '') for n in names)
    if not names:
        return None
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return None

    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    result = None
    try:
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                # szExeFile 含 .exe 后缀（如 Raft.exe），与配置的裸名比对
                exe = str(entry.szExeFile).lower()
                if exe in names or exe.replace('.exe', '') in names:
                    result = int(entry.th32ProcessID)
                    break
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return result


class MemReader(object):
    """单个进程的只读内存访问。"""

    def __init__(self, pid):
        self.pid = int(pid)
        self.handle = None

    def open(self):
        if self.handle:
            return True
        self.handle = kernel32.OpenProcess(
            PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, self.pid)
        return bool(self.handle)

    def close(self):
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None

    def read(self, addr, size):
        """读 size 字节，失败返回 None。"""
        if not self.open():
            return None
        buf = ctypes.create_string_buffer(int(size))
        got = ctypes.c_size_t(0)
        ok = kernel32.ReadProcessMemory(
            self.handle, ctypes.c_void_p(int(addr)), buf, int(size), ctypes.byref(got))
        if not ok or got.value != int(size):
            return None
        return buf.raw

    def read_value(self, addr, vtype):
        """按类型读一个值；失败返回 None。"""
        fmt, size = TYPE_FMT[vtype]
        raw = self.read(addr, size)
        if raw is None:
            return None
        return struct.unpack(fmt, raw)[0]

    def regions(self, writable_private=False):
        """枚举可读的已提交内存区域 (base, size)。"""
        if not self.open():
            return

        mbi = MEMORY_BASIC_INFORMATION()
        addr = 0
        while True:
            got = kernel32.VirtualQueryEx(self.handle, ctypes.c_void_p(addr),
                                          ctypes.byref(mbi), ctypes.sizeof(mbi))
            if got == 0:
                break
            prot = mbi.Protect & 0xFF
            if mbi.State == MEM_COMMIT and not (mbi.Protect & PAGE_GUARD) \
                    and prot in _PAGE_READABLE and (not writable_private or (
                        mbi.Type == MEM_PRIVATE and prot in _PAGE_WRITABLE)):
                yield int(mbi.BaseAddress or 0), int(mbi.RegionSize)
            next_addr = int(mbi.BaseAddress or 0) + int(mbi.RegionSize)
            if next_addr <= addr or next_addr >= 0x7FFFFFFFFFFF:
                break
            addr = next_addr


def scan_value(pid, vtype, value, limit=MAX_CANDIDATES):
    """按值全量扫描（字节模式查找，对齐位置）。返回候选地址列表。

    扫描可读的已提交区域；若候选超 limit 返回 None
    （表示初始值太常见，需要换个数值或时机）。
    """
    fmt, size = TYPE_FMT[vtype]
    pattern = struct.pack(fmt, value)
    reader = MemReader(pid)
    if not reader.open():
        raise OSError('无法打开进程 %d（权限不足？游戏与工具需同为管理员/非管理员）' % pid)
    found = []
    try:
        for base, rsize in reader.regions():
            off = 0
            while off < rsize:
                step = min(64 * 1024 * 1024, rsize - off)
                data = reader.read(base + off, step)
                if data is None:
                    off += step
                    continue
                idx = data.find(pattern)
                while idx != -1:
                    addr = base + off + idx
                    if addr % size == 0:
                        found.append(addr)
                        if len(found) >= limit:
                            return None
                    idx = data.find(pattern, idx + 1)
                overlap = size - 1
                if step <= overlap:
                    break
                off += step - overlap
    finally:
        reader.close()
    return found


def scan_pattern(pid, pattern, limit=64, cancel=None):
    """按字节模式扫描只读内存，返回前 limit 个命中地址（任意对齐，去重）。

    用途：签名重定位——游戏每次启动地址都会变（ASLR/堆随机化），用目标地址
    附近一段较稳定的字节（签名）重新定位。pattern 为 bytes，命中要求唯一。
    大区域按 64MB 分段读取（与 scan_value 一致），段间重叠 len(pattern)-1
    字节避免漏掉跨段边界的命中。cancel 返回 True 时中止并返回空列表。
    """
    if cancel is not None and cancel():
        return []
    reader = MemReader(pid)
    if not reader.open():
        raise OSError('无法打开进程 %d' % pid)
    found = []
    seen = set()
    try:
        for base, rsize in reader.regions():
            if cancel is not None and cancel():
                return []
            off = 0
            while off < rsize:
                if cancel is not None and cancel():
                    return []
                step = min(64 * 1024 * 1024, rsize - off)
                data = reader.read(base + off, step)
                if cancel is not None and cancel():
                    return []
                if data is None:
                    break
                idx = data.find(pattern)
                while idx != -1:
                    a = base + off + idx
                    if a not in seen:
                        seen.add(a)
                        found.append(a)
                        if len(found) >= limit:
                            return found
                    idx = data.find(pattern, idx + 1)
                overlap = max(0, len(pattern) - 1)
                if step <= overlap:
                    break
                off += step - overlap
    finally:
        reader.close()
    return found


def read_many(pid, addrs, vtype):
    """批量读取候选地址的当前值（changed/unchanged 用）。"""
    fmt, size = TYPE_FMT[vtype]
    reader = MemReader(pid)
    if not reader.open():
        raise OSError('无法打开进程 %d' % pid)
    out = {}
    try:
        for a in addrs:
            raw = reader.read(a, size)
            if raw is not None:
                out[a] = struct.unpack(fmt, raw)[0]
    finally:
        reader.close()
    return out
