"""Diagnose für Pokémon X/Y in Citra.

Prüft, ob und wie der Tracker die Spieldaten aus Citra lesen kann, und schreibt alles nach
diagnose_citra.txt (neben die EXE bzw. in diesen Ordner). Bitte bei laufendem Spiel starten
(Spielstand geladen, Spielfigur steht im Freien) und die Datei an Claude schicken.

Teil 1: Citras eingebaute Skript-Schnittstelle (UDP 45987) – liest Speicher über die Spiel-Adressen.
Teil 2: Bekannte Adressen von X/Y (Team, Boxen) prüfen.
Teil 3: Citra-Prozess nach dem Team durchsuchen und Spiel-Adressen den Prozess-Adressen zuordnen.
Teil 4: Alle gültigen Pokémon-Datensätze im Spielspeicher auflisten (zeigt im Kampf die Gegner).
"""
import os
import random
import socket
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pkm6  # noqa: E402
HERE = os.path.dirname(os.path.abspath(__file__))

OUT_DIR = os.environ.get("SOULLINK_APP_DIR") or os.path.dirname(
    os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
if os.path.basename(OUT_DIR).lower().startswith("programm"):
    OUT_DIR = os.path.dirname(OUT_DIR)     # nicht in „programm“ speichern – der Ordner wird bei Updates ersetzt
if os.path.isdir(os.path.join(OUT_DIR, "daten")):
    OUT_DIR = os.path.join(OUT_DIR, "daten", "diagnose")      # Tracker 2: alles Eigene liegt unter „daten“
    os.makedirs(OUT_DIR, exist_ok=True)
LOG = []


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    LOG.append(s)


# ------------------------------------------------------------------ Teil 1: Skript-Schnittstelle
PORT = 45987


class CitraRPC:
    def __init__(self):
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.settimeout(0.5)
        self.last_bad = ""
        self.ver = 1          # alte Citra-Versionen: 1, Azahar ab ~2127: 2
        self.chunk = 32

    def _req(self, typ, a1, a2):
        """Anfrage mit zwei u32-Argumenten; gibt (Typ, Daten) der Antwort zurück."""
        rid = random.getrandbits(32)
        self.s.sendto(struct.pack("<IIIIII", self.ver, rid, typ, 8, a1, a2), ("127.0.0.1", PORT))
        while True:
            data = self.s.recv(65536)
            ver, rid2, typ2, size = struct.unpack_from("<IIII", data, 0)
            if rid2 == rid:
                break
        if ver not in (1, 2) or typ2 != typ or size != len(data) - 16:
            self.last_bad = data[:48].hex()
            return None
        return data[16:]

    def _read32(self, addr, n):
        return self._req(1, addr, n)

    def detect_version(self):
        """Protokollversion herausfinden: 2 (Azahar neu) oder 1 (Citra/alt)."""
        for v, chunk in ((2, 1024), (1, 32)):
            self.ver, self.chunk = v, chunk
            try:
                r = self._req(4, 0, 0)          # Prozess abfragen (nur v2) …
                if r is not None and len(r) == 4:
                    return v
                r = self._req(1, 0x00100000, 4)  # … oder einfach lesen
                if r is not None and len(r) == 4:
                    return v
            except (socket.timeout, OSError):
                pass
        self.ver, self.chunk = 1, 32
        return None

    def select_game(self):
        """Azahar: Spiel-Prozess für Speicherzugriffe auswählen (bei Citra unnötig, Fehler werden ignoriert)."""
        info = []
        try:
            cur = self._req(4, 0, 0)
            info.append(f"ausgewählter Prozess vorher: {struct.unpack('<I', cur)[0]:#x}" if cur and len(cur) == 4
                        else "Prozessauswahl nicht unterstützt (alte Citra-Version?)")
            lst = self._req(3, 0, 16)
        except (socket.timeout, OSError) as e:
            info.append(f"Prozessliste: keine Antwort ({e.__class__.__name__})")
            return info
        if not lst or len(lst) < 4:
            info.append("Prozessliste: leer/nicht unterstützt")
            return info
        cnt = struct.unpack_from("<I", lst)[0]
        info.append(f"Prozessliste: {cnt} Einträge, Rohdaten {lst[:160].hex()}")
        if not cnt:
            return info
        esz = (len(lst) - 4) // cnt
        procs = []
        for i in range(cnt):
            e = lst[4 + i * esz:4 + (i + 1) * esz]
            pid = struct.unpack_from("<I", e)[0]
            tid = struct.unpack_from("<Q", e, 4)[0] if esz >= 12 else 0
            name = bytes(c for c in e[12:] if 32 <= c < 127).decode() if esz > 12 else ""
            procs.append((pid, tid, name))
            info.append(f"  Prozess {pid}: Titel {tid:016X} „{name}“")
        # Spiele haben Titel-IDs 00040000xxxxxxxx; sonst den mit der höchsten PID nehmen
        games = [p for p in procs if (p[1] >> 32) == 0x00040000] or [max(procs)]
        pid = games[0][0]
        self._req(4, 1, pid)
        info.append(f"  ausgewählt: Prozess {pid}")
        return info

    def read(self, addr, n):
        out = bytearray()
        while n > 0:
            k = min(n, self.chunk)
            part = self._read32(addr, k)
            if part is None or len(part) != k:
                if part is not None:
                    self.last_bad = f"Kopf ok, aber {len(part)} statt {k} Bytes Daten"
                return None
            out += part; addr += k; n -= k
        return bytes(out)


# Bekannte Adressen (Spiel-Adressen im 3DS-Speicher) aus offenen Werkzeugen
KNOWN = {
    "Team X/Y": (0x08CE1CF8, pkm6.PARTY, 6),
    "Box 1 X/Y": (0x08C861C8, pkm6.STORED, 30),
    "Team OR/AS": (0x08CFB26C, pkm6.PARTY, 6),
}


def show_mon(prefix, m):
    if not m:
        return
    log(f"{prefix} Art #{m['species']:<3} „{m['nick']}“ Lv.{m.get('level', '?')} KP {m.get('hp', '?')}/"
        f"{m.get('maxhp', '?')} PID {m['pid']:08X} EC {m['ec']:08X} Fangort {m['met']} Ei-Ort {m['egg_loc']} "
        f"OT „{m.get('ot', '')}“ {m['otid'] & 0xFFFF:05d} Ball {m['ball']} Exp {m['exp']}")


def part_rpc():
    log("== Teil 1: Citra-Skript-Schnittstelle ==")
    rpc = CitraRPC()
    v = rpc.detect_version()
    log(f"  Protokollversion: {v if v else 'unbekannt'}")
    try:
        for line in rpc.select_game():
            log("  " + line)
    except Exception as e:
        log(f"  Prozessauswahl fehlgeschlagen: {e!r}")
    try:
        code = rpc.read(0x00100000, 4)
    except (socket.timeout, OSError) as e:
        log(f"  keine Antwort ({e.__class__.__name__}) – Schnittstelle nicht aktiv")
        return None
    if code is None:
        log(f"  Antwort ungültig – {rpc.last_bad or 'leer'}")
        for ver in (0, 1, 2, 3):
            for typ, a1, a2 in ((1, 0x00100000, 4), (4, 0, 0), (3, 0, 8)):
                rid = random.getrandbits(32)
                try:
                    rpc.s.sendto(struct.pack("<IIIIII", ver, rid, typ, 8, a1, a2), ("127.0.0.1", PORT))
                    raw = rpc.s.recv(2048)
                    log(f"  Probe Version {ver} Typ {typ}: {raw[:80].hex()}")
                except (socket.timeout, OSError) as e:
                    log(f"  Probe Version {ver} Typ {typ}: keine Antwort ({e.__class__.__name__})")
        ok = False
        for a in (0x08000000, 0x08CE1CF8, 0x14000000, 0x30000000):
            rpc.last_bad = ""
            try:
                r = rpc.read(a, 16)
            except (socket.timeout, OSError) as e:
                r, rpc.last_bad = None, e.__class__.__name__
            log(f"  Test {a:08X}: {r.hex() if r is not None else 'ungültig – ' + (rpc.last_bad or 'leer')}")
            ok = ok or r is not None
        if not ok:
            return None
    else:
        log(f"  OK – Programmcode bei 0x00100000: {code.hex()}")
    t = time.time(); n = 0
    while time.time() - t < 1.0:
        rpc.read(0x08000000, 32); n += 1
    log(f"  Geschwindigkeit: {n} Anfragen/s à 32 Bytes = {n * 32 // 1024} KB/s")
    log("== Teil 2: Team 08CE1CE8 (Abstand 0x1E4) und Box 1 08C861B8 ==")
    raw = rpc.read(0x08CE1CE8, 6 * 0x1E4)
    for i in range(6 if raw else 0):
        e = raw[i * 0x1E4:(i + 1) * 0x1E4]
        m = pkm6.decode(e, party=False)
        if not m:
            continue
        show_mon(f"  Team {i + 1}:", m)
        dec = pkm6._crypt(e[pkm6.STORED:pkm6.PARTY], m["ec"])
        for tag, x in (("roh", e[pkm6.STORED:pkm6.PARTY]), ("entschl.", dec)):
            lv, hp, mx = x[4], *struct.unpack_from("<HH", x, 8)
            log(f"     Zusatz {tag}: Lv {lv} KP {hp}/{mx} | {x.hex()}")
        log(f"     Rest 0x104–0x1E4: {e[pkm6.PARTY:].hex()}")
    raw = rpc.read(0x08C861B8, 30 * pkm6.STORED)
    for i in range(30 if raw else 0):
        m = pkm6.decode(raw[i * pkm6.STORED:(i + 1) * pkm6.STORED], party=False)
        if m:
            show_mon(f"  Box 1 Platz {i + 1}:", m)
    if rpc.chunk >= 1024:
        log("== Teil 2b: Suche im Spiel-Speicher 08000000–09000000 über die Schnittstelle ==")
        t0, found = time.time(), 0
        party_at = set()
        mem = bytearray()
        for base in range(0x08000000, 0x09000000, 0x10000):
            buf = rpc.read(base, 0x10000)
            mem += buf if buf else bytes(0x10000)
        log(f"  16 MB gelesen in {time.time() - t0:.1f} s")
        log("  -- im Team-Format (260 Bytes, mit Level/KP) --")
        for addr, m in find_pkms(bytes(mem), 0x08000000, pkm6.PARTY, limit=40):
            k = addr - 0x08000000
            ext = pkm6._crypt(bytes(mem[k + 0x158:k + 0x158 + 28]), m["ec"])
            lv, hp, mx = ext[4], *struct.unpack_from("<HH", ext, 8)
            if 1 <= lv <= 100 and 0 < mx < 1000 and hp <= mx:
                m["level"], m["hp"], m["maxhp"] = lv, hp, mx
                show_mon(f"  {addr:08X} (Werte bei +158):", m)
            else:
                show_mon(f"  {addr:08X} (Werte bei +158 unbrauchbar):", m)
            found += 1
            party_at.add(addr)
        log("  -- im Box-Format (232 Bytes) --")
        for addr, m in find_pkms(bytes(mem), 0x08000000, pkm6.STORED, limit=80):
            if addr not in party_at:
                show_mon(f"  {addr:08X}:", m); found += 1
        log(f"  {found} Treffer insgesamt")
        rpc.ok_full = True
    return rpc


# ------------------------------------------------------------------ Teil 3/4: Prozess-Speicher
def find_citra():
    import memreader as M
    hits = [(pid, n) for pid, n in M.list_processes() if any(k in n.lower() for k in ("citra", "azahar", "lime3ds"))]
    return M, hits


def scan_regions(proc, min_size=8 * 1024 * 1024):
    """Große Speicherbereiche (der 3DS-Arbeitsspeicher ist 128/256 MB am Stück)."""
    return [(a, s) for a, s in proc.regions() if s >= min_size]


import re
_CAND = re.compile(rb"(?s)(?=[^\x00]...\x00\x00(?:[^\x00].|\x00[^\x00]))")


def _quick_species(buf, k):
    """Nur die Art entschlüsseln (billig), um Kandidaten auszusieben."""
    ec = struct.unpack_from("<I", buf, k)[0]
    pos = pkm6.ORDERS[((ec >> 13) & 31) % 24].index("A")
    x = ec
    for _ in range(pos * (pkm6.BLOCK // 2) + 1):
        x = (x * 0x41C64E6D + 0x6073) & 0xFFFFFFFF
    sp = struct.unpack_from("<H", buf, k + 8 + pos * pkm6.BLOCK)[0] ^ (x >> 16)
    return 1 <= sp <= pkm6.MAX_SPECIES


def find_pkms(buf, base, size, limit=400):
    """Alle gültigen PKM-Datensätze (4-Byte-ausgerichtet) in einem Puffer."""
    out, skip_to = [], 0
    end = len(buf) - size
    for mt in _CAND.finditer(buf):
        k = mt.start()
        if k % 4 or k < skip_to or k > end:
            continue
        if not _quick_species(buf, k):
            continue
        m = pkm6.decode(buf[k:k + size], party=size == pkm6.PARTY)
        if m:
            out.append((base + k, m))
            skip_to = k + pkm6.STORED
            if len(out) >= limit:
                break
    return out


def part_process(rpc):
    log("== Teil 3: Citra-Prozess ==")
    try:
        M, hits = find_citra()
    except Exception as e:
        log(f"  Prozessliste nicht lesbar: {e}"); return
    log(f"  gefunden: {hits}")
    if not hits:
        return
    party_guest = None
    if rpc:
        raw = rpc.read(KNOWN["Team X/Y"][0], 64)
        if raw and any(raw):
            party_guest = (KNOWN["Team X/Y"][0], raw)
    total = []
    for pid, name in hits:
        try:
            proc = M.Proc(pid)
            regs = scan_regions(proc)
        except Exception as e:
            log(f"  {name} ({pid}): nicht lesbar: {e!r}"); continue
        log(f"  {name} ({pid}): große Speicherbereiche: {[(hex(a), s // (1024 * 1024)) for a, s in regs]} (Adresse, MB)")
        t0 = time.time(); n0 = len(total)
        for a, s in regs:
            for off in range(0, s, 16 * 1024 * 1024):
                chunk = proc.read(a + off, min(16 * 1024 * 1024, s - off))
                if not chunk:
                    continue
                if party_guest:
                    p = chunk.find(party_guest[1])
                    if p >= 0:
                        host = a + off + p
                        log(f"  Team gefunden: Spiel-Adresse {party_guest[0]:08X} = Prozess-Adresse {host:X} "
                            f"(Bereich {a:X}+{off + p:X}, Verschiebung {host - party_guest[0]:X})")
                for addr, m in find_pkms(chunk, a + off, pkm6.PARTY, limit=60):
                    total.append((name, addr, m))
                    log(f"    Treffer in Bereich {a:X} ({s // (1024 * 1024)} MB) bei +{addr - a:X}")
        log(f"  {name}: Suche dauerte {time.time() - t0:.1f} s, {len(total) - n0} Treffer")
    log("== Teil 4: gültige Pokémon mit Team-Teil (Team, Kampf-Gegner …) ==")
    for name, addr, m in total[:80]:
        show_mon(f"  {name} {addr:X}:", m)
    if not total:
        log("  keine gefunden")


def part_hp(rpc, hp_text, species):
    """Live-KP im Kampf suchen: alle Stellen mit (KP, max. KP) und der Art in der Nähe."""
    log(f"== Teil 5: Kampf-KP suchen ({hp_text}) ==")
    try:
        hp, mx = (int(x) for x in hp_text.replace(" ", "").split("/"))
    except ValueError:
        log("  Eingabe nicht lesbar"); return
    mem = bytearray()
    for base in range(0x08000000, 0x09000000, 0x10000):
        buf = rpc.read(base, 0x10000)
        mem += buf if buf else bytes(0x10000)
    mem = bytes(mem)
    sp = {struct.pack("<H", x) for x in species}
    n = 0
    for pat, name in ((struct.pack("<HH", hp, mx), "KP,max"), (struct.pack("<HH", mx, hp), "max,KP")):
        i = mem.find(pat)
        while i >= 0 and n < 60:
            ctx = mem[max(0, i - 0x100):i + 0x100]
            near = [hex(j - 0x100) for j in range(0, len(ctx) - 1, 2) if ctx[j:j + 2] in sp]
            log(f"  {0x08000000 + i:08X} ({name}) Art in der Nähe bei {near[:6]} | {mem[i - 32:i + 32].hex()}")
            n += 1
            i = mem.find(pat, i + 1)
    log(f"  {n} Stellen")


ORT_REGIONS = ((0x00100000, 0x00A00000), (0x08000000, 0x09000000))


def part_ort(place):
    """Gebiets-Diagnose: Speicher-Schnappschuss am aktuellen Ort speichern und alle Schnappschüsse vergleichen."""
    import array
    import json
    import zlib
    log(f"== Ort-Diagnose: „{place}“ ==")
    rpc = CitraRPC()
    v = rpc.detect_version()
    if not v:
        log("  Azahar antwortet nicht – RPC-Server an?"); return
    rpc.select_game()
    snap = bytearray()
    t0 = time.time()
    for lo, hi in ORT_REGIONS:
        for base in range(lo, hi, 0x10000):
            try:
                buf = rpc.read(base, 0x10000)
            except OSError:
                buf = None
            snap += buf if buf and len(buf) == 0x10000 else bytes(0x10000)
    log(f"  {len(snap) // (1 << 20)} MB gelesen in {time.time() - t0:.1f} s")
    d = os.path.join(OUT_DIR, "ort_diagnose")
    os.makedirs(d, exist_ok=True)
    fn = os.path.join(d, f"ort_{int(time.time() * 1000)}.bin")
    open(fn, "wb").write(zlib.compress(bytes(snap), 1))
    meta_fn = os.path.join(d, "orte.json")
    try:
        meta = json.load(open(meta_fn, encoding="utf-8"))
    except Exception:
        meta = []
    meta.append({"file": os.path.basename(fn), "place": place, "t": time.time()})
    json.dump(meta, open(meta_fn, "w", encoding="utf-8"), ensure_ascii=False)
    places = sorted({m["place"].strip().lower() for m in meta})
    log(f"  gespeichert ({len(meta)} Schnappschüsse, {len(places)} verschiedene Orte)")
    if len(places) < 2:
        log("  Für den Vergleich noch an einem ANDEREN Ort nochmal ausführen."); return
    # Vergleichen: 16-Bit-Werte, die an gleichen Orten gleich und an verschiedenen Orten verschieden sind
    snaps = []
    for m in meta[-8:]:
        try:
            raw = zlib.decompress(open(os.path.join(d, m["file"]), "rb").read())
        except Exception:
            continue
        snaps.append((m["place"].strip().lower(), array.array("H", raw)))
    n = min(len(a) for _p, a in snaps)
    groups = {}
    for p, a in snaps:
        groups.setdefault(p, []).append(a)
    keys = list(groups)
    first = [groups[k][0] for k in keys]
    cands = []
    t0 = time.time()
    B = 2048
    mv = [memoryview(a).cast("B") for a in first]
    todo = []
    for b0 in range(0, n, B):
        seg = [m[2 * b0:2 * min(n, b0 + B)] for m in mv]
        if any(x != seg[0] for x in seg[1:]):
            todo.extend(range(b0, min(n, b0 + B)))
    for i in todo:
        vals = [a[i] for a in first]
        if len(set(vals)) != len(vals) or max(vals) > 2000 or min(vals) < 2:
            continue            # 0/1 sind Schalter, keine Ortsnummern
        if any(a[i] != groups[k][0][i] for k in keys for a in groups[k][1:]):
            continue
        cands.append(i)
    log(f"  Vergleich: {len(cands)} Kandidaten in {time.time() - t0:.1f} s")
    off = []
    for lo, hi in ORT_REGIONS:
        off.append((lo, (hi - lo) // 2))
    def addr(i):
        for lo, cnt in off:
            if i < cnt:
                return lo + 2 * i
            i -= cnt
        return 0
    # Ortsnummern der eingetippten Namen (wie im Fangort) – passende Kandidaten zuerst
    ids = {}
    for fn2 in (os.path.join(HERE, "orte_xy.json"), os.path.join(HERE, "..", "programm2", "gamedata_xy_de.json"),
                os.path.join(HERE, "gamedata_xy_de.json")):
        try:
            locs = json.load(open(fn2, encoding="utf-8"))
            if isinstance(locs, dict):
                locs = locs["locations"]
            for k in keys:
                ids[k] = {i for i, nme in enumerate(locs) if (nme or "").strip().lower() == k}
            break
        except Exception:
            pass
    log("  Ortsnummern laut Fangort-Liste: " + ", ".join(f"{k}={sorted(v)}" for k, v in ids.items()))
    hit = [i for i in cands if ids and all(groups[k][0][i] in ids.get(k, ()) for k in keys)]
    rest = [i for i in cands if i not in set(hit)]
    log("  Adresse  | " + " | ".join(keys))
    for i in hit[:60]:
        log(f"  {addr(i):08X} | " + " | ".join(str(groups[k][0][i]) for k in keys) + "   ← passt zur Fangort-Nummer")
    for i in rest[:300]:
        log(f"  {addr(i):08X} | " + " | ".join(str(groups[k][0][i]) for k in keys))


def part_zonen(root):
    """Zonentabelle (Zone -> Ortsnummer) in einem RomFS-Dump von Pokémon X/Y suchen.
    Bekannt aus der Ort-Diagnose: Zone 261/262/263 = Route 4/5/6 (Ort 20/28/34), Zone 64 = Illumina City (Ort 22)."""
    import json
    log(f"== Zonentabelle suchen in: {root} ==")
    files = []
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            path = os.path.join(dp, fn)
            try:
                if os.path.getsize(path) <= 4 * 1024 * 1024:
                    files.append(path)
            except OSError:
                pass
    # Zonendaten liegen bei X/Y in a/0/1/… – die zuerst, dann kleine Dateien zuerst
    files.sort(key=lambda p: (0 if os.sep.join(("a", "0", "1")) in p or "a/0/1" in p else 1, os.path.getsize(p)))
    log(f"  {len(files)} Dateien")
    t0 = time.time()
    k20 = struct.pack("<H", 20)
    found = None
    for path in files:
        try:
            d = open(path, "rb").read()
        except OSError:
            continue
        i = d.find(k20)
        while i >= 0 and not found:
            for S in range(8, 0x200, 2):
                if d[i + S:i + S + 2] == b"\x1c\x00" and d[i + 2 * S:i + 2 * S + 2] == b"\x22\x00":
                    j = i - (261 - 64) * S
                    if j >= 0 and d[j:j + 2] == b"\x16\x00":
                        found = (path, i - 261 * S, S, d)
                        break
            i = d.find(k20, i + 1)
        if found:
            break
    log(f"  Suche dauerte {time.time() - t0:.0f} s")
    if not found:
        log("  Nicht gefunden. Dateien (Größe):")
        for path in sorted(files, key=lambda p: os.path.getsize(p))[-40:]:
            log(f"    {os.path.relpath(path, root)}  {os.path.getsize(path)}")
        return
    path, base, S, d = found
    table = []
    z = 0
    while base + z * S + 2 <= len(d) and z < 2000:
        table.append(struct.unpack_from("<H", d, base + z * S)[0] if base + z * S >= 0 else 0)
        z += 1
    log(f"  GEFUNDEN in {os.path.relpath(path, root)}: Abstand {S:#x}, {len(table)} Zonen")
    out = os.path.join(OUT_DIR, "zonen_xy.json")
    json.dump({"file": os.path.relpath(path, root), "stride": S, "zones": table}, open(out, "w", encoding="utf-8"))
    log(f"  gespeichert: {out}")
    log("  Zone 261-263: " + ", ".join(str(table[x]) for x in (261, 262, 263)) + f" · Zone 64: {table[64]}")


def _rpc_game():
    rpc = CitraRPC()
    if not rpc.detect_version():
        log("  Azahar antwortet nicht – RPC-Server an?")
        return None
    rpc.select_game()
    return rpc


def part_geld(money, badges):
    """Geld und Orden im Spielspeicher finden (für Orden/Level-Cap bei X/Y)."""
    log(f"== Geld/Orden: Geld {money}, Orden {badges} ==")
    rpc = _rpc_game()
    if not rpc:
        return
    mem = bytearray()
    for base in range(0x08000000, 0x09000000, 0x10000):
        try:
            buf = rpc.read(base, 0x10000)
        except OSError:
            buf = None
        mem += buf if buf and len(buf) == 0x10000 else bytes(0x10000)
    key = struct.pack("<I", money)
    i = mem.find(key)
    n = 0
    while i >= 0 and n < 40:
        if i % 4 == 0:
            ctx = bytes(mem[i:i + 16])
            log(f"  {0x08000000 + i:08X}: {ctx.hex()}  (Byte +4: {ctx[4]}, Bits: {bin(ctx[4]).count('1')})")
            n += 1
        i = mem.find(key, i + 1)
    log(f"  {n} Stellen")


def part_zone_live(seconds=60):
    """Zone live beobachten: jede Änderung mit Uhrzeit (Gebietswechsel-Verzögerung messen)."""
    log("== Zone live beobachten (60 s) – jetzt zwischen Gebieten hin- und herlaufen ==")
    rpc = _rpc_game()
    if not rpc:
        return
    last, t0 = None, time.time()
    print("Läuft … Notiere dir grob, wann im Spiel der Ortsname eingeblendet wird.")
    while time.time() - t0 < seconds:
        try:
            p = struct.unpack("<I", rpc.read(0x006D331C, 4))[0]
            z = struct.unpack("<I", rpc.read(p + 0x1C, 4))[0]
        except Exception as e:
            z = f"Fehler {e.__class__.__name__}"
        if z != last:
            log(f"  {time.strftime('%H:%M:%S')}.{int((time.time() % 1) * 10)}  Zone {z}")
            print(f"  Zone {z}")
            last = z
        time.sleep(0.05)


def part_kampf_ort(where):
    """Wilder Kampf: ganzen Spiel-Speicher sichern, um den Kampf-Ort zu finden (Vergleich mehrerer Routen)."""
    import zlib
    log(f"== Kampf-Ort: Speicher sichern ({where}) ==")
    rpc = _rpc_game()
    if not rpc:
        return
    mem = bytearray()
    for base in range(0x08000000, 0x09000000, 0x10000):
        try:
            buf = rpc.read(base, 0x10000)
        except OSError:
            buf = None
        mem += buf if buf and len(buf) == 0x10000 else bytes(0x10000)
    d = os.path.join(OUT_DIR, "ort_diagnose")
    os.makedirs(d, exist_ok=True)
    safe = "".join(c if c.isalnum() else "_" for c in where)[:30] or "ort"
    fn = os.path.join(d, f"kampf_{safe}_{time.strftime('%H%M%S')}.bin.z")
    with open(fn, "wb") as f:
        f.write(zlib.compress(bytes(mem), 6))
    log(f"  gespeichert: {fn} ({os.path.getsize(fn) // 1024} KB)")
    print(f"\nGespeichert: {fn}")
    # Sonne/Mond, Ultra Sonne/Ultra Mond (Gen 7) liegen in einem anderen Speicherbereich: auch den sichern
    lo, hi = 0x30000000, 0x34800000
    try:
        probe = rpc.read(0x33F00000, 0x10000)
    except OSError:
        probe = None
    if probe and any(probe):
        log("  Gen-7-Speicher gefunden – sichere zusätzlich 0x30000000–0x34800000 (dauert etwas) …")
        print("Gen-7-Spiel erkannt – sichere noch einen zweiten Bereich, das dauert etwas …", flush=True)
        comp = zlib.compressobj(6)
        fn7 = fn.replace(".bin.z", "_gen7.bin.z")
        with open(fn7, "wb") as f:
            for base in range(lo, hi, 0x10000):
                try:
                    buf = rpc.read(base, 0x10000)
                except OSError:
                    buf = None
                f.write(comp.compress(buf if buf and len(buf) == 0x10000 else bytes(0x10000)))
            f.write(comp.flush())
        log(f"  gespeichert: {fn7} ({os.path.getsize(fn7) // 1024} KB)")
        print(f"Gespeichert: {fn7}")


GAME_NAMES = {"hg": "HeartGold", "ss": "SoulSilver", "platin": "Platin", "b2": "Schwarz2", "e": "Smaragd", "fr": "Feuerrot", "lg": "Blattgruen", "x": "X", "y": "Y", "or": "Omega Rubin", "as": "Alpha Saphir", "us": "Ultra Sonne", "um": "Ultra Mond"}
SITUATIONS = {"1": ("wild", "wilder Kampf"), "2": ("trainer", "Trainerkampf"), "3": ("draussen", "draußen, kein Kampf"),
              "4": ("box", "draußen, Pokémon in Box 1 Platz 1")}


def _ask(text, default=""):
    try:
        v = input(text).strip()
    except EOFError:
        v = ""
    return v or default


def _melonds():
    """melonDS mit laufendem DS-Spiel suchen (für Abzüge von DS-Spielen)."""
    try:
        import memreader
        procs = [(p, n) for p, n in memreader.find_emulator_pids() if "melon" in n.lower()]
        if not procs:
            return None
        print("melonDS gefunden – suche das Spiel im Speicher (kann bis zu einer Minute dauern) …", flush=True)
        for pid, name in procs:
            m = memreader.NDSMemory(pid)
            if m.locate(log=lambda *a: None):
                return m
    except Exception as e:
        print("melonDS-Suche fehlgeschlagen:", e)
    return None


def _dump_range(rpc, lo, hi, label):
    """Bereich in 64-KB-Stücken lesen und gepackt zurückgeben (mit Fortschritt)."""
    import zlib
    comp = zlib.compressobj(6)
    out = []
    n = (hi - lo) // 0x10000
    for i, base in enumerate(range(lo, hi, 0x10000)):
        try:
            buf = rpc.read(base, 0x10000)
        except OSError:
            buf = None
        out.append(comp.compress(buf if buf and len(buf) == 0x10000 else bytes(0x10000)))
        if i % 64 == 0 or i == n - 1:
            print(f"\r  {label}: {100 * (i + 1) // n:3d} %", end="", flush=True)
    out.append(comp.flush())
    print()
    return b"".join(out)


def part_abzug():
    """Geführter Speicherabzug: fragt Situation, Ort und Geld ab und packt alles in EINE Zip-Datei."""
    import json as _json
    import zipfile
    gba = None
    try:
        from mgba_client import MGBAClient
        gba = MGBAClient(timeout=0.5)
        code = gba.connect()
    except Exception:
        gba = None
    nds = None
    if not gba:
        nds = _melonds()
    rpc = gba or nds or _rpc_game()
    if not rpc:
        print("Weder mGBA (mit Skript), Azahar (RPC-Server an?) noch melonDS (mit geladenem Spielstand) gefunden.")
        return False
    game, title, procs = None, None, []
    if nds:
        game = nds.game
        print(f"melonDS gefunden – Spiel: {game}")
    if gba:
        game = {"BPE": "e", "BPR": "fr", "BPG": "lg"}.get(code[:3])
        print(f"mGBA verbunden – Spielcode {code}")
    try:
        if gba or nds:
            raise RuntimeError
        from azahar import AzaharRPC, TITLES
        a = AzaharRPC()
        a.connect()
        title = a.title
        game = TITLES.get(a.title)
        procs = [(p, f"{t:016X}") for p, t in a.processes()]
    except Exception:
        pass
    try:
        if gba or nds:
            raise OSError
        gen7 = game in ("us", "um") or any(rpc.read(0x33F00000, 0x10000) or b"")
    except OSError:
        gen7 = game in ("us", "um") and not gba and not nds
    print(f"\nSpiel: {GAME_NAMES.get(game, 'unbekannt')}{' · 7. Generation erkannt' if gen7 else ''}"
          f"  (Titel-ID {title or 0:016X})\n")
    print("Was ist gerade auf dem Bildschirm?")
    for k, (_, t) in SITUATIONS.items():
        print(f"  {k} = {t}")
    sit = _ask("Zahl: ", "1")
    key, sit_text = SITUATIONS.get(sit, SITUATIONS["1"])
    where = _ask("Wo bist du (z. B. Route 1)? ", "?")
    money = _ask("Wie viel Geld hast du (nur die Zahl)? ", "")
    extra = ""
    if key == "wild":
        extra = _ask("Welches wilde Pokémon mit Level (z. B. Yungpick Lv3)? ", "")
    elif key == "trainer":
        extra = _ask("Gegen wen (z. B. Hau)? ", "")
    elif key == "box":
        extra = _ask("Welches Pokémon liegt in Box 1 Platz 1 (mit Level)? ", "")
    hp = _ask("KP deines ersten Pokémon (z. B. 18/22, leer = egal): ", "")
    print("\nSichere Speicher … bitte das Spiel nicht weiterspielen, bis „Fertig“ kommt.")
    t0 = time.time()
    if nds:
        parts = {"speicher_02000000.bin.z": _dump_range(rpc, 0x02000000, 0x02400000, "DS-Speicher")}
    elif gba:
        parts = {"speicher_02000000.bin.z": _dump_range(rpc, 0x02000000, 0x02040000, "EWRAM"),
                 "speicher_03000000.bin.z": _dump_range(rpc, 0x03000000, 0x03010000, "IWRAM")}
    else:
        parts = {"speicher_08000000.bin.z": _dump_range(rpc, 0x08000000, 0x09000000, "Bereich 1")}
    if gen7:
        parts["speicher_30000000.bin.z"] = _dump_range(rpc, 0x30000000, 0x34800000, "Bereich 2 (Gen 7)")
    info = {"spiel": game, "titel_id": f"{title or 0:016X}", "prozesse": procs, "gen7": gen7, "situation": sit_text, "ort": where, "geld": money, "info": extra, "kp": hp,
            "zeit": time.strftime("%Y-%m-%d %H:%M:%S"), "dauer_s": round(time.time() - t0, 1)}
    d = os.path.join(OUT_DIR, "abzuege")
    os.makedirs(d, exist_ok=True)
    safe = lambda x: "".join(c if c.isalnum() else "_" for c in x)[:24].strip("_")
    fn = os.path.join(d, "_".join(filter(None, [GAME_NAMES.get(game, "Spiel").replace(" ", ""), key, safe(where),
                                                 ("Geld" + safe(money)) if money else "", time.strftime("%H%M%S")])) + ".zip")
    with zipfile.ZipFile(fn, "w", zipfile.ZIP_STORED) as z:
        for name, data in parts.items():
            z.writestr(name, data)
        z.writestr("info.json", _json.dumps(info, ensure_ascii=False, indent=1))
    log(f"Abzug: {info} -> {fn}")
    print(f"\nFertig ({info['dauer_s']} s). Gespeichert:\n  {fn}\nDiese Datei bitte an Claude schicken.")
    return True


def main():
    log(f"Diagnose Citra · {time.strftime('%Y-%m-%d %H:%M:%S')} · Python {sys.version.split()[0]} · {sys.platform}")
    mode = (sys.argv[1] if len(sys.argv) > 1 else "").strip()
    if not mode and sys.stdin and sys.stdin.isatty():
        print("SoulLink-Diagnose\n  Enter = Speicherabzug machen (empfohlen)\n  x     = weitere Optionen (alte Diagnose)")
        if _ask("> ", "").lower() != "x":
            while True:
                try:
                    part_abzug()
                except Exception as e:
                    print(f"Fehler: {e!r}")
                    log(f"  Fehler: {e!r}")
                if _ask("\nNoch einen Abzug machen? Enter = ja, n = beenden: ", "").lower().startswith("n"):
                    break
            path = os.path.join(OUT_DIR, "diagnose_citra.txt")
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n".join(LOG) + "\n\n")
            return
        print("Wo steht deine Spielfigur gerade?\n  1 = im Freien (kein Kampf)\n  2 = in einem wilden Kampf\n"
              "  3 = in einer Horde\n  4 = in einem Trainerkampf\n  5 = Ort-Diagnose (Gebietserkennung)\n  6 = Zonentabelle aus RomFS-Dump suchen\n  7 = Geld/Orden finden\n  8 = Gebietswechsel live messen\n  9 = Kampf-Ort sichern (in einem wilden Kampf)")
        mode = input("Zahl eingeben und Enter: ").strip()
    log(f"Situation: {mode or '?'}")
    if mode in ("7", "8", "9"):
        try:
            if mode == "9":
                part_kampf_ort(input("Auf welcher Route / in welchem Gebiet bist du? ").strip())
            elif mode == "7":
                money = int(input("Wie viel Geld hast du gerade (Zahl, ohne Punkt)? ").strip().replace(".", ""))
                badges = input("Wie viele Orden hast du? ").strip()
                part_geld(money, badges)
            else:
                part_zone_live()
        except Exception as e:
            log(f"  Fehler: {e!r}")
        path = os.path.join(OUT_DIR, "diagnose_citra.txt")
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(LOG) + "\n\n")
        print(f"\nGespeichert in: {path}")
        if sys.stdin and sys.stdin.isatty():
            input("Enter zum Beenden …")
        return
    if mode == "6":
        cands = []
        for base in (os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")):
            for emu in ("Azahar", "azahar", "Citra", "citra", "Lime3DS"):
                if base:
                    cands.append(os.path.join(base, emu, "dump", "romfs"))
        root = next((c for c in cands if os.path.isdir(c)), "")
        if sys.stdin and sys.stdin.isatty():
            print(f"RomFS-Ordner{' (Enter = ' + root + ')' if root else ''}:")
            got = input("Ordner einfügen und Enter: ").strip().strip('"')
            root = got or root
        try:
            if not root or not os.path.isdir(root):
                log(f"  Ordner nicht gefunden: {root!r}")
            else:
                part_zonen(root)
        except Exception as e:
            log(f"  Fehler Zonensuche: {e!r}")
        path = os.path.join(OUT_DIR, "diagnose_citra.txt")
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(LOG) + "\n\n")
        print(f"\nGespeichert in: {path}")
        if sys.stdin and sys.stdin.isatty():
            input("Enter zum Beenden …")
        return
    if mode == "5":
        place = input("Wo stehst du genau? (z. B. Route 4 oder Illumina City): ").strip() if sys.stdin and sys.stdin.isatty() else "?"
        try:
            part_ort(place or "?")
        except Exception as e:
            log(f"  Fehler Ort-Diagnose: {e!r}")
        path = os.path.join(OUT_DIR, "diagnose_citra.txt")
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(LOG) + "\n\n")
        print(f"\nGespeichert in: {path}")
        if sys.stdin and sys.stdin.isatty():
            input("Enter zum Beenden …")
        return
    hp_text = ""
    if mode in ("2", "3", "4") and sys.stdin and sys.stdin.isatty():
        hp_text = input("KP deines Pokémon im Kampf, z. B. 7/16 (leer = überspringen): ").strip()
    rpc = None
    try:
        rpc = part_rpc()
    except Exception as e:
        log(f"  Fehler Teil 1/2: {e!r}")
    try:
        if rpc and getattr(rpc, "ok_full", False):
            log("== Teil 3/4 übersprungen (Schnittstelle funktioniert) ==")
        else:
            part_process(rpc)
    except Exception as e:
        log(f"  Fehler Teil 3/4: {e!r}")
    if hp_text and rpc:
        try:
            raw = rpc.read(0x08CE1CE8, 6 * 0x1E4)
            spc = [m["species"] for m in (pkm6.decode(raw[i * 0x1E4:i * 0x1E4 + 232], party=False) for i in range(6)) if m]
            part_hp(rpc, hp_text, spc)
        except Exception as e:
            log(f"  Fehler Teil 5: {e!r}")
    path = os.path.join(OUT_DIR, "diagnose_citra.txt")
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(LOG) + "\n\n")
    print(f"\nGespeichert in: {path}\nBitte diese Datei an Claude schicken.")
    if sys.stdin and sys.stdin.isatty():
        input("Enter zum Beenden …")


if __name__ == "__main__":
    main()
