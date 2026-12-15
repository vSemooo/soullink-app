"""Speicher-Auswertung für Pokémon X/Y (3DS, über Azahar) – gleiche Schnittstelle wie PlatinReader/B2Reader.

Alles per Diagnose mit Pokémon Y (DE) in Azahar 2127.1 ermittelt (Dez. 2026):
  Team       08CE1CE8, 6 Plätze im Abstand 0x1E4. Jeder Platz: 232 Bytes PK6 (verschlüsselt),
             Level/KP/Werte (28 Bytes, mit der EC weiter verschlüsselt) liegen bei +0x158.
  Box        08C861B8, 31 Boxen × 30 Plätze × 232 Bytes.
  Kampf      Block mit Kopien des eigenen Teams (gleicher Aufbau, Abstand 0x1E4), Gegner ab +0x1748.
             Liegt bisher immer bei 081FD458; wird nach dem Kampf gelöscht.
  Wild/Trainer: Ein wildes Pokémon trägt im Kampf schon die Trainer-ID des Spielers,
             Trainer-Pokémon eine fremde.
"""
import struct
import time

import pkm6

PARTY_ADDR, SLOT = 0x08CE1CE8, 0x1E4
EXT_OFF, EXT_LEN = 0x158, 28
BOX_ADDR, NUM_BOXES, BOX_SLOTS = 0x08C861B8, 31, 30
BATTLE_DEFAULT = 0x081FD458
BATTLE_SCAN = (0x081E0000, 0x08220000)      # Kampfblock lag bisher immer bei 081FD458
ENEMY_OFF = 0x1748
HEAP = (0x08000000, 0x09000000)

# Aktuelle Zone: Zeiger im festen Spielspeicher -> Feld-Struktur, Zone bei +0x1C (Ort-Diagnose 04.12.2026:
# Route 4/5/6 = Zone 261/262/263, Illumina City = 64). Zone -> Gebiet steht in den Spieldaten (map_label).
ZONE_PTRS = (0x006D331C, 0x006D3A64, 0x00749900)
ZONE_OFF = 0x1C
ZONE_FALLBACK = 0x081828EC
BADGE_ADDR = 0x08C6A6A0      # Orden-Bits (Geld steht 4 Bytes davor)
SAVE_BASE = BADGE_ADDR - 0x420C   # Spielstand im RAM (Misc-Block 0x4200: Geld +8, Orden +C)
BAG_ITEMS = 0x08C67554           # Beutel-Tasche „Items“ (400 Einträge à Item-ID u16 + Anzahl u16) – Abzug Y 15.12.2026: Pokébälle hier, Medizin +0x968
BATTLE_LOC = (0x08803BEA, 0x08803DEA)   # Kampf-Ort (Orts-ID, u16) – zwei Kopien in den Kampf-Einstellungen
BALL_IDS = set(range(1, 17)) | set(range(492, 501)) | {576}

# Statics (Ort-ID, Level) aus den Original-Spielen – der Randomizer ändert die Art, nicht Ort und Level.
# Quelle: PKHeX-Begegnungstabellen. Mülltonnen (Verlassenes Hotel, Pokémon-Dorf) fehlen
# absichtlich: dort gibt es wilde Pokémon mit gleichem Level.
STATICS_XY = {(38, 15), (140, 70), (168, 70), (146, 70), (138, 50)}
STATICS_ORAS = {(278, 40), (306, 40), (308, 40), (306, 50), (316, 70), (316, 80), (334, 50), (338, 50), (312, 50),
                (348, 50), (344, 50), (336, 50), (342, 50), (176, 40), (196, 45), (302, 20), (304, 50),
                (348, 45), (348, 40), (296, 45), (340, 50), (320, 30)}
# Kecleon auf Route 119 und 120 (Lv. 30) – auf Wunsch als Static, obwohl man beim Surfen/Angeln dort
# selten auch wilde Pokémon mit Lv. 30 treffen kann (die dann von Hand umtragen)
STATICS_ORAS |= {(240, 30), (242, 30)}
STATICS_AS = STATICS_ORAS | {(292, 40)}      # Lektrobal im Team-Aqua-Versteck
STATICS_OR = STATICS_ORAS | {(314, 40)}      # Lektrobal im Team-Magma-Versteck

# Ultra Sonne/Ultra Mond: Kapu, Legendäre (Ultradimension), Ultrabestien und feste Begegnungen (PKHeX-Tabellen).
# Ausgelassen: Pinsir auf dem Kokowei-Eiland und Krabbox-Beerenhaufen (gleiche Level wie wilde Pokémon dort).
STATICS_USUM = {(30, 60), (92, 60), (140, 60), (180, 60), (146, 65), (222, 60), (182, 60), (190, 60), (210, 60),
                (220, 60), (224, 60), (72, 29), (60, 29), (20, 28), (20, 29), (230, 19), (126, 34)}
# Totem-Pokémon der Prüfungen (technisch wilde Kämpfe, zählen nicht als Begegnung): (Ort, Level)
TOTEMS_USUM = {(46, 12), (48, 12), (86, 20), (88, 20), (82, 22), (84, 22), (90, 24), (152, 33), (150, 35),
               (174, 49), (156, 55)}

BATTLE_TYPE_TRAINER = 1 << 0
BATTLE_HORDE = 1 << 12          # nur hier verwendet: Horde (zählt nach euren Regeln nicht)


def _ext(raw, ec):
    """Level/KP/Werte aus den 28 Zusatz-Bytes (oder None, wenn unplausibel)."""
    x = pkm6._crypt(raw, ec)
    lv = x[4]
    hp, mx = struct.unpack_from("<HH", x, 8)
    if not (1 <= lv <= 100 and 0 < mx < 1000 and hp <= mx):
        return None
    return {"status": struct.unpack_from("<I", x, 0)[0], "level": lv, "hp": hp, "maxhp": mx,
            "stats": [mx] + list(struct.unpack_from("<5H", x, 12))}


def decode_slot(raw):
    """Ein Team-/Kampfplatz (mind. EXT_OFF+EXT_LEN Bytes) -> Pokémon mit Level/KP, oder None."""
    m = pkm6.decode(raw[:pkm6.STORED], party=False)
    if not m:
        return None
    e = _ext(raw[EXT_OFF:EXT_OFF + EXT_LEN], m["ec"])
    if not e:
        return None
    m.update(e)
    return m


class XYReader:
    game = "y"
    # Adressen (per Diagnose mit Pokémon Y DE ermittelt). Andere Spiele überschreiben sie; None = unbekannt.
    PARTY_ADDR, BOX_ADDR, BATTLE_DEFAULT, BATTLE_SCAN = PARTY_ADDR, BOX_ADDR, BATTLE_DEFAULT, BATTLE_SCAN
    ZONE_PTRS, ZONE_FALLBACK, BADGE_ADDR, BAG_ITEMS, BATTLE_LOC = ZONE_PTRS, ZONE_FALLBACK, BADGE_ADDR, BAG_ITEMS, BATTLE_LOC
    HEAP = HEAP
    RESULT_INFERRED = True       # kein Ergebnis-Feld bekannt: Ausgang aus KP / neuem Pokémon ableiten
    FIELD_DELAY = 0.5            # kurz warten (Pokédex, Spitzname); ein späterer Fang wird per fix_caught korrigiert

    def __init__(self, read, game="y", map_label=None):
        self.read = read
        self.game = game
        self.STATICS = {"x": STATICS_XY, "y": STATICS_XY, "as": STATICS_AS, "or": STATICS_OR,
                        "us": STATICS_USUM, "um": STATICS_USUM}.get(game, set())
        self.TOTEMS = TOTEMS_USUM if game in ("us", "um") else set()
        self.map_label = map_label or []
        self._party_addr = self.PARTY_ADDR
        self._battle = None
        self._battle_scan = float("-inf")
        self._battle_gone = float("-inf")
        self._otid = None
        self._live = {}

    # ---------- Grunddaten ----------
    def valid(self):
        return bool(self.party())

    def save_base(self):
        return self._party_addr if self.party() is not None else None

    def _read_party_at(self, addr):
        raw = self.read(addr, 6 * SLOT)
        mons = []
        for i in range(6):
            # Die Plätze sind nicht lückenlos belegt (Diagnose: 3. Pokémon stand auf Platz 6) -> alle prüfen
            m = decode_slot(raw[i * SLOT:(i + 1) * SLOT])
            if not m or any(x["pid"] == m["pid"] for x in mons):
                continue
            if mons and m["otid"] != mons[0]["otid"]:
                continue
            mons.append(m)
        return mons or None

    def party(self):
        # Immer zuerst die feste Team-Adresse: war das Team beim Laden kurz nicht lesbar, hatte die Suche sonst
        # eine veraltete Kopie gefunden und blieb bis zum Neustart daran hängen (fehlendes Pokémon im Team)
        if self.PARTY_ADDR and self._party_addr != self.PARTY_ADDR:
            mons = self._read_party_at(self.PARTY_ADDR)
            if mons:
                self._party_addr = self.PARTY_ADDR
        mons = self._read_party_at(self._party_addr) if self._party_addr else None
        if mons:
            self._otid = mons[0]["otid"]
            return mons
        now = time.time()
        if now - getattr(self, "_party_scan", float("-inf")) < 10.0:      # teure Suche (16 MB) nur selten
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
        """Notfall: Team woanders im Speicher suchen (Spielversion mit verschobenen Adressen)."""
        lo, hi = self.HEAP
        mem = self.read(lo, hi - lo)
        best = None
        for k in range(0, len(mem) - 6 * SLOT, 4):
            if mem[k:k + 4] == b"\0\0\0\0":
                continue
            m = decode_slot(mem[k:k + SLOT])
            if not m or (self.BATTLE_SCAN[0] <= lo + k < self.BATTLE_SCAN[1]):
                continue
            if self._otid is not None and m["otid"] != self._otid:
                continue
            best = lo + k        # höchste Adresse gewinnt (das echte Team liegt hinter den Kampfresten)
        return best

    def boxes(self):
        out = []
        if self.BOX_ADDR is None:
            return out
        size = BOX_SLOTS * pkm6.STORED
        for bx in range(NUM_BOXES):
            raw = self.read(self.BOX_ADDR + bx * size, size)
            for s in range(BOX_SLOTS):
                chunk = raw[s * pkm6.STORED:(s + 1) * pkm6.STORED]
                if chunk[:8] == b"\0" * 8:
                    continue
                m = pkm6.decode(chunk, party=False)
                if m:
                    m["box"], m["slot"] = bx, s
                    out.append(m)
        return out

    def zone(self):
        n = len(self.map_label) or 360
        for pa in self.ZONE_PTRS:
            try:
                p = struct.unpack("<I", self.read(pa, 4))[0]
                if self.HEAP[0] <= p < self.HEAP[1]:
                    z = struct.unpack("<I", self.read(p + ZONE_OFF, 4))[0]
                    if 0 <= z < n:
                        return z
            except OSError:
                pass
        if self.ZONE_FALLBACK is None:
            return None
        try:
            z = struct.unpack("<I", self.read(self.ZONE_FALLBACK, 4))[0]
            return z if 0 <= z < n else None
        except OSError:
            return None

    def location(self):
        # Im Kampf wird die Feld-Struktur umgebaut – dann das letzte Gebiet von vor dem Kampf nehmen
        if self._battle is None:
            z = self.zone()
            if z is not None:
                self._last_zone = z
        z = getattr(self, "_last_zone", None)
        return {"map": z} if z is not None and self.map_label else None

    def label_for_zone(self, zone):
        ml = self.map_label
        return ml[zone] if zone is not None and 0 <= zone < len(ml) else None

    def trainer_id(self):
        if self._otid is None:
            self.party()
        return self._otid or None

    def battle_location(self):
        """Orts-ID des laufenden wilden Kampfes (wie der spätere Fangort) oder None."""
        if not self.BATTLE_LOC:
            return None
        try:
            a, b = (struct.unpack("<H", self.read(x, 2))[0] for x in self.BATTLE_LOC)
        except OSError:
            return None
        if a != b or not a or a not in self._valid_locs():
            return None
        return a

    def _valid_locs(self):
        v = getattr(self, "_vl", None)
        if v is None:
            v = self._vl = {x for x in self.map_label if isinstance(x, int) and x > 0}
        return v

    def has_balls(self):
        """Hat der Spieler Pokébälle im Beutel? None = nicht lesbar. Vor dem Fang-Tutorial: False."""
        if self.BAG_ITEMS is None:
            return None
        try:
            raw = self.read(self.BAG_ITEMS, 0x640)
        except OSError:
            return None
        found = False
        for o in range(0, len(raw), 4):
            item, cnt = struct.unpack_from("<HH", raw, o)
            if item == 0:
                continue
            if item > 800 or cnt > 999:
                return None          # sieht nicht wie der Beutel aus
            if item in BALL_IDS and cnt:
                found = True
        return found

    def badges(self):
        """Orden = gesetzte Bits im Orden-Byte (liegt direkt hinter dem Geld im Spielstand)."""
        if self.BADGE_ADDR is None:
            return None
        try:
            b = self.read(self.BADGE_ADDR, 1)[0]
        except OSError:
            return None
        return bin(b).count("1")

    # ---------- Kampf ----------
    def _battle_ok(self, base):
        try:
            raw = self.read(base, SLOT)
        except OSError:
            return False
        m = decode_slot(raw)
        return bool(m and (self._otid is None or m["otid"] == self._otid))

    def in_battle(self):
        now = time.time()
        if self._battle and self._battle_ok(self._battle):
            return True
        if self.BATTLE_DEFAULT and self._battle_ok(self.BATTLE_DEFAULT):
            self._battle = self.BATTLE_DEFAULT
            return True
        if self.BATTLE_SCAN and now - self._battle_scan > 15.0:         # teure Suche (2 MB) nur selten – der Kampf liegt fast immer an self.BATTLE_DEFAULT
            self._battle_scan = now
            self._battle = self._scan_battle()
            if self._battle:
                return True
        if self._battle is not None or self._battle_gone == float("-inf"):
            self._battle_gone = now
        self._battle = None
        return False

    def _scan_battle(self):
        party = self.party() or []
        if not party:
            return None
        key = struct.pack("<I", party[0]["ec"])
        lo, hi = self.BATTLE_SCAN
        mem = self.read(lo, hi - lo)
        i = mem.find(key)
        while i >= 0:
            if i % 4 == 0 and lo + i != self._party_addr:
                m = decode_slot(mem[i:i + SLOT])
                if m and m["pid"] == party[0]["pid"]:
                    e = decode_slot(mem[i + ENEMY_OFF:i + ENEMY_OFF + SLOT])
                    if e:
                        return lo + i
            i = mem.find(key, i + 1)
        return None

    def in_field(self):
        return self._battle is None and time.time() - self._battle_gone >= self.FIELD_DELAY

    def find_dto(self, exclude_pids=()):
        return self._battle if self.in_battle() else None

    def _slots(self, addr, n=6):
        raw = self.read(addr, n * SLOT)
        out = []
        for i in range(n):
            m = decode_slot(raw[i * SLOT:(i + 1) * SLOT])
            if not m:
                break
            m["_addr"] = addr + i * SLOT
            out.append(m)
        return out

    def read_dto(self, addr):
        player = self._slots(addr)
        enemy = self._slots(addr + ENEMY_OFF)
        if player and enemy and any(e["pid"] == player[0]["pid"] for e in enemy):
            enemy = []
        if now_live := (player or []) + (enemy or []):
            try:
                self.find_battle_mons(now_live)
            except OSError:
                pass
            for m in now_live:
                a = self._live.get(m["pid"])
                live = self.read_battle_mon(a, m["pid"]) if a else None
                if live and live["maxhp"] == m["maxhp"]:
                    m["hp"] = live["hp"]
                elif a:
                    self._live.pop(m["pid"], None)      # Stelle stimmt nicht mehr -> beim nächsten Mal neu suchen
        otid = self._otid if self._otid is not None else (player[0]["otid"] if player else None)
        wild = bool(enemy) and all(e["otid"] == otid for e in enemy)
        horde = wild and len(enemy) >= 3
        typ = 0 if wild and not horde else BATTLE_TYPE_TRAINER
        if horde:
            typ |= BATTLE_HORDE
        loc = self.location() or {}
        z = loc.get("map")
        label = self.label_for_zone(z)
        if wild:
            bl = self.battle_location()
            if bl is not None:
                label = bl          # Ort aus dem Kampf selbst – stimmt auch, wenn die Feld-Zone noch hinterherhängt
        return {"type": typ, "map": z, "label": label, "player": player or None, "enemy": enemy or None,
                "enemy2": None, "result": 0, "status": 0, "horde": horde}

    # Live-KP im Kampf: eigene Kampf-Struktur (unverschlüsselt) mit Zeiger auf die Pokémon-Kopie:
    #   +0x0 Zeiger (Kopie - 0x40), +0xC Art, +0xE max. KP, +0x10 KP   (Diagnose 04.12.2026, Rotom 7/16)
    LIVE_SCAN = (0x08200000, 0x08300000)

    def find_battle_mons(self, mons):
        # Gemerkte Stellen weiterverwenden; nur für fehlende Pokémon (selten) den Bereich durchsuchen
        cached = {m["pid"]: self._live[m["pid"]] for m in mons if m["pid"] in self._live}
        missing = [m for m in mons if m["pid"] not in cached]
        if not missing or time.time() - getattr(self, "_live_full", 0) < 3.0:
            return cached
        self._live_full = time.time()
        found = dict(cached)
        found.update(self._scan_live(missing))
        self._live.update(found)
        return found

    def _scan_live(self, mons):
        lo, hi = self.LIVE_SCAN
        mem = self.read(lo, hi - lo)
        found = {}
        for m in mons:
            key = struct.pack("<HH", m["species"], m.get("maxhp") or 0)
            i = mem.find(key)
            while i >= 0:
                if i >= 0xC and i % 2 == 0:
                    ptr = struct.unpack_from("<I", mem, i - 0xC)[0]
                    if self.HEAP[0] <= ptr < self.HEAP[1]:
                        try:
                            c = pkm6.decode(self.read(ptr + 0x40, pkm6.STORED), party=False)
                        except OSError:
                            c = None
                        if c and c["pid"] == m["pid"]:
                            found[m["pid"]] = lo + i - 0xC
                            break
                i = mem.find(key, i + 1)
        return found

    def read_battle_mon(self, addr, pid):
        try:
            b = self.read(addr, 0x12)
            ptr = struct.unpack_from("<I", b, 0)[0]
            if not self.HEAP[0] <= ptr < self.HEAP[1]:
                return None
            c = pkm6.decode(self.read(ptr + 0x40, pkm6.STORED), party=False)
        except OSError:
            return None
        if not c or c["pid"] != pid:
            return None
        mx, hp = struct.unpack_from("<HH", b, 0xE)
        return {"hp": hp, "maxhp": mx} if 0 < mx < 1000 and hp <= mx else None

    # Fang: Schon beim „Spitzname geben?“ (Kampfblock ist dann weg, Pokémon noch nicht im Team) liegt
    # eine fertige Kopie mit Ball, Fangort und eigener Trainer-ID im Speicher (Diagnose 04.12.2026: 0880xxxx).
    CATCH_SCAN = (0x08800000, 0x08820000)

    def caught_now(self, enemies):
        if not enemies or not self.CATCH_SCAN:
            return False
        lo, hi = self.CATCH_SCAN
        try:
            mem = self.read(lo, hi - lo)
        except OSError:
            return False
        for e in enemies:
            ec = e.get("ec")
            if ec is None:
                continue
            key = struct.pack("<I", ec)
            i = mem.find(key)
            while i >= 0:
                if i % 4 == 0:
                    m = pkm6.decode(mem[i:i + pkm6.STORED], party=False)
                    if m and m["pid"] == e["pid"] and m["ball"] and m["met"] and \
                            (self._otid is None or m["otid"] == self._otid):
                        e["met"] = m["met"]
                        return True
                i = mem.find(key, i + 1)
        return False

    def find_roamer_slot(self, pid, species, level):
        return None


class ORASReader(XYReader):
    """Omega Rubin / Alpha Saphir: gleiches Pokémon-Format wie X/Y, andere Speicheradressen.
    Per Diagnose mit Alpha Saphir (DE) in Azahar ermittelt (11.12.2026, Route 101/102):
      Team 08CF727C · Kampfblock 081FD780 (Gegner wie bei X/Y +0x1748) · Kampf-Ort 08803BEE/08803E02
      Geld 08C6DDD0, Orden direkt dahinter · Beutel „Items“ 08C6AC80 · Box 08C9A144.
    Trainerkampf (Route 103, Rivale) richtig als Trainer erkannt.
    Noch offen: Feld-Ort (Gebiet außerhalb von Kämpfen)."""
    game = "as"
    PARTY_ADDR = 0x08CF727C
    BOX_ADDR = 0x08C9A144                # Box 1, Platz 1 (Diagnose: Raupy Lv. 3)
    BATTLE_DEFAULT = 0x081FD780
    BATTLE_SCAN = (0x081E0000, 0x08220000)
    ZONE_PTRS = ()
    ZONE_FALLBACK = None
    BADGE_ADDR = 0x08C6DDD4
    BAG_ITEMS = 0x08C6AC80
    BATTLE_LOC = (0x08803BEE, 0x08803E02)

    def __init__(self, read, game="as", map_label=None):
        super().__init__(read, game, map_label)

    def _valid_locs(self):
        return set(range(170, 356, 2))      # Hoenn-Orte (Gen-6-Ortsliste 170–354)

    # Beim Angeln bleiben die beiden Kampf-Ort-Felder leer. Dieses Feld trug in allen Abzügen den Ort
    # (Route 101 = 204, Route 102 = 206 im Gras, Route 114 = 230 geangelt; Diagnose 12.12.2026).
    BATTLE_LOC_ALT = 0x08D36774

    def battle_location(self):
        loc = super().battle_location()
        if loc is not None:
            return loc
        try:
            a = struct.unpack("<H", self.read(self.BATTLE_LOC_ALT, 2))[0]
        except OSError:
            return None
        return a if a in self._valid_locs() else None


class USUMReader(XYReader):
    """Ultra Sonne / Ultra Mond (Gen 7). Pokémon-Format und Kampfblock wie Gen 6, aber im Gen-7-Speicher ab 0x30000000.
    Per Diagnose mit Ultra Sonne (DE) in Azahar ermittelt (11.12.2026, Route 1):
      Team 33F7FA44 (Aufbau wie X/Y, 2 Pokémon im Abstand 0x1E4 bestätigt) · Kampfblock 3002E258 (Gegner +0x1748)
      Live-KP-Strukturen ab 30000000 · Kampf-Ort 301B187C/301B1880 (Route 1 = 8, Hauholi City = 20; nach dem Kampf
      gelöscht) · Geld 33015210.
      Box 33015AB0.
    Noch offen: Beutel, Feld-Ort, Fang-Kopie; Prüfungen werden von Hand eingetragen."""
    game = "us"
    PARTY_ADDR = 0x33F7FA44
    BOX_ADDR = 0x33015AB0                # Box 1, Platz 1 (Diagnose: Giflor)
    BATTLE_DEFAULT = 0x3002E258
    BATTLE_SCAN = (0x30020000, 0x30040000)
    LIVE_SCAN = (0x30000000, 0x30020000)
    HEAP = (0x30000000, 0x34800000)
    CATCH_SCAN = None
    ZONE_PTRS = ()
    ZONE_FALLBACK = None
    BADGE_ADDR = None
    BAG_ITEMS = None
    BATTLE_LOC = (0x301B187C, 0x301B1880)
    MONEY_ADDR = 0x33015210

    def __init__(self, read, game="us", map_label=None):
        super().__init__(read, game, map_label)

    # Der Kampfblock bleibt nach dem Kampf stehen. Ob gerade gekämpft wird, zeigt der Kampf-Speicher am Anfang
    # des Bereichs: im Kampf steht dort 'HPXE' (Diagnose: wild + Trainer ja, draußen 0).
    BATTLE_MARK = (0x30000364, 0x45585048)

    def in_battle(self):
        try:
            mark = struct.unpack("<I", self.read(self.BATTLE_MARK[0], 4))[0]
        except OSError:
            mark = None
        if mark != self.BATTLE_MARK[1]:
            if self._battle is not None or self._battle_gone == float("-inf"):
                self._battle_gone = time.time()
            self._battle = None
            return False
        return super().in_battle()

    def _find_party(self):
        return None                      # 72 MB durchsuchen wäre zu langsam – Adresse kommt aus der Diagnose

    def _valid_locs(self):
        return set(range(6, 234, 2))
