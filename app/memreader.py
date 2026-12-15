"""Liest den NDS-Hauptspeicher (4 MB) direkt aus einem laufenden Emulator-Prozess (melonDS).

Windows: ReadProcessMemory über ctypes. Linux: /proc/<pid>/mem (zum Testen).
Der RAM-Block wird über die ROM-Header-Kopie am RAM-Ende gefunden
("POKEMON PL\\0\\0CPUD" bei Offset 0x3FFE00) und mit einem gültigen Team geprüft.
"""
import os
import struct
import sys

# ROM-Header-Kopie am RAM-Ende: Spielname + Spielcode
SIGNATURES = {b"POKEMON PL\x00\x00CPUD": "platin", b"POKEMON B2\x00\x00IRED": "b2",
              b"POKEMON HG\x00\x00IPKD": "hg", b"POKEMON SS\x00\x00IPGD": "ss"}
SIGNATURE = b"POKEMON PL\x00\x00CPUD"
SIG_OFFSET = 0x3FFE00
RAM_SIZE = 0x400000
CHUNK = 16 * 1024 * 1024


class EmulatorNotFound(Exception):
    pass


# ----------------------------------------------------------------- Plattform: Windows
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_VM_READ = 0x0010
    PROCESS_QUERY_INFORMATION = 0x0400
    MEM_COMMIT = 0x1000
    PAGE_NOACCESS, PAGE_GUARD = 0x01, 0x100
    TH32CS_SNAPPROCESS = 0x2

    class MEMORY_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                    ("AllocationProtect", wintypes.DWORD), ("PartitionId", wintypes.WORD),
                    ("RegionSize", ctypes.c_size_t), ("State", wintypes.DWORD),
                    ("Protect", wintypes.DWORD), ("Type", wintypes.DWORD)]

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(MEMORY_BASIC_INFORMATION), ctypes.c_size_t]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k32.WriteProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    PROCESS_VM_WRITE, PROCESS_VM_OPERATION = 0x0020, 0x0008

    def list_processes():
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        out = []
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out.append((entry.th32ProcessID, entry.szExeFile))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
        k32.CloseHandle(snap)
        return out

    class Proc:
        def __init__(self, pid):
            self.pid = pid
            self.h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
            if not self.h:
                raise EmulatorNotFound("Kein Zugriff auf den Emulator-Prozess (Programm evtl. als Administrator starten).")

        def regions(self):
            addr, mbi = 0, MEMORY_BASIC_INFORMATION()
            while k32.VirtualQueryEx(self.h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
                size = mbi.RegionSize
                if mbi.State == MEM_COMMIT and not (mbi.Protect & (PAGE_NOACCESS | PAGE_GUARD)) and mbi.Protect:
                    yield (mbi.BaseAddress or 0), size
                addr = (mbi.BaseAddress or 0) + size
                if addr >= 0x7FFFFFFFFFFF:
                    break

        def write(self, addr, data):
            """Nur für gezielte Änderungen (z. B. Sonderbonbons). Eigener Zugriff mit Schreibrecht."""
            if not getattr(self, "hw", None):
                self.hw = k32.OpenProcess(PROCESS_VM_WRITE | PROCESS_VM_OPERATION, False, self.pid)
                if not self.hw:
                    raise IOError("Kein Schreibzugriff auf den Emulator.")
            done = ctypes.c_size_t()
            if not k32.WriteProcessMemory(self.hw, ctypes.c_void_p(addr), data, len(data), ctypes.byref(done)) \
                    or done.value != len(data):
                raise IOError("Schreiben in den Emulator fehlgeschlagen.")

        def read(self, addr, size):
            buf = ctypes.create_string_buffer(size)
            got = ctypes.c_size_t()
            if not k32.ReadProcessMemory(self.h, ctypes.c_void_p(addr), buf, size, ctypes.byref(got)):
                return None
            return buf.raw[:got.value]

# ----------------------------------------------------------------- Plattform: Linux
else:
    def list_processes():
        out = []
        for d in os.listdir("/proc"):
            if d.isdigit():
                try:
                    out.append((int(d), open(f"/proc/{d}/comm").read().strip()))
                except OSError:
                    pass
        return out

    class Proc:
        def __init__(self, pid):
            self.pid = pid
            try:
                self.mem = open(f"/proc/{pid}/mem", "rb", buffering=0)
            except OSError as e:
                raise EmulatorNotFound(f"Kein Zugriff auf Prozess {pid}: {e}")

        def regions(self):
            for line in open(f"/proc/{self.pid}/maps"):
                parts = line.split()
                lo, hi = (int(x, 16) for x in parts[0].split("-"))
                if parts[1].startswith("r"):
                    yield lo, hi - lo

        def write(self, addr, data):
            with open(f"/proc/{self.pid}/mem", "r+b", buffering=0) as f:
                f.seek(addr)
                f.write(data)

        def read(self, addr, size):
            try:
                self.mem.seek(addr)
                return self.mem.read(size)
            except (OSError, ValueError, OverflowError):
                return None


# ----------------------------------------------------------------- gemeinsam
EMULATOR_NAMES = ("melonds", "desmume")


def find_emulator_pids(name_filter=None):
    res = []
    for pid, name in list_processes():
        n = name.lower()
        if name_filter:
            if name_filter.lower() in n:
                res.append((pid, name))
        elif any(e in n for e in EMULATOR_NAMES):
            res.append((pid, name))
    return res


def _looks_valid(read_ram, game="platin"):
    """Prüft, ob der gefundene Block wirklich das laufende Spiel ist (gültiger Spielstand + Team)."""
    if game in ("hg", "ss"):
        try:
            from hgss_mem import HGSSReader
        except ImportError:
            # noch kein Leser (nur Diagnose): der ganze 4-MB-Block muss lesbar sein und Daten enthalten
            # (melonDS hat Spiegel-Bereiche, die nur teilweise eingeblendet sind)
            filled = 0
            for o in range(0, RAM_SIZE, 0x10000):
                try:
                    d = read_ram(0x02000000 + o, 0x10000)
                except Exception:
                    return False
                filled += d.count(0) < len(d)
            return filled >= 56
        return HGSSReader(read_ram, game).save_base() is not None
    if game == "b2":
        from b2_mem import B2Reader
        return B2Reader(read_ram).save_base() is not None
    from platin_mem import PlatinReader
    return PlatinReader(read_ram).save_base() is not None


class NDSMemory:
    """Verbindung zum DS-Arbeitsspeicher in einem Emulator-Prozess."""

    def __init__(self, pid):
        self.proc = Proc(pid)
        self.base = None
        self.game = None

    def locate(self, log=print, only=None):
        cands = []
        for start, size in self.proc.regions():
            pos = 0
            while pos < size:
                n = min(CHUNK + 16, size - pos)
                data = self.proc.read(start + pos, n)
                if data:
                    for sig, game in SIGNATURES.items():
                        if only and game != only:
                            continue
                        i = data.find(sig)
                        while i != -1:
                            cands.append((start + pos + i - SIG_OFFSET, game, sig))
                            i = data.find(sig, i + 1)
                pos += CHUNK
        for base, game, sig in cands:
            self.base = base
            try:
                if self.read(0x023FFE00, 16) == sig and _looks_valid(self.read, game):
                    self.game = game
                    log(f"DS-Arbeitsspeicher gefunden bei 0x{base:X} ({ {'b2': 'Schwarz 2', 'hg': 'HeartGold', 'ss': 'SoulSilver'}.get(game, 'Platin')})")
                    return True
            except Exception:
                pass
        self.base = None
        return False

    def still_same(self):
        """Läuft im Emulator noch dasselbe Spiel? (Kopfzeile der ROM im Arbeitsspeicher)"""
        want = next((sig for sig, g in SIGNATURES.items() if g == self.game), None)
        try:
            return want is not None and self.read(0x023FFE00, 16) == want
        except Exception:
            return False

    def write(self, addr, data):
        off = (addr - 0x02000000) & (RAM_SIZE - 1)
        self.proc.write(self.base + off, bytes(data))

    def read(self, addr, size):
        off = (addr - 0x02000000) & (RAM_SIZE - 1)
        data = self.proc.read(self.base + off, size)
        if data is None or len(data) < size:
            raise IOError("Lesen aus dem Emulator fehlgeschlagen (Emulator geschlossen?)")
        return data
