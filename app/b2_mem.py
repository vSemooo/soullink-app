"""Speicher-Auswertung für Pokémon Schwarz 2 (DE, IRED) – gleiche Schnittstelle wie PlatinReader.

Adressen per Emulator-Analyse mit der deutschen ROM ermittelt (DS-Modus, 4 MB RAM).
"""
import struct
import time

from pkm5 import decode

RAM_LO, RAM_HI = 0x02000000, 0x02400000
OVERLAY_TABLE = 0x021FFA00      # geladene Code-Module: (id, aktiv)
OVERLAY_BATTLE = 167
OVERLAY_FIELD = 36
SAVE_DEFAULT = 0x02205524       # Spielstand im RAM (Abbild der Sicherungsdatei)
OFF_PARTY = 0x18E00
OFF_ZONE = 0x19504
OFF_BOXES, NUM_BOXES, BOX_STRIDE, BOX_SLOTS = 0x400, 24, 0x1000, 30
PARTY_SIZE = 220
HEAP_LO, HEAP_HI = 0x02240000, 0x022C0000
BATTLE_TYPE_TRAINER = 1 << 0


def u32(b, o=0):
    return struct.unpack_from("<I", b, o)[0]


class B2Reader:
    game = "b2"
    RESULT_INFERRED = True       # Kampfergebnis wird aus KP / neuem Pokémon abgeleitet

    def __init__(self, read, map_label=None):
        self.read = read
        self.map_label = map_label or []
        self._sb = None
        self._bm = {}
        self._bm_scan = 0.0

    # ---------- Grunddaten ----------
    def valid(self):
        return self.read(0x023FFE00, 16)[12:16] == b"IRED"

    def _sb_ok(self, sb):
        try:
            mx, cnt = struct.unpack("<II", self.read(sb + OFF_PARTY, 8))
            return mx == 6 and 0 <= cnt <= 6
        except Exception:
            return False

    def save_base(self):
        if self._sb and self._sb_ok(self._sb):
            return self._sb
        if self._sb_ok(SAVE_DEFAULT):
            self._sb = SAVE_DEFAULT
            return self._sb
        # Notfall: Team-Struktur im Speicher suchen
        ram = self.read(0x02200000, 0x40000)
        for o in range(0, len(ram) - 8 - PARTY_SIZE, 4):
            mx, cnt = struct.unpack_from("<II", ram, o)
            if mx == 6 and 1 <= cnt <= 6 and decode(ram[o + 8:o + 8 + PARTY_SIZE]):
                sb = 0x02200000 + o - OFF_PARTY
                if RAM_LO <= sb and self.read(sb + 4, 2) != b"\0\0":
                    self._sb = sb
                    return sb
        return None

    @staticmethod
    def _table_ids(t, o=0):
        ent = [struct.unpack_from("<II", t, o + i * 8) for i in range(12)]
        if not all(f in (0, 1) and i < 700 for i, f in ent):
            return None
        return {i for i, f in ent if f == 1}

    def _overlays(self):
        """Geladene Code-Module. Die Tabelle liegt je nach ROM (z. B. vom Randomizer gepatcht) etwas anders –
        deshalb wird sie gesucht, wenn an der bekannten Stelle nichts Sinnvolles steht."""
        addr = getattr(self, "_ovl", None) or OVERLAY_TABLE
        ids = self._table_ids(self.read(addr, 12 * 8))
        if ids and ids & {OVERLAY_FIELD, OVERLAY_BATTLE}:
            self._ovl = addr
            return ids
        now = time.time()
        if now - getattr(self, "_ovl_scan", 0) > 3.0:
            self._ovl_scan = now
            lo = 0x021F0000
            ram = self.read(lo, 0x02200000 - lo)
            for o in range(0, len(ram) - 96, 8):
                ids = self._table_ids(ram, o)
                if ids and ids & {OVERLAY_FIELD, OVERLAY_BATTLE}:
                    self._ovl = lo + o
                    return ids
        return ids or set()

    def in_battle(self):
        return OVERLAY_BATTLE in self._overlays()

    def in_field(self):
        return OVERLAY_FIELD in self._overlays()

    def read_party_at(self, addr):
        if not addr or not RAM_LO <= addr < RAM_HI - 8 - 6 * PARTY_SIZE:
            return None
        raw = self.read(addr, 8 + 6 * PARTY_SIZE)
        mx, cnt = struct.unpack_from("<II", raw, 0)
        if mx != 6 or not 0 <= cnt <= 6:
            return None
        mons = []
        for i in range(cnt):
            m = decode(raw[8 + i * PARTY_SIZE: 8 + (i + 1) * PARTY_SIZE])
            if m is None:
                return None
            mons.append(m)
        return mons

    def party(self):
        b = self.save_base()
        return self.read_party_at(b + OFF_PARTY) if b else None

    def boxes(self):
        b = self.save_base()
        if not b:
            return None
        out = []
        for bx in range(NUM_BOXES):
            raw = self.read(b + OFF_BOXES + bx * BOX_STRIDE, BOX_SLOTS * 136)
            for s in range(BOX_SLOTS):
                chunk = raw[s * 136:(s + 1) * 136]
                if chunk[:4] == b"\0\0\0\0" and chunk[6:8] == b"\0\0":
                    continue
                m = decode(chunk, party=False)
                if m:
                    m["box"], m["slot"] = bx, s
                    out.append(m)
        return out

    def location(self):
        b = self.save_base()
        if not b:
            return None
        return {"map": struct.unpack("<H", self.read(b + OFF_ZONE, 2))[0]}

    def trainer_id(self):
        """Trainer-ID + geheime ID des Spielstands (ändert sich bei jedem neuen Spiel). 0 = noch keine."""
        b = self.save_base()
        if not b:
            return None
        v = struct.unpack_from("<I", self.read(b + 0x19414, 4), 0)[0]
        return v or None

    def badges(self):
        """Anzahl Orden (Spielstand + 0x21104, direkt hinter dem Geld)."""
        b = self.save_base()
        return bin(self.read(b + 0x21104, 1)[0]).count("1") if b else None

    def label_for_zone(self, zone):
        return self.map_label[zone] if zone is not None and 0 <= zone < len(self.map_label) else None

    # ---------- Kampf ----------
    def find_dto(self, exclude_pids=()):
        """Kampf-Übergabe suchen: zwei Zeiger auf Team-Strukturen (eigenes Team, Gegner)."""
        party = self.party() or []
        mine = {m["pid"] for m in party}
        loc = self.location() or {}
        ram = self.read(HEAP_LO, HEAP_HI - HEAP_LO)
        cache = {}

        def pids_at(p):
            if p not in cache:
                ms = self.read_party_at(p) if HEAP_LO <= p < HEAP_HI else None
                cache[p] = {m["pid"] for m in ms} if ms else None
            return cache[p]

        for o in range(0x24, len(ram) - 16, 4):
            p0, p1 = struct.unpack_from("<II", ram, o)
            if not (HEAP_LO <= p0 < HEAP_HI and HEAP_LO <= p1 < HEAP_HI) or p0 == p1:
                continue
            zone = struct.unpack_from("<H", ram, o - 0x12)[0]
            if zone != loc.get("map") or u32(ram, o - 0x24) > 1:
                continue
            a, b = pids_at(p0), pids_at(p1)
            if a and b and a <= mine | a and a & mine and not b <= set(exclude_pids):
                return HEAP_LO + o
        return self._find_copies(ram, mine, exclude_pids)

    def _find_copies(self, ram, mine, exclude_pids=()):
        """Ersatz, wenn die Kampf-Übergabe nicht zu finden ist (manche vom Randomizer gepatchte ROMs):
        Für den Kampf legt das Spiel eine Kopie des eigenen Teams an, direkt dahinter (+0x560) das Gegner-Team.
        Rückgabe: Adresse der Kopie + 1 (ungerade = Kennzeichen für read_dto)."""
        if not mine:
            return None
        step = 8 + 6 * PARTY_SIZE + 0x30          # 0x560
        for o in range(0, len(ram) - step - 8 - PARTY_SIZE, 4):
            mx, cnt = struct.unpack_from("<II", ram, o)
            if mx != 6 or not 1 <= cnt <= 6:
                continue
            m = decode(ram[o + 8:o + 8 + PARTY_SIZE])
            if not m or m["pid"] not in mine:
                continue
            mx2, cnt2 = struct.unpack_from("<II", ram, o + step)
            if mx2 != 6 or not 1 <= cnt2 <= 6:
                continue
            e = decode(ram[o + step + 8:o + step + 8 + PARTY_SIZE])
            if not e or e["pid"] in mine or e["pid"] in set(exclude_pids):
                continue
            return HEAP_LO + o + 1
        return None

    def find_battle_mons(self, mons):
        """Kampf-Strukturen (live KP) suchen: Art + max. KP, davor Zeiger auf die Pokémon-Daten."""
        ram = self.read(HEAP_LO, HEAP_HI - HEAP_LO)
        found = {}
        for m in mons:
            key = struct.pack("<HH", m["species"], m.get("maxhp") or 0)
            i = ram.find(key)
            while i >= 0:
                if i >= 0xC:
                    ptr = u32(ram, i - 0xC)
                    if RAM_LO <= ptr < RAM_HI and u32(self.read(ptr, 4)) == m["pid"]:
                        found[m["pid"]] = HEAP_LO + i - 0xC
                        break
                i = ram.find(key, i + 1)
        return found

    def read_battle_mon(self, addr, pid):
        b = self.read(addr, 0x20)
        ptr = u32(b, 0)
        if not RAM_LO <= ptr < RAM_HI or u32(self.read(ptr, 4)) != pid:
            return None
        mx, hp = struct.unpack_from("<HH", b, 0xE)
        return {"hp": hp, "maxhp": mx}

    def read_dto(self, addr):
        if addr & 1:                              # Ersatzweg über die Team-Kopien (siehe _find_copies)
            p0 = addr - 1
            p1 = p0 + 8 + 6 * PARTY_SIZE + 0x30
            player, enemy = self.read_party_at(p0), self.read_party_at(p1)
            tid = self.trainer_id()
            # wilde Pokémon tragen in Gen 5 schon die Trainer-ID des Spielers, Trainer-Pokémon eine fremde
            trainer = bool(enemy and tid and any(m.get("otid") != tid for m in enemy))
            z = (self.location() or {}).get("map")
            return {"type": BATTLE_TYPE_TRAINER if trainer else 0, "map": z, "label": self.label_for_zone(z),
                    "player": player, "enemy": enemy, "enemy2": None, "result": 0, "status": 0}
        b = self.read(addr - 0x24, 0x34)
        t = u32(b, 0)
        zone = struct.unpack_from("<H", b, 0x12)[0]
        p0, p1, p2, p3 = struct.unpack_from("<IIII", b, 0x24)
        player, enemy = self.read_party_at(p0), self.read_party_at(p1)
        enemy2 = self.read_party_at(p3) if p3 and p3 not in (p0, p1) else None
        # Gegner-KP live (für „besiegt“)
        now = time.time()
        if enemy and (now - self._bm_scan > 2.0 or any(m["pid"] not in self._bm for m in enemy)):
            self._bm_scan = now
            try:
                self._bm.update(self.find_battle_mons(enemy + (enemy2 or [])))
            except Exception:
                pass
        for m in (enemy or []) + (enemy2 or []):
            a = self._bm.get(m["pid"])
            live = self.read_battle_mon(a, m["pid"]) if a else None
            if live and 0 <= live["hp"] <= live["maxhp"]:
                m["hp"] = live["hp"]
        return {"type": BATTLE_TYPE_TRAINER if t == 1 else 0, "map": zone, "label": self.label_for_zone(zone),
                "player": player, "enemy": enemy, "enemy2": enemy2, "result": 0, "status": 0}

    def find_roamer_slot(self, pid, species, level):
        return None
