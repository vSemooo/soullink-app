"""Gen-5-PKM-Decoder (Schwarz/Weiß, Schwarz 2/Weiß 2)."""
import struct
ORDERS = ["ABCD", "ABDC", "ACBD", "ACDB", "ADBC", "ADCB", "BACD", "BADC", "BCAD", "BCDA", "BDAC", "BDCA",
          "CABD", "CADB", "CBAD", "CBDA", "CDAB", "CDBA", "DABC", "DACB", "DBAC", "DBCA", "DCAB", "DCBA"]


def _crypt(data, seed):
    out = bytearray(len(data)); x = seed
    for i in range(0, len(data), 2):
        x = (x * 0x41C64E6D + 0x6073) & 0xFFFFFFFF
        struct.pack_into("<H", out, i, struct.unpack_from("<H", data, i)[0] ^ (x >> 16))
    return bytes(out)


def nick_text(b):
    out = []
    for i in range(0, len(b), 2):
        c = struct.unpack_from("<H", b, i)[0]
        if c in (0xFFFF, 0):
            break
        out.append(chr(c) if c < 0xD800 else "?")
    return "".join(out)


def decode(raw, party=True):
    if len(raw) < 136:
        return None
    pid, _, chk = struct.unpack_from("<IHH", raw, 0)
    if pid == 0 and chk == 0:
        return None
    dec = _crypt(raw[8:136], chk)
    if sum(struct.unpack("<64H", dec)) & 0xFFFF != chk:
        return None
    order = ORDERS[((pid & 0x3E000) >> 13) % 24]
    bl = {c: dec[i * 32:(i + 1) * 32] for i, c in enumerate(order)}
    a, b, c, d = bl["A"], bl["B"], bl["C"], bl["D"]
    species = struct.unpack_from("<H", a, 0)[0]
    if not 1 <= species <= 649:
        return None
    ivw = struct.unpack_from("<I", b, 0x10)[0]
    m = {
        "pid": pid, "species": species, "item": struct.unpack_from("<H", a, 2)[0],
        "otid": struct.unpack_from("<I", a, 4)[0], "exp": struct.unpack_from("<I", a, 8)[0],
        "friendship": a[0x0C], "ability": a[0x0D], "evs": list(a[0x10:0x16]),
        "moves": list(struct.unpack_from("<4H", b, 0)), "pp": list(b[8:12]),
        "ivs": [(ivw >> (5 * i)) & 31 for i in range(6)], "is_egg": bool((ivw >> 30) & 1), "nicknamed": bool((ivw >> 31) & 1),
        "form": b[0x18] >> 3, "nature": b[0x19], "hidden_ability": bool(b[0x1A] & 1),
        "nick": nick_text(c[0:22]), "nick_raw": c[0:22],
        "egg_loc": struct.unpack_from("<H", d, 0x16)[0], "met": struct.unpack_from("<H", d, 0x18)[0],
        "ball": d[0x1B], "met_level": d[0x1C] & 0x7F, "enc_type": d[0x1D],
    }
    if party and len(raw) >= 220:
        st = _crypt(raw[136:220], pid)
        m["status"] = struct.unpack_from("<I", st, 0)[0]
        m["level"] = st[4]
        m["hp"], m["maxhp"] = struct.unpack_from("<HH", st, 6)
        m["stats"] = [m["maxhp"]] + list(struct.unpack_from("<5H", st, 10))
    return m
