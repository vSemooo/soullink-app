"""Gen-3-PKM-Decoder (Rubin/Saphir/Smaragd/Feuerrot/Blattgrün – gleiches Format).

Aufbau (80 Bytes gespeichert, 100 im Team):
  0x00 PID, 0x04 OT-ID, 0x08 Name (10 Zeichen), 0x14 Sprache, 0x1C Prüfsumme,
  ab 0x20 vier Unterblöcke à 12 Bytes, XOR-verschlüsselt mit PID ^ OT-ID, Reihenfolge PID % 24.
  Team-Teil 0x50..0x64: Status, Level, KP, Werte (unverschlüsselt).
Die Art ist intern anders nummeriert als im Nationaldex (ab Nr. 252) – Umrechnung wie in PKHeX.
"""
import struct

ORDERS = ["GAEM", "GAME", "GEAM", "GEMA", "GMAE", "GMEA", "AGEM", "AGME", "AEGM", "AEMG", "AMGE", "AMEG",
          "EGAM", "EGMA", "EAGM", "EAMG", "EMGA", "EMAG", "MGAE", "MGEA", "MAGE", "MAEG", "MEGA", "MEAG"]
STORED, PARTY, BLOCK = 80, 100, 12
MAX_SPECIES = 386

# Unterschied interne Nummer -> Nationaldex, für interne Nummern ab 277 (wie PKHeX SpeciesConverter)
_DELTA = [
    -25, -25, -25,
    -25, -25, -25, -25, -25, -25, -25, -25, -25, -25,
    -25, -25, -25, -25, -25, -25, -25, -25, -25, -25,
    -25, -11, -11, -11, -28, -28, -21, -21, 19, -31,
    -31, -28, -28, 7, 7, -15, -15, 35, 25, 25,
    -21, 3, -20, 16, 16, 45, 15, 15, 21, 21,
    -12, -12, -4, -4, -4, -39, -39, -28, -28, -17,
    -17, 22, 22, 22, -13, -13, 15, 15, -11, -11,
    -52, -26, -26, -42, -42, -52, -49, -49, -25, -25,
    0, -6, -6, -48, -77, -77, -77, -51, -51, -12,
    -77, -77, -77, -7, -7, -7, -17, -24, -24, -43,
    -45, -12, -78, -78, -78, -34, -73, -73, -43, -43,
    -43, -43, -112, -112, -112, -24, -24, -24, -24, -24,
    -24, -24, -24, -24, -22, -22, -22, -27, -27, -24,
    -24, -53,
]
_TO_NAT = {277 + i: 277 + i + d for i, d in enumerate(_DELTA)}
_TO_INT = {n: i for i, n in _TO_NAT.items()}


def to_national(internal):
    if internal < 252:
        return internal
    if internal < 277:
        return 0                       # Platzhalter („?“) zwischen Celebi und Geckarbor
    return _TO_NAT.get(internal, 0)


def to_internal(national):
    if national < 252:
        return national
    return _TO_INT.get(national, 0)


# Zeichensatz der deutschen/europäischen GBA-Spiele (0xFF = Ende)
CHARS = [""] * 256
_ranges = {0x00: " ÀÁÂÇÈÉÊËÌ", 0x0B: "ÎÏÒÓÔŒÙÚÛÑßàá", 0x19: "çèéêëì", 0x20: "îïòóôœùúûñºª", 0x2D: "&+",
           0x35: "=;", 0x51: "¿¡", 0x5A: "Í%()", 0x68: "â", 0x6F: "í", 0xA1: "0123456789!?.-·…„“‘’♂♀$,×/",
           0xBB: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz", 0xEF: "▶:ÄÖÜäöü"}
for _start, _s in _ranges.items():
    for _i, _c in enumerate(_s):
        CHARS[_start + _i] = _c
CHARS[0x34] = "Lv"
_FROM_CHAR = {c: i for i, c in enumerate(CHARS) if c and len(c) == 1}


def text(b):
    out = []
    for x in b:
        if x == 0xFF:
            break
        out.append(CHARS[x])
    return "".join(out)


def text_bytes(s, n=10):
    out = bytes(_FROM_CHAR.get(c, 0xAC) for c in s[:n])
    return (out + b"\xFF" * n)[:n]


def _xor(data, key):
    return b"".join(struct.pack("<I", struct.unpack_from("<I", data, i)[0] ^ key) for i in range(0, len(data), 4))


def decode(raw, party=True):
    """Verschlüsselte PK3-Daten -> dict, oder None wenn ungültig (Prüfsumme/Art)."""
    if len(raw) < STORED:
        return None
    pid, otid = struct.unpack_from("<II", raw, 0)
    flags = raw[0x13]
    chk = struct.unpack_from("<H", raw, 0x1C)[0]
    if pid == 0 and otid == 0 and chk == 0:
        return None
    dec = _xor(bytes(raw[0x20:STORED]), pid ^ otid)
    if sum(struct.unpack("<24H", dec)) & 0xFFFF != chk:
        return None
    order = ORDERS[pid % 24]
    bl = {c: dec[i * BLOCK:(i + 1) * BLOCK] for i, c in enumerate(order)}
    g, a, e, m = bl["G"], bl["A"], bl["E"], bl["M"]
    internal = struct.unpack_from("<H", g, 0)[0]
    species = to_national(internal)
    if not 1 <= species <= MAX_SPECIES:
        return None
    origins = struct.unpack_from("<H", m, 2)[0]
    ivw = struct.unpack_from("<I", m, 4)[0]
    is_egg = bool((ivw >> 30) & 1) or bool(flags & 4)
    mon = {
        "pid": pid, "otid": otid, "species": species, "internal": internal,
        "item": struct.unpack_from("<H", g, 2)[0], "exp": struct.unpack_from("<I", g, 4)[0],
        "friendship": g[9],
        "moves": list(struct.unpack_from("<4H", a, 0)), "pp": list(a[8:12]),
        "evs": list(e[0:6]),
        "nick": text(raw[0x08:0x12]), "nick_raw": bytes(raw[0x08:0x12]),
        "ot": text(raw[0x14:0x1B]),
        "nicknamed": False, "egg_loc": 0, "met": m[1],
        "met_level": origins & 0x7F, "version": (origins >> 7) & 0xF, "ball": (origins >> 11) & 0xF,
        "ivs": [(ivw >> (5 * i)) & 31 for i in range(6)], "is_egg": is_egg,
        "ability": (ivw >> 31) & 1, "nature": pid % 25, "form": 0,
    }
    if party and len(raw) >= PARTY:
        mon["status"] = struct.unpack_from("<I", raw, 0x50)[0]
        mon["level"] = raw[0x54]
        mon["hp"], mon["maxhp"] = struct.unpack_from("<HH", raw, 0x56)
        mon["stats"] = [mon["maxhp"]] + list(struct.unpack_from("<5H", raw, 0x5A))
    return mon


def encode(fields, party=True):
    """Nur für Tests: aus wenigen Feldern ein gültiges, verschlüsseltes PK3 bauen."""
    pid = fields.get("pid", 0xCAFEBABE)
    otid = fields.get("otid", 0x11112222)
    plain = {c: bytearray(BLOCK) for c in "GAEM"}
    struct.pack_into("<HHI", plain["G"], 0, to_internal(fields["species"]), fields.get("item", 0), fields.get("exp", 1000))
    plain["G"][9] = fields.get("friendship", 70)
    plain["M"][1] = fields.get("met", 16)
    origins = (fields.get("met_level", 5) & 0x7F) | (3 << 7) | ((fields.get("ball", 4) & 0xF) << 11)
    struct.pack_into("<H", plain["M"], 2, origins)
    ivs = fields.get("ivs", [31, 30, 29, 28, 27, 26])
    struct.pack_into("<I", plain["M"], 4, sum(v << (5 * i) for i, v in enumerate(ivs)) | (fields.get("egg", 0) << 30))
    body = b"".join(bytes(plain[c]) for c in ORDERS[pid % 24])
    out = bytearray(PARTY if party else STORED)
    struct.pack_into("<II", out, 0, pid, otid)
    out[0x08:0x12] = text_bytes(fields.get("nick", "TEST"))
    out[0x12] = 0x05                              # Sprache Deutsch
    out[0x13] = 0x02                              # „hat Art“
    out[0x14:0x1B] = text_bytes(fields.get("ot", "SEMO"), 7)
    struct.pack_into("<H", out, 0x1C, sum(struct.unpack("<24H", body)) & 0xFFFF)
    out[0x20:STORED] = _xor(body, pid ^ otid)
    if party:
        out[0x54] = fields.get("level", 10)
        struct.pack_into("<HH", out, 0x56, fields.get("hp", 30), fields.get("maxhp", 35))
    return bytes(out)


if __name__ == "__main__":
    assert to_national(277) == 252 and to_national(411) == 358 and to_internal(358) == 411
    assert all(to_internal(to_national(i)) == i for i in range(277, 412))
    for pid in (0x12345678, 0, 23, 0xFFFFFFFF, 0x1111):
        raw = encode({"species": 258, "pid": pid, "nick": "HÄq", "level": 5, "hp": 20, "maxhp": 21, "met": 16})
        m = decode(raw)
        assert m and m["species"] == 258 and m["internal"] == 283 and m["nick"] == "HÄq" and m["level"] == 5, (pid, m)
        assert m["met"] == 16 and m["ball"] == 4 and m["ivs"] == [31, 30, 29, 28, 27, 26]
    print("pkm3 ok")
