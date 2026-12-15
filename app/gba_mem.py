"""Speicher-Auswertung für Pokémon Smaragd (GBA, über mGBA) – gleiche Schnittstelle wie XYReader/PlatinReader.

Adressen aus pokeemerald (pret) für Smaragd. Für die deutsche Version noch per Diagnose zu bestätigen; das Team
wird notfalls im Arbeitsspeicher (EWRAM) gesucht, der Gegner hängt relativ daran.
  gPlayerPartyCount 020244E9, gPlayerParty 020244EC (6 × 100 Bytes), gEnemyParty 02024744
  gBattleTypeFlags 02022FEC, gBattleOutcome 0202433A, gMain.inBattle = Bit 1 von 030026F9
  gSaveBlock1Ptr 03005D8C (Flags +0x1270, Orden = Flags 0x867–0x86E, Ball-Tasche +0x650),
  gPokemonStoragePtr 03005D94 (Boxen ab +4: 14 × 30 × 80 Bytes), gMapHeader 02037318 (+0x14 Gebiet = MAPSEC)
"""
import struct
import time

import pkm3

PARTY_COUNT, PARTY_ADDR, ENEMY_ADDR = 0x020244E9, 0x020244EC, 0x02024744
BATTLE_TYPE, BATTLE_OUTCOME, IN_BATTLE = 0x02022FEC, 0x0202433A, 0x030026F9
SAVE1_PTR, STORAGE_PTR, MAP_HEADER = 0x03005D8C, 0x03005D94, 0x02037318
EWRAM = (0x02000000, 0x02040000)

BATTLE_TYPE_DOUBLE = 1 << 0
BATTLE_TYPE_TRAINER = 1 << 3
BATTLE_TYPE_INGAME_PARTNER = 1 << 22
BATTLE_TYPE_SAFARI = 1 << 7
BATTLE_TYPE_WALLY_TUTORIAL = 1 << 9
BATTLE_TYPE_ROAMER = 1 << 10
BATTLE_TYPE_LEGENDARY = (1 << 12) | (1 << 13) | (1 << 14) | (1 << 28) | (1 << 29)
# gBattleOutcome -> Ergebnis-Nummern des Trackers (1 besiegt, 2 verloren, 3 unentschieden, 4 gefangen,
# 5 geflohen, 6 Gegner geflohen)
OUTCOME = {1: 1, 2: 2, 3: 3, 4: 5, 5: 5, 6: 6, 7: 4, 9: 2, 10: 6}
BADGE_FLAG0 = 0x867
NUM_BOXES, BOX_SLOTS = 14, 30
# Feste Begegnungen ohne Legendären-Kennzeichen (Gebiet = Kartenabschnitt, Level):
# Kecleon auf Route 119 und 120 (Lv. 30), Lektrobal im Versteck von Team Aqua (Lv. 30)
STATICS_E = {(34, 30), (35, 30), (197, 30)}


class EmeraldReader:
    game = "e"
    PARTY_COUNT, PARTY_ADDR, ENEMY_ADDR = PARTY_COUNT, PARTY_ADDR, ENEMY_ADDR
    BATTLE_TYPE, BATTLE_OUTCOME, IN_BATTLE = BATTLE_TYPE, BATTLE_OUTCOME, IN_BATTLE
    SAVE1_PTR, STORAGE_PTR, MAP_HEADER = SAVE1_PTR, STORAGE_PTR, MAP_HEADER
    BALLS_OFF, FLAGS_OFF, BADGE_FLAG0 = 0x650, 0x1270, BADGE_FLAG0
    SAVE2_PTR, KEY_OFF = 0x03005D90, 0xAC            # SaveBlock2: Schlüssel für die Mengen im Beutel
    ITEMS_OFF, ITEMS_N = 0x560, 30                   # Item-Tasche (Sonderbonbon liegt in Gen 3 hier)
    BALLS_N = 16
    ZONE_MAX = 0xD5
    RESULT_INFERRED = False
    FIELD_DELAY = 0.5
    NEW_BATTLE_ON_ENEMY_CHANGE = True   # Gegner-Daten wechseln nur bei einem neuen Kampf
    PARTY_SLOT = pkm3.PARTY

    def __init__(self, read, game="e", map_label=None):
        self.read = read
        self.game = game
        self.map_label = map_label or []
        self._party_addr = self.PARTY_ADDR
        self._enemy_off = self.ENEMY_ADDR - self.PARTY_ADDR
        self._battle = None
        self._battle_gone = float("-inf")
        self._otid = None
        self._party_scan = float("-inf")
        self._last_zone = None
        self.STATICS = STATICS_E

    # ---------- Grunddaten ----------
    def _u32(self, addr):
        return struct.unpack("<I", self.read(addr, 4))[0]

    def valid(self):
        return bool(self.party())

    def save_base(self):
        return self._party_addr if self.party() is not None else None

    def _read_party_at(self, addr, n=6):
        raw = self.read(addr, n * self.PARTY_SLOT)
        mons = []
        for i in range(n):
            m = pkm3.decode(raw[i * self.PARTY_SLOT:(i + 1) * self.PARTY_SLOT], party=True)
            if not m or not (1 <= m.get("level", 0) <= 100 and 0 < m.get("maxhp", 0) < 1000):
                break
            m["_addr"] = addr + i * self.PARTY_SLOT
            mons.append(m)
        return mons or None

    def party(self):
        # Die feste Adresse der deutschen/US-Version hat immer Vorrang – sonst könnte ein früher gefundener
        # Treffer (z. B. das Gegner-Team) hängen bleiben
        if self._party_addr != self.PARTY_ADDR:
            mons = self._read_party_at(self.PARTY_ADDR)
            if mons:
                self._party_addr = self.PARTY_ADDR
                self._otid = mons[0]["otid"]
                return mons
        mons = self._read_party_at(self._party_addr)
        if mons:
            self._otid = mons[0]["otid"]
            return mons
        if self._read_party_at(self.PARTY_ADDR) is None and self._otid is not None:
            return None                     # Team war schon mal an der festen Adresse da: nicht woanders suchen
        if getattr(self, "region", "") in ("D", "E"):
            return None                     # deutsche/US-Version: feste Adresse stimmt, nicht im Speicher raten
        now = time.time()
        if now - self._party_scan < 10.0:
            return None
        self._party_scan = now
        found = self._find_party()
        if found:
            self._party_addr = found
            mons = self._read_party_at(found)
            if mons:
                self._otid = mons[0]["otid"]
            return mons
        return None

    def _find_party(self):
        """Notfall (andere Sprachversion): Team im EWRAM suchen – Anzahl-Byte 3 Bytes vor dem ersten Pokémon."""
        lo, hi = EWRAM
        mem = self.read(lo, hi - lo)
        for k in range(4, len(mem) - 6 * self.PARTY_SLOT, 4):
            if mem[k:k + 8] == b"\0" * 8:
                continue
            cnt = mem[k - 3] if self.PARTY_COUNT == self.PARTY_ADDR - 3 else 1
            if not 1 <= cnt <= 6:
                continue
            ok = True
            for i in range(cnt):
                m = pkm3.decode(mem[k + i * self.PARTY_SLOT:k + (i + 1) * self.PARTY_SLOT], party=True)
                if not m or not 1 <= m.get("level", 0) <= 100:
                    ok = False
                    break
            if ok:
                addr = lo + k
                # Das Gegner-Team hat denselben Aufbau. Liegt im passenden Abstand dahinter/davor ein Team,
                # ist das hier das Gegner-Team -> das andere nehmen; die feste Gegner-Adresse nie nehmen.
                other = addr - (self.ENEMY_ADDR - self.PARTY_ADDR)
                if addr == self.ENEMY_ADDR:
                    continue
                if EWRAM[0] <= other < EWRAM[1] and self._read_party_at(other):
                    return other
                return addr
        return None

    def boxes(self):
        out = []
        try:
            base = self._u32(self.STORAGE_PTR)
        except OSError:
            return out
        if not EWRAM[0] <= base < EWRAM[1]:
            return out
        size = BOX_SLOTS * pkm3.STORED
        raw = self.read(base + 4, NUM_BOXES * size)
        for bx in range(NUM_BOXES):
            for s in range(BOX_SLOTS):
                o = bx * size + s * pkm3.STORED
                chunk = raw[o:o + pkm3.STORED]
                if chunk[:8] == b"\0" * 8:
                    continue
                m = pkm3.decode(chunk, party=False)
                if m:
                    m["box"], m["slot"] = bx, s
                    out.append(m)
        return out

    def _save1(self):
        try:
            p = self._u32(self.SAVE1_PTR)
        except OSError:
            return None
        return p if EWRAM[0] <= p < EWRAM[1] else None

    def bag_key(self):
        """16-Bit-Schlüssel, mit dem die Mengen im Beutel verschlüsselt sind (None = nicht lesbar)."""
        try:
            p = self._u32(self.SAVE2_PTR)
        except OSError:
            return None
        if not EWRAM[0] <= p < EWRAM[1]:
            return None
        return self._u32(p + self.KEY_OFF) & 0xFFFF

    def zone(self):
        try:
            z = self.read(self.MAP_HEADER + 0x14, 1)[0]
        except OSError:
            return None
        return z if z < self.ZONE_MAX else None

    def location(self):
        if self._battle is None:
            z = self.zone()
            if z is not None:
                self._last_zone = z
        return {"map": self._last_zone} if self._last_zone is not None else None

    def label_for_zone(self, zone):
        return zone                       # Gebiet = Kartenabschnitt (MAPSEC) = späterer Fangort

    def trainer_id(self):
        if self._otid is None:
            self.party()
        return self._otid or None

    def battle_location(self):
        return None

    def has_balls(self):
        s1 = self._save1()
        if s1 is None:
            return None
        try:
            raw = self.read(s1 + self.BALLS_OFF, self.BALLS_N * 4)
        except OSError:
            return None
        return any(struct.unpack_from("<H", raw, i * 4)[0] for i in range(self.BALLS_N))

    def tutorial_done(self):
        """Smaragd: Die Challenge beginnt mit den ersten Pokébällen."""
        return self.has_balls()

    def badges(self):
        s1 = self._save1()
        if s1 is None:
            return None
        try:
            raw = self.read(s1 + self.FLAGS_OFF + self.BADGE_FLAG0 // 8, 3)
        except OSError:
            return None
        bits = int.from_bytes(raw, "little") >> (self.BADGE_FLAG0 % 8)
        return bin(bits & 0xFF).count("1")

    # ---------- Kampf ----------
    def in_battle(self):
        try:
            flag = self.read(self.IN_BATTLE, 1)[0] & 2
        except OSError:
            flag = 0
        if flag:
            self._battle = self._party_addr + self._enemy_off
            return True
        if self._battle is not None or self._battle_gone == float("-inf"):
            self._battle_gone = time.time()
        self._battle = None
        return False

    def in_field(self):
        return self._battle is None and time.time() - self._battle_gone >= self.FIELD_DELAY

    def find_dto(self, exclude_pids=()):
        return self._battle if self.in_battle() else None

    def read_dto(self, addr):
        player = self._read_party_at(self._party_addr) or []
        enemy = self._read_party_at(addr) or []
        try:
            typ_raw = self._u32(self.BATTLE_TYPE)
            outcome = self.read(self.BATTLE_OUTCOME, 1)[0]
        except OSError:
            typ_raw, outcome = 0, 0
        typ, status = self._map_type(typ_raw)
        z = self.zone()
        return {"type": typ, "map": z, "label": self.label_for_zone(z), "player": player or None,
                "enemy": enemy or None, "enemy2": None, "result": OUTCOME.get(outcome, 0), "status": status,
                "horde": False}

    def _map_type(self, typ_raw):
        """Kampf-Kennzeichen des Spiels -> Kennzeichen des Trackers (Aufbau wie Platin)."""
        typ = 0
        if typ_raw & BATTLE_TYPE_TRAINER:
            typ |= 1 << 0
        if typ_raw & BATTLE_TYPE_SAFARI:
            typ |= 1 << 5
        if typ_raw & BATTLE_TYPE_ROAMER:
            typ |= 1 << 8
        if typ_raw & BATTLE_TYPE_WALLY_TUTORIAL:
            typ |= 1 << 10                # Fang-Vorführung (Heiko / alter Mann): zählt nicht
        status = (1 << 3) if typ_raw & BATTLE_TYPE_LEGENDARY else 0
        return typ, status

    def find_battle_mons(self, mons):
        return {}

    def read_battle_mon(self, addr, pid):
        return None

    def caught_now(self, enemies):
        return False

    def find_roamer_slot(self, pid, species, level):
        return None


# ---------------- Feuerrot / Blattgrün ----------------
# Adressen aus pokefirered (pret, US 1.0); deutsche Version per Diagnose zu bestätigen.
FRLG_GHOST = 1 << 15
FRLG_POKEDUDE = 1 << 16
FRLG_WILD_SCRIPTED = 1 << 17          # feste Begegnung (Relaxo, Lektrobal im Kraftwerk …)
FRLG_LEGENDARY = (1 << 13) | (1 << 18)


class FRLGReader(EmeraldReader):
    game = "fr"
    PARTY_COUNT, PARTY_ADDR, ENEMY_ADDR = 0x02024029, 0x02024284, 0x0202402C
    BATTLE_TYPE, BATTLE_OUTCOME, IN_BATTLE = 0x02022B4C, 0x02023E8A, 0x03003529
    SAVE1_PTR, STORAGE_PTR, MAP_HEADER = 0x03005008, 0x03005010, 0x02036DFC
    BALLS_OFF, FLAGS_OFF, BADGE_FLAG0 = 0x430, 0xEE0, 0x820
    SAVE2_PTR, KEY_OFF = 0x0300500C, 0xF20
    ITEMS_OFF, ITEMS_N = 0x310, 42
    BALLS_N = 13
    ZONE_MAX = 0xC5

    # Die deutsche Version hat im IWRAM alles um 0xB0 Bytes verschoben (per Diagnose bestätigt);
    # beim ersten Zugriff wird die passende Variante gewählt.
    IWRAM_SHIFTS = (-0xB0, 0)

    def __init__(self, read, game="fr", map_label=None):
        super().__init__(read, game, map_label)
        self.STATICS = set()
        self._iwram_ok = False

    def _detect_iwram(self):
        if self._iwram_ok:
            return
        base_s1, base_st, base_ib = FRLGReader.SAVE1_PTR, FRLGReader.STORAGE_PTR, FRLGReader.IN_BATTLE
        for sh in self.IWRAM_SHIFTS:
            try:
                a, b, c = struct.unpack("<III", self.read(base_s1 + sh, 12))
            except OSError:
                return
            if all(EWRAM[0] <= x < EWRAM[1] for x in (a, b, c)):
                self.SAVE1_PTR, self.STORAGE_PTR, self.IN_BATTLE = base_s1 + sh, base_st + sh, base_ib + sh
                self.SAVE2_PTR = FRLGReader.SAVE2_PTR + sh
                self._iwram_ok = True
                return

    def party(self):
        self._detect_iwram()
        return super().party()

    def tutorial_done(self):
        return None                       # Start nach dem ersten Rivalenkampf (wie Platin)

    def _map_type(self, typ_raw):
        typ = 0
        if typ_raw & BATTLE_TYPE_TRAINER:
            typ |= 1 << 0
        if typ_raw & BATTLE_TYPE_SAFARI:
            typ |= 1 << 5
        if typ_raw & BATTLE_TYPE_ROAMER:
            typ |= 1 << 8
        if typ_raw & (BATTLE_TYPE_WALLY_TUTORIAL | FRLG_POKEDUDE | FRLG_GHOST):
            typ |= 1 << 10                # Fang-Vorführung des alten Mannes, Pokémon-Fan, Geist im Turm: zählt nicht
        status = 0
        if typ_raw & (FRLG_WILD_SCRIPTED | FRLG_LEGENDARY) and not typ_raw & FRLG_GHOST:
            status = 1 << 3               # feste Begegnung -> Static
        return typ, status
