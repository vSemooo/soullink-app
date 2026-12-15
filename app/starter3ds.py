"""Starter aus einer (randomisierten) USUM-ROM lesen.

Der Randomizer ändert nur die Geschenk-Daten (RomFS a/1/5/9, Datei 0: je 0x14 Bytes,
Art u16, Form u8, Level u8); die Auswahl-Szene im Spiel zeigt weiter Bauz/Flamiau/Robball.
Gelesen werden nur die nötigen Bytes (die ROM ist mehrere GB groß).
Unterstützt: .cxi (NCCH) und .3ds (NCSD, Partition 0) – beides nur unverschlüsselt.
"""
import os
import struct

GIFT_PATH = {"us": "a/1/5/9", "um": "a/1/5/9"}
ORIG = (722, 725, 728)                      # Bauz, Flamiau, Robball (Reihenfolge der Geschenk-Tabelle)
_CACHE = {}


class RomError(Exception):
    pass


def _ncch_offset(f):
    f.seek(0x100)
    magic = f.read(4)
    if magic == b"NCCH":
        return 0
    if magic == b"NCSD":
        f.seek(0x120)
        off, _size = struct.unpack("<II", f.read(8))
        return off * 0x200
    raise RomError("keine 3DS-ROM (.cxi/.3ds)")


def _romfs_level3(f, ncch):
    f.seek(ncch + 0x188)
    flags = f.read(8)
    if not flags[7] & 0x04:
        raise RomError("ROM ist verschlüsselt")
    f.seek(ncch + 0x1B0)
    romfs_off, romfs_size = struct.unpack("<II", f.read(8))
    if not romfs_size:
        raise RomError("ROM hat kein RomFS")
    base = ncch + romfs_off * 0x200
    f.seek(base)
    hdr = f.read(0x60)
    if hdr[:4] != b"IVFC":
        raise RomError("RomFS-Kopf fehlt")
    master = struct.unpack_from("<I", hdr, 0x8)[0]
    blog = struct.unpack_from("<I", hdr, 0x4C)[0]        # Level 3: Blockgröße (log2)
    bs = 1 << blog
    return base + ((0x60 + master + bs - 1) // bs) * bs


def _find_file(f, l3, path):
    f.seek(l3)
    h = struct.unpack("<10I", f.read(0x28))
    dir_meta, file_meta, data_off = l3 + h[3], l3 + h[7], l3 + h[9]

    def name_at(base, off, hdr_len):
        f.seek(base + off)
        ent = f.read(hdr_len)
        nlen = struct.unpack_from("<I", ent, hdr_len - 4)[0]
        return ent, f.read(nlen).decode("utf-16-le", "replace")

    def find_child_dir(dir_off, name):
        ent, _ = name_at(dir_meta, dir_off, 0x18)
        child = struct.unpack_from("<I", ent, 0x8)[0]
        while child != 0xFFFFFFFF:
            e, n = name_at(dir_meta, child, 0x18)
            if n == name:
                return child
            child = struct.unpack_from("<I", e, 0x4)[0]       # nächster Geschwister-Ordner
        raise RomError(f"Ordner {name} fehlt")

    def find_file_in(dir_off, name):
        ent, _ = name_at(dir_meta, dir_off, 0x18)
        fo = struct.unpack_from("<I", ent, 0xC)[0]
        while fo != 0xFFFFFFFF:
            e, n = name_at(file_meta, fo, 0x20)
            if n == name:
                off, size = struct.unpack_from("<QQ", e, 0x8)
                return data_off + off, size
            fo = struct.unpack_from("<I", e, 0x4)[0]
        raise RomError(f"Datei {name} fehlt")

    parts = path.split("/")
    d = 0
    for p in parts[:-1]:
        d = find_child_dir(d, p)
    return find_file_in(d, parts[-1])


def _garc_file0(f, off, size):
    f.seek(off)
    head = f.read(0x1C)
    if head[:4] != b"CRAG":
        raise RomError("GARC fehlt")
    hlen = struct.unpack_from("<I", head, 4)[0]
    data_start = struct.unpack_from("<I", head, 0x10)[0]
    f.seek(off + hlen)
    fato = f.read(0xC)
    if fato[:4] != b"OTAF":
        raise RomError("GARC: FATO fehlt")
    fato_len = struct.unpack_from("<I", fato, 4)[0]
    f.seek(off + hlen + fato_len)
    fatb = f.read(0x10 + 12)
    if fatb[:4] != b"BTAF":
        raise RomError("GARC: FATB fehlt")
    vec = struct.unpack_from("<I", fatb, 0xC)[0]
    if not vec & 1:
        raise RomError("GARC: Datei 0 fehlt")
    start, end, length = struct.unpack_from("<III", fatb, 0x10)
    if not 0 < length <= 0x10000:
        raise RomError("GARC: Größe unplausibel")
    f.seek(off + data_start + start)
    return f.read(length)


def read_starters(rom, game):
    """[(art, form, level) ×3] in der Reihenfolge Bauz, Flamiau, Robball – oder RomError."""
    if game not in GIFT_PATH:
        raise RomError("nur für Ultra Sonne/Ultra Mond")
    st = os.stat(rom)
    key = (rom, st.st_size, st.st_mtime)
    if key in _CACHE:
        return _CACHE[key]
    with open(rom, "rb") as f:
        ncch = _ncch_offset(f)
        l3 = _romfs_level3(f, ncch)
        off, size = _find_file(f, l3, GIFT_PATH[game])
        gifts = _garc_file0(f, off, size)
    out = []
    for i in range(3):
        sp, form, lv = struct.unpack_from("<HBB", gifts, i * 0x14)
        if not 1 <= sp <= 807 or not 1 <= lv <= 100:
            raise RomError("Geschenk-Daten unplausibel")
        out.append((sp, form, lv))
    _CACHE[key] = out
    return out
