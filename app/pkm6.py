"""Gen-6/7-PKM-Decoder (X/Y, Omega Rubin/Alpha Saphir, Sonne/Mond, Ultra Sonne/Ultra Mond – gleiches Format).

Aufbau (232 Bytes gespeichert, 260 im Team):
  0x00 Verschlüsselungskonstante (EC), 0x06 Prüfsumme, ab 0x08 vier Blöcke à 56 Bytes,
  verschlüsselt mit LCRNG(EC) und gemischt nach ((EC >> 13) & 31) % 24.
  Team-Teil 0xE8..0x104 mit neu gestartetem LCRNG(EC).
"""
import struct

ORDERS = ["ABCD", "ABDC", "ACBD", "ACDB", "ADBC", "ADCB", "BACD", "BADC", "BCAD", "BCDA", "BDAC", "BDCA",
          "CABD", "CADB", "CBAD", "CBDA", "CDAB", "CDBA", "DABC", "DACB", "DBAC", "DBCA", "DCAB", "DCBA"]
STORED, PARTY, BLOCK = 0xE8, 0x104, 56
MAX_SPECIES = 807


def _crypt(data, seed):
    out = bytearray(len(data)); x = seed
    for i in range(0, len(data) - 1, 2):
        x = (x * 0x41C64E6D + 0x6073) & 0xFFFFFFFF
        struct.pack_into("<H", out, i, struct.unpack_from("<H", data, i)[0] ^ (x >> 16))
    return bytes(out)


def nick_text(b):
    out = []
    for i in range(0, len(b) - 1, 2):
        c = struct.unpack_from("<H", b, i)[0]
        if c in (0xFFFF, 0):
            break
        out.append(chr(c) if c < 0xD800 else "?")
    return "".join(out)


def decode(raw, party=True):
    """Verschlüsselte PKM-Daten -> dict, oder None wenn ungültig (Prüfsumme/Art)."""
    if len(raw) < STORED:
        return None
    ec, _, chk = struct.unpack_from("<IHH", raw, 0)
    if ec == 0 and chk == 0:
        return None
    dec = _crypt(raw[8:STORED], ec)
    if sum(struct.unpack(f"<{len(dec) // 2}H", dec)) & 0xFFFF != chk:
        return None
    order = ORDERS[((ec >> 13) & 31) % 24]
    bl = {c: dec[i * BLOCK:(i + 1) * BLOCK] for i, c in enumerate(order)}
    a, b, c, d = bl["A"], bl["B"], bl["C"], bl["D"]       # Offsets unten relativ zum Blockanfang
    species = struct.unpack_from("<H", a, 0)[0]
    if not 1 <= species <= MAX_SPECIES:
        return None
    ivw = struct.unpack_from("<I", b, 0x74 - 0x40)[0]
    m = {
        "ec": ec, "pid": struct.unpack_from("<I", a, 0x18 - 0x08)[0], "species": species,
        "item": struct.unpack_from("<H", a, 0x02)[0],
        "otid": struct.unpack_from("<I", a, 0x04)[0], "exp": struct.unpack_from("<I", a, 0x08)[0],
        "ability": a[0x0C], "nature": a[0x1C - 0x08], "form": a[0x1D - 0x08] >> 3,
        "evs": list(a[0x1E - 0x08:0x24 - 0x08]),
        "nick": nick_text(b[0:24]), "nick_raw": b[0:24],
        "moves": list(struct.unpack_from("<4H", b, 0x5A - 0x40)), "pp": list(b[0x62 - 0x40:0x66 - 0x40]),
        "ivs": [(ivw >> (5 * i)) & 31 for i in range(6)], "is_egg": bool((ivw >> 30) & 1),
        "nicknamed": bool((ivw >> 31) & 1),
        "friendship": d[0xCA - 0xB0],
        "egg_loc": struct.unpack_from("<H", d, 0xD8 - 0xB0)[0], "met": struct.unpack_from("<H", d, 0xDA - 0xB0)[0],
        "ball": d[0xDC - 0xB0], "met_level": d[0xDD - 0xB0] & 0x7F, "enc_type": d[0xDE - 0xB0],
        "version": d[0xDF - 0xB0],
        "ot": nick_text(d[0:24]),
    }
    # Pokémon-Kennung: wie in Gen 4/5 nehmen wir die PID; die EC ist ebenfalls eindeutig
    if party and len(raw) >= PARTY:
        st = _crypt(raw[STORED:PARTY], ec)
        m["status"] = struct.unpack_from("<I", st, 0)[0]
        m["level"] = st[4]
        m["hp"], m["maxhp"] = struct.unpack_from("<HH", st, 8)
        m["stats"] = [m["maxhp"]] + list(struct.unpack_from("<5H", st, 12))
    return m


def encode(fields, party=True):
    """Nur für Tests: aus wenigen Feldern ein gültiges, verschlüsseltes PKM bauen."""
    ec = fields.get("ec", 0x12345678)
    plain = bytearray(PARTY if party else STORED)
    struct.pack_into("<I", plain, 0, ec)
    struct.pack_into("<H", plain, 0x08, fields["species"])
    struct.pack_into("<I", plain, 0x0C, fields.get("otid", 0x11112222))
    struct.pack_into("<I", plain, 0x10, fields.get("exp", 1000))
    struct.pack_into("<I", plain, 0x18, fields.get("pid", 0xCAFEBABE))
    plain[0x1C] = fields.get("nature", 3)
    nick = fields.get("nick", "TEST")
    for i, ch in enumerate(nick[:12]):
        struct.pack_into("<H", plain, 0x40 + 2 * i, ord(ch))
    ivs = fields.get("ivs", [31, 30, 29, 28, 27, 26])
    struct.pack_into("<I", plain, 0x74, sum(v << (5 * i) for i, v in enumerate(ivs)) | (fields.get("egg", 0) << 30))
    struct.pack_into("<H", plain, 0xDA, fields.get("met", 8))
    plain[0xDC] = fields.get("ball", 4)
    plain[0xDD] = fields.get("met_level", 5)
    body = bytes(plain[8:STORED])
    struct.pack_into("<H", plain, 6, sum(struct.unpack(f"<{len(body) // 2}H", body)) & 0xFFFF)
    # mischen: Block an Position i ist ORDER[i]
    order = ORDERS[((ec >> 13) & 31) % 24]
    blocks = {c: body[j * BLOCK:(j + 1) * BLOCK] for j, c in enumerate("ABCD")}
    shuffled = b"".join(blocks[c] for c in order)
    out = bytearray(plain[:8]) + _crypt(shuffled, ec)
    if party:
        st = bytearray(PARTY - STORED)
        st[4] = fields.get("level", 10)
        struct.pack_into("<HH", st, 8, fields.get("hp", 30), fields.get("maxhp", 35))
        out += _crypt(bytes(st), ec)
    return bytes(out)


if __name__ == "__main__":
    for ec in (0x12345678, 0x00002000, 0xFFFFFFFF, 0x0003E000):
        raw = encode({"species": 658, "ec": ec, "nick": "Quajutsu", "level": 36, "hp": 99, "maxhp": 120})
        m = decode(raw)
        assert m and m["species"] == 658 and m["nick"] == "Quajutsu" and m["level"] == 36 and m["hp"] == 99, (ec, m)
        assert m["ivs"] == [31, 30, 29, 28, 27, 26]
    print("pkm6 ok")
