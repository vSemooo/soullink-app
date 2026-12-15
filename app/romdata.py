"""Liest Typen, Basiswerte, Entwicklungen, Attacken-Listen und Level-Caps aus der
(evtl. randomisierten) ROM – braucht: pip install ndspy."""
import struct

# Arenaleiter in Orden-Reihenfolge, dann Top Vier, dann Champ (Trainer-Nummern)
PLATIN_BOSSES = [246, 315, 318, 317, 316, 250, 319, 320], [261, 262, 263, 264], 267
B2_BOSSES = [156, 157, 154, 153, 158, 155, 159, 160], [38, 39, 40, 41], 341


def _narc(rom, path):
    import ndspy.narc
    return ndspy.narc.NARC(rom.getFileByName(path)).files


def _caps(levels_of, bosses):
    gyms, e4, champ = bosses
    caps = [levels_of(t) for t in gyms]
    return {"gyms": caps, "e4": [levels_of(t) for t in e4], "champ": levels_of(champ)}


def _read_platin(rom):
    files = _narc(rom, "poketool/personal/pl_personal.narc")[:494]
    types = [[f[6], f[7]] if len(f) >= 8 else [0, 0] for f in files]
    base = [list(f[0:6]) + [f[0x13]] if len(f) >= 0x14 else [0] * 7 for f in files]
    evo_f = _narc(rom, "poketool/personal/evo.narc")
    evos = []
    for sp in range(494):
        e = []
        for i in range(7):
            m, p, t = struct.unpack_from("<HHH", evo_f[sp], i * 6)
            if m and t:
                e.append([m, p, t])
        evos.append(e)
    lrn_f = _narc(rom, "poketool/personal/wotbl.narc")
    learn = []
    for sp in range(494):
        d, out = lrn_f[sp], []
        for i in range(0, len(d) - 1, 2):
            v = struct.unpack_from("<H", d, i)[0]
            if v == 0xFFFF:
                break
            out.append([v >> 9, v & 0x1FF])
        learn.append(out)
    td, tp = _narc(rom, "poketool/trainer/trdata.narc"), _narc(rom, "poketool/trainer/trpoke.narc")

    def lv(t):
        n = td[t][3]
        sz = len(tp[t]) // n if n else 0
        return max(struct.unpack_from("<H", tp[t], k * sz + 2)[0] for k in range(n)) if n else 0
    return {"types": types, "base": base, "evos": evos, "learn": learn, "caps": _caps(lv, PLATIN_BOSSES)}


def _read_b2(rom):
    files = _narc(rom, "a/0/1/6")[:650]
    types = [[f[6], f[7]] for f in files]
    base = [list(f[0:6]) + [f[0x15]] for f in files]
    evo_f = _narc(rom, "a/0/1/9")
    evos = []
    for sp in range(650):
        e = []
        for i in range(7):
            m, p, t = struct.unpack_from("<HHH", evo_f[sp], i * 6)
            if m and t:
                # Gen 5 hat Methode 7 (Tausch gegen bestimmtes Pokémon) eingeschoben -> auf Gen-4-Nummern abbilden
                m = 100 if m == 7 else (m - 1 if m > 7 else m)
                e.append([m, p, t])
        evos.append(e)
    lrn_f = _narc(rom, "a/0/1/8")
    learn = []
    for sp in range(650):
        d, out = lrn_f[sp], []
        for i in range(0, len(d) - 3, 4):
            mv, l = struct.unpack_from("<HH", d, i)
            if mv == 0xFFFF:
                break
            out.append([l, mv])
        learn.append(out)
    td, tp = _narc(rom, "a/0/9/1"), _narc(rom, "a/0/9/2")

    def lv(t):
        fmt, n = td[t][0], td[t][3]
        sz = len(tp[t]) // n if n else 0
        return max(tp[t][k * sz + 2] for k in range(n)) if n else 0
    return {"types": types, "base": base, "evos": evos, "learn": learn, "caps": _caps(lv, B2_BOSSES)}


def read_rom(rom):
    code = bytes(rom.idCode)
    if code[:3] in (b"IRE", b"IRD"):
        d = _read_b2(rom)
    elif code[:3] == b"CPU":
        d = _read_platin(rom)
    else:
        raise ValueError(f"Keine Pokémon-Platin- oder Schwarz-2-ROM (Spielcode {code.decode(errors='replace')})")
    d["code"] = code.decode()
    return d


def read_rom_file(path):
    import ndspy.rom
    return read_rom(ndspy.rom.NintendoDSRom.fromFile(path))


def read_rom_bytes(data):
    import ndspy.rom
    return read_rom(ndspy.rom.NintendoDSRom(data))


# ältere Aufrufe
def load_types_from_rom(path):
    return read_rom_file(path)["types"]


def load_personal_from_rom(path):
    d = read_rom_file(path)
    return d["code"], d["types"], d["base"]


def load_types_from_bytes(data):
    d = read_rom_bytes(data)
    return d["code"], d["types"], d["base"]
