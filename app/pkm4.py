"""Gen-4-PKM-Decoder (Diamant/Perl/Platin)."""
import struct

ORDERS = ["ABCD", "ABDC", "ACBD", "ACDB", "ADBC", "ADCB", "BACD", "BADC", "BCAD", "BCDA", "BDAC", "BDCA",
          "CABD", "CADB", "CBAD", "CBDA", "CDAB", "CDBA", "DABC", "DACB", "DBAC", "DBCA", "DCAB", "DCBA"]


def _crypt(data, seed):
    out = bytearray(len(data))
    x = seed
    for i in range(0, len(data), 2):
        x = (x * 0x41C64E6D + 0x6073) & 0xFFFFFFFF
        w = struct.unpack_from("<H", data, i)[0] ^ (x >> 16)
        struct.pack_into("<H", out, i, w)
    return bytes(out)


def decode(raw, party=True):
    """raw: 136 (Box) oder 236 (Team) Bytes. Liefert dict oder None bei ungültiger Prüfsumme."""
    if len(raw) < 136:
        return None
    pid, _, chk = struct.unpack_from("<IHH", raw, 0)
    if pid == 0 and chk == 0:
        return None
    dec = _crypt(raw[8:136], chk)
    if sum(struct.unpack("<64H", dec)) & 0xFFFF != chk:
        return None
    order = ORDERS[((pid & 0x3E000) >> 13) % 24]
    blocks = {}
    for i, b in enumerate(order):
        blocks[b] = dec[i * 32:(i + 1) * 32]
    a, b_, c, d = blocks["A"], blocks["B"], blocks["C"], blocks["D"]
    species = struct.unpack_from("<H", a, 0)[0]
    if not 1 <= species <= 493:
        return None
    mon = {
        "pid": pid,
        "species": species,
        "item": struct.unpack_from("<H", a, 2)[0],
        "otid": struct.unpack_from("<I", a, 4)[0],
        "exp": struct.unpack_from("<I", a, 8)[0],
        "nick_raw": c[0:22],
        "egg_plat": struct.unpack_from("<H", b_, 0x44 - 0x28)[0],   # Platin: Ei-Fundort (Block B, 0x44)
        "met_plat": struct.unpack_from("<H", b_, 0x46 - 0x28)[0],   # Platin: Fangort (Block B, 0x46)
        "egg_dp": struct.unpack_from("<H", d, 0x8E - 0x78)[0],      # DP: Ei-Fundort (direkt vor dem Fangort)
        "met_dp": struct.unpack_from("<H", d, 0x90 - 0x78)[0],      # DP: Fangort (Block D, 0x90)
        "is_egg": bool((struct.unpack_from("<I", b_, 0x38 - 0x28)[0] >> 30) & 1),
        "nicknamed": bool((struct.unpack_from("<I", b_, 0x38 - 0x28)[0] >> 31) & 1),
        "ball": d[0x93 - 0x78],
        "met_level": d[0x94 - 0x78] & 0x7F,
        "enc_type": d[0x95 - 0x78],
        "friendship": a[0x0C],
        "ability": a[0x0D],
        # Reihenfolge überall: KP, Angriff, Verteidigung, Initiative, Sp.-Angriff, Sp.-Verteidigung
        "evs": list(a[0x10:0x16]),
        "ivs": [(struct.unpack_from("<I", b_, 0x10)[0] >> (5 * i)) & 31 for i in range(6)],
        "moves": list(struct.unpack_from("<4H", b_, 0)),
        "pp": list(b_[8:12]),
        "nature": pid % 25,
    }
    if party and len(raw) >= 236:
        st = _crypt(raw[136:236], pid)
        mon["status"] = struct.unpack_from("<I", st, 0)[0]
        mon["level"] = st[4]
        mon["hp"], mon["maxhp"] = struct.unpack_from("<HH", st, 6)
        mon["stats"] = [mon["maxhp"]] + list(struct.unpack_from("<5H", st, 10))
    return mon


# ---------------------------------------------------------------- Level und Werte (für Box-Pokémon)
def exp_for_level(n, growth):
    if n <= 1:
        return 0
    if growth == 0:
        return n ** 3
    if growth == 1:      # unregelmäßig
        if n <= 50:
            return n ** 3 * (100 - n) // 50
        if n <= 68:
            return n ** 3 * (150 - n) // 100
        if n <= 98:
            return n ** 3 * ((1911 - 10 * n) // 3) // 500
        return n ** 3 * (160 - n) // 100
    if growth == 2:      # schwankend
        if n <= 15:
            return n ** 3 * ((n + 1) // 3 + 24) // 50
        if n <= 36:
            return n ** 3 * (n + 14) // 50
        return n ** 3 * (n // 2 + 32) // 50
    if growth == 3:
        return max(0, 6 * n ** 3 // 5 - 15 * n ** 2 + 100 * n - 140)
    if growth == 4:
        return 4 * n ** 3 // 5
    if growth == 5:
        return 5 * n ** 3 // 4
    return n ** 3


def level_from_exp(exp, growth):
    lv = 1
    while lv < 100 and exp >= exp_for_level(lv + 1, growth):
        lv += 1
    return lv


def calc_stats(species, base, ivs, evs, level, nature):
    """Statuswerte nach Gen-4-Formel. base = [KP, Ang, Vert, Init, SpA, SpV]."""
    out = []
    for i in range(6):
        core = (2 * base[i] + ivs[i] + evs[i] // 4) * level // 100
        if i == 0:
            out.append(1 if species == 292 else core + level + 10)
        else:
            v = core + 5
            up, dn = 1 + nature // 5, 1 + nature % 5
            if up != dn and i == up:
                v = v * 110 // 100
            elif up != dn and i == dn:
                v = v * 90 // 100
            out.append(v)
    return out
