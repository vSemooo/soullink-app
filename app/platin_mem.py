"""Speicher-Auswertung für Pokémon Platin (DE, CPUD) – unabhängig vom Emulator.

Benötigt nur eine Lese-Funktion read(addr, length) -> bytes für den NDS-Hauptspeicher
(0x02000000–0x023FFFFF). Erkennt Kämpfe, wilde Begegnungen, deren Ausgang,
K.O.s im Team, neue Pokémon (Geschenke) und den aktuellen Ort.
"""
import struct
import time

from pkm4 import decode

# --- Adressen Platin DE (ermittelt per Emulator-Analyse) ---
OVERLAY_TABLE = 0x021BF510      # geladene Code-Module (Hauptbereich, 8 Einträge à (id, aktiv))
OVERLAY_BATTLE = 16
SAVE_PTR = 0x020C30C0           # -> Spielstand im RAM
OFF_PARTY = 0xD670              # Spielstand + Team (Party-Struktur)
OFF_LOCATION = 0xE858           # Spielstand + aktueller Ort (map, warp, x, z)
OFF_BOXES = 0x1A508             # Spielstand + PC-Boxen (18 Boxen × 30 Plätze × 136 Byte)
NUM_BOXES, BOX_SLOTS, BOX_MON_SIZE = 18, 30, 136

# FieldBattleDTO (Kampf-Übergabe)
DTO_TYPE, DTO_PARTIES, DTO_RESULT = 0x00, 0x04, 0x14
DTO_MAPLABEL, DTO_MAPHEADER = 0x158, 0x15C
DTO_STATUS = 0x18C              # battleStatusMask

STATUS_HONEY_TREE = 1 << 1
STATUS_LEGENDARY = 1 << 3
STATUS_GIRATINA = 1 << 6
# Statics ohne Legendär-Bit: (Karte, Level) – Rotom (Alte Villa) und Kryppuk (Route 209)
SCRIPTED_STATICS = {(300, 20), (356, 25)}

BATTLE_TYPE_TRAINER = 1 << 0
BATTLE_TYPE_LINK = 1 << 2
BATTLE_TYPE_SAFARI = 1 << 5
BATTLE_TYPE_ROAMER = 1 << 8
BATTLE_TYPE_PAL_PARK = 1 << 9
BATTLE_TYPE_CATCH_TUTORIAL = 1 << 10
BATTLE_TYPE_AI_PARTNER = 1 << 6      # Kampf mit Begleiter (z. B. Silvana im Ewigwald)

RESULTS = {1: "besiegt", 2: "verloren", 3: "unentschieden", 4: "gefangen", 5: "geflohen", 6: "gegner_geflohen"}

RAM_LO, RAM_HI = 0x02000000, 0x02400000


def u32(b, o=0):
    return struct.unpack_from("<I", b, o)[0]


class PlatinReader:
    game = "platin"
    RESULT_INFERRED = False

    def in_field(self):
        return True

    def __init__(self, read):
        self.read = read
        self.dto = None
        self._raw, self._delta = None, None

    # ---------- Grunddaten ----------
    def valid(self):
        """Prüft, ob wirklich Platin DE im Speicher läuft."""
        hdr = self.read(0x023FFE00, 16)  # ROM-Header-Kopie am Ende des RAM
        return hdr[12:16] == b"CPUD"

    def save_base(self):
        """Spielstand-Basis. Je nach ROM/Version liegt der Spielstand ein Stück verschoben –
        die Verschiebung wird einmal über die Team-Struktur ermittelt und dann gemerkt."""
        p = u32(self.read(SAVE_PTR, 4))
        if not RAM_LO <= p < RAM_HI:
            return None
        if getattr(self, "_raw", None) == p and self._delta is not None and self._party_ok(p + self._delta):
            return p + self._delta
        self._raw, self._delta = p, self._find_delta(p)
        return None if self._delta is None else p + self._delta

    def _party_ok(self, base, need_trainer=False):
        try:
            raw = self.read(base + OFF_PARTY, 8 + 236)
        except Exception:
            return False
        mx, cnt = struct.unpack_from("<II", raw, 0)
        if mx != 6 or cnt > 6:
            return False
        if cnt and decode(raw[8:8 + 236]) is None:
            return False
        if cnt == 0 or need_trainer:
            # Trainerpass direkt davor: Name (max. 7 Zeichen + 0xFFFF), Geld <= 999999
            t = self.read(base + 0xD640, 0x20)
            name = struct.unpack_from("<8H", t, 0)
            if 0xFFFF not in name or name[0] in (0, 0xFFFF) or u32(t, 0x14) > 999999:
                return False
        return True

    def _find_delta(self, p):
        lo = p + OFF_PARTY - 0x800
        try:
            win = self.read(lo, 0x1000 + 8)
        except Exception:
            return None
        cands = [o - 0x800 for o in range(0, 0x1000, 4)
                 if win[o:o + 4] == b"\x06\0\0\0" and win[o + 4] <= 6 and win[o + 5:o + 8] == b"\0\0\0"]
        for d in sorted(cands, key=abs):
            if self._party_ok(p + d):
                return d
        return None

    def in_battle(self):
        t = self.read(OVERLAY_TABLE, 64)
        return any(struct.unpack_from("<II", t, i * 8) == (OVERLAY_BATTLE, 1) for i in range(8))

    def read_party_at(self, addr):
        if not addr or not RAM_LO <= addr < RAM_HI:
            return None
        raw = self.read(addr, 8 + 6 * 236)
        mx, cnt = struct.unpack_from("<II", raw, 0)
        if mx != 6 or not 0 <= cnt <= 6:
            return None
        mons = []
        for i in range(cnt):
            m = decode(raw[8 + i * 236: 8 + (i + 1) * 236])
            if m is None:
                return None
            mons.append(m)
        return mons

    def party(self):
        b = self.save_base()
        return self.read_party_at(b + OFF_PARTY) if b else None

    def boxes(self):
        """Alle Pokémon in den PC-Boxen: Liste von (box, platz, mon)."""
        b = self.save_base()
        if not b:
            return None
        raw = self.read(b + OFF_BOXES, NUM_BOXES * BOX_SLOTS * BOX_MON_SIZE)
        out = []
        for i in range(NUM_BOXES * BOX_SLOTS):
            chunk = raw[i * BOX_MON_SIZE:(i + 1) * BOX_MON_SIZE]
            if chunk[:4] == b"\0\0\0\0" and chunk[6:8] == b"\0\0":
                continue
            m = decode(chunk, party=False)
            if m:
                m["box"], m["slot"] = i // BOX_SLOTS, i % BOX_SLOTS
                out.append(m)
        return out

    def trainer_id(self):
        """Trainer-ID + geheime ID des Spielstands (ändert sich bei jedem neuen Spiel). 0 = noch keine."""
        b = self.save_base()
        if not b:
            return None
        v = struct.unpack_from("<I", self.read(b + 0xD650, 4), 0)[0]
        return v or None

    OFF_ROUTE202_STATE = 0xE492   # VarsFlags (allg. Block +0xDAC) + VAR_ROUTE_202_STATE (0x4087) * 2

    def tutorial_done(self):
        """Fang-Tutorial (Route 202) erledigt? Das Spiel setzt dann VAR_ROUTE_202_STATE von 0 auf 1."""
        b = self.save_base()
        if not b:
            return None
        v = struct.unpack_from("<H", self.read(b + self.OFF_ROUTE202_STATE, 2), 0)[0]
        if v > 20:
            return None           # sieht nicht nach dem Story-Wert aus
        return v >= 1

    def badges(self):
        """Anzahl Orden (Trainerpass, Spielstand + 0xD65A)."""
        b = self.save_base()
        return bin(self.read(b + 0xD65A, 1)[0]).count("1") if b else None

    def location(self):
        b = self.save_base()
        if not b:
            return None
        m, w, x, z = struct.unpack("<iiii", self.read(b + OFF_LOCATION, 16))
        return {"map": m, "x": x, "z": z}

    def find_battle_mons(self, party):
        """Sucht im Kampf die aktiven BattleMon-Strukturen der eigenen Pokémon (live KP/AP/Status).
        Liefert {pid: adresse}.
        Im Speicher liegen oft noch Reste aus früheren Kämpfen mit gleicher Art/Level/KP-Max (z. B. „schläft“
        und volle KP vom letzten Kampf). Darum alle Treffer sammeln und den nehmen, der am besten zum Team
        passt (KP, AP, Status wie zu Kampfbeginn)."""
        lo, hi = 0x02200000, 0x02400000
        ram = self.read(lo, hi - lo)
        found = {}
        for m in party:
            key = struct.pack("<I", m["pid"])
            best = None
            i = ram.find(key)
            while i >= 0:
                base = i - 104
                if base >= 0 and base % 4 == 0 and \
                        struct.unpack_from("<H", ram, base)[0] == m["species"] and \
                        struct.unpack_from("<I", ram, base + 80)[0] == m.get("maxhp") and \
                        ram[base + 52] == m.get("level"):
                    hp = struct.unpack_from("<i", ram, base + 76)[0]
                    score = (hp == m.get("hp")) * 2 + (list(ram[base + 44:base + 48]) == m.get("pp")) + \
                        (struct.unpack_from("<I", ram, base + 108)[0] == m.get("status"))
                    if best is None or score > best[0]:
                        best = (score, lo + base)
                i = ram.find(key, i + 1)
            if best:
                found[m["pid"]] = best[1]
        return found

    def read_battle_mon(self, addr, pid):
        b = self.read(addr, 124)
        if struct.unpack_from("<I", b, 104)[0] != pid:
            return None
        return {"hp": struct.unpack_from("<i", b, 76)[0], "maxhp": struct.unpack_from("<I", b, 80)[0],
                "pp": list(b[44:48]), "status": struct.unpack_from("<I", b, 108)[0], "level": b[52],
                "boosts": [x - 256 if x > 127 else x for x in b[24:32]]}

    def find_roamer_slot(self, pid, species, level):
        """Platz eines Umherstreifers im Spielstand (Roamer-Struktur: map, ivs, PID, Art, KP, Level …).
        Gleicher Platz = gleicher Umherstreifer, auch wenn die Art randomisiert ist."""
        b = self.save_base()
        if not b:
            return None
        size = min(0x40000, RAM_HI - b)
        blob = self.read(b, size)
        key = struct.pack("<I", pid)
        i = blob.find(key)
        while i != -1:
            if i % 4 == 0 and i + 12 <= len(blob):
                sp, _hp, lv = struct.unpack_from("<HHB", blob, i + 4)
                if sp == species and lv == level:
                    return i - 8          # Beginn der Roamer-Struktur relativ zum Spielstand
            i = blob.find(key, i + 1)
        return None

    # ---------- Kampf ----------
    def find_dto(self, exclude_pids=()):
        """Sucht die Kampf-Übergabestruktur im Heap (einmal pro Kampf).
        Bevorzugt frische Strukturen (noch kein Ergebnis, Gegner nicht aus dem letzten Kampf)."""
        heap = self.read(0x02200000, 0x200000)
        n = len(heap) // 4
        words = struct.unpack("<%dI" % n, heap)
        cache = {}
        found = []

        def party_ok(p):
            if p not in cache:
                cache[p] = (0x02200000 <= p < 0x02400000 - 300 and self.read_party_at(p) not in (None, []))
            return cache[p]

        for i in range(n - 0x60):
            p0, p1 = words[i + 1], words[i + 2]
            if not (0x02200000 <= p0 < 0x02400000 and 0x02200000 <= p1 < 0x02400000):
                continue
            if words[i] > 0xFFFF or words[i + 0x57] > 1000:   # Typ-Flags, mapHeaderID
                continue
            if party_ok(p0) and party_ok(p1):
                addr = 0x02200000 + i * 4
                info = self.read_dto(addr)
                stale = bool(exclude_pids) and {m["pid"] for m in info["enemy"]} <= set(exclude_pids)
                score = (info["result"] == 0) * 2 + (not stale)
                found.append((score, addr))
        return max(found)[1] if found else None

    def read_dto(self, addr):
        d = self.read(addr, 0x190)
        btype, p0, p1, p2, p3, result = struct.unpack_from("<IIIIII", d, 0)
        return {
            "type": btype,
            "player": self.read_party_at(p0),
            "enemy": self.read_party_at(p1),
            "enemy2": self.read_party_at(p3) if btype & 2 else None,
            "result": result,
            "map": u32(d, DTO_MAPHEADER),
            "label": u32(d, DTO_MAPLABEL),
            "status": u32(d, DTO_STATUS),
        }


class EventTracker:
    """Wandelt Speicher-Schnappschüsse in Ereignisse um.

    Ereignisse (dicts mit 'kind'):
      begegnung_start  – wilder Kampf beginnt (Art, Level, Ort)
      begegnung_ende   – Ausgang: gefangen / besiegt / geflohen / gegner_geflohen / verloren
      ko               – ein eigenes Pokémon ist besiegt (HP 0)
      neu              – neues Pokémon im Team, das nicht aus einem Wildkampf kommt (Geschenk, Ei, Starter)
      ort              – aktueller Ort hat sich geändert
    """

    END_DELAY = 4.0   # Sekunden ohne Kampf-Modul, bis ein Kampf als beendet gilt

    def __init__(self, reader, emit, clock=time.time):
        self.clock = clock
        self.no_battle_since = None
        self.r = reader
        self.emit = emit
        self.battle = None
        self.known_pids = None
        self.fainted = set()
        self.last_map = None
        self.caught_pids = set()
        self.horde_pids = set()
        self.last_enemy = set()
        self.last_party_pids = None
        self.imported = False
        self.last_box_sig = None
        self.last_box_scan = float('-inf')
        self.last_team_sig = None
        self.last_team_sent = float('-inf')

    def _mon_info(self, m):
        return {"pid": m["pid"], "species": m["species"], "level": m.get("level"),
                "hp": m.get("hp"), "maxhp": m.get("maxhp"), "nick_raw": m["nick_raw"].hex(),
                "egg": m.get("egg_loc", m.get("egg_plat") or m.get("egg_dp")) or 0,
                "met": m.get("met") or m.get("met_plat") or m.get("met_dp"), "met_level": m.get("met_level"),
                "enc_type": m.get("enc_type")}

    TEAM_INTERVAL = 1.0   # höchstens so oft Team-Details (KP, EVs …) schicken

    def _team_info(self, m):
        i = self._mon_info(m)
        for k in ("nature", "ability", "item", "ivs", "evs", "stats", "moves", "pp", "status", "is_egg", "friendship",
                  "boosts", "active", "hidden_ability", "nicknamed", "exp"):
            if k in m:
                i[k] = m[k]
        return i

    BOX_INTERVAL = 3.0

    def _live_player(self, b, mons, now):
        """Live-KP der eigenen Pokémon im Kampf, K.O.s und Niederlage sofort melden."""
        r = self.r
        missing = [m for m in mons if m["pid"] not in b.get("bm", {})]
        if missing and now - b.get("bm_scan", -99) > 2.0:
            b["bm_scan"] = now
            try:
                found = r.find_battle_mons(missing)       # einmal gefunden: Adresse für den ganzen Kampf behalten
                b.setdefault("bm", {}).update(found)
            except Exception:
                pass
        for m in mons:
            a = b.get("bm", {}).get(m["pid"])
            live = r.read_battle_mon(a, m["pid"]) if a else None
            if live and 0 <= live["hp"] <= live["maxhp"] == m.get("maxhp"):
                b.setdefault("live", {})[m["pid"]] = live
            else:
                if a and live is None:
                    b["bm"].pop(m["pid"], None)           # Struktur gilt nicht mehr -> neu suchen
                live = b.get("live", {}).get(m["pid"])     # kurz nicht gefunden: letzten Wert behalten
            if live:
                m.update(live)
                m["active"] = True
        self._team_detail(mons, now)
        b["player_hp"] = [m.get("hp") for m in mons if not m.get("is_egg")]
        for m in mons:
            if m.get("hp") == 0 and m["pid"] not in self.fainted:
                self.fainted.add(m["pid"])
                self.emit({"kind": "ko", "mon": self._mon_info(m), "map": b.get("map")})
            elif m.get("hp"):
                self.fainted.discard(m["pid"])
        if b["player_hp"] and all(h == 0 for h in b["player_hp"]) and not b.get("wipe"):
            b["wipe"] = True
            self.emit({"kind": "niederlage", "map": b.get("map"), "trainer": not b.get("wild", True)})
    INFER_TIMEOUT = 300.0

    def _infer_result(self, b, now):
        """Für Spiele ohne Ergebnis-Feld (Schwarz 2): Ausgang aus KP und neuen Pokémon ableiten."""
        if b.get("player_hp") and all(h == 0 for h in b["player_hp"]):
            return "verloren"
        if not self.r.in_field() and now - self.no_battle_since < self.INFER_TIMEOUT:
            return None        # Pokédex-Eintrag / Spitzname noch offen
        enemy = {e["pid"] for e in b["enemy"]}
        party = self.r.party() or []
        have = {m["pid"] for m in party}
        if not enemy & have:
            try:
                have |= {m["pid"] for m in (self.r.boxes() or [])}
            except Exception:
                pass
        return "gefangen" if enemy & have else "geflohen"

    def _caught_anyway(self, b):
        """Steht ein Gegner-Pokémon dieses Kampfes jetzt im Team oder in der Box? Dann wurde es gefangen."""
        enemy = {e["pid"] for e in b.get("enemy") or []}
        if not enemy:
            return False
        if hasattr(self.r, "caught_now"):
            try:
                if self.r.caught_now(b.get("enemy_full") or []):
                    return True
            except Exception:
                pass
        try:
            if enemy & {m["pid"] for m in (self.r.party() or [])}:
                return True
            return bool(enemy & {m["pid"] for m in (self.r.boxes() or [])})
        except Exception:
            return False

    def _box_info(self, m):
        i = self._team_info(m)
        i.update({"box": m.get("box"), "slot": m.get("slot"), "exp": m.get("exp")})
        return i

    def _import_info(self, m, where):
        return {"pid": m["pid"], "species": m["species"], "level": m.get("level"), "exp": m.get("exp"),
                "nick_raw": m["nick_raw"].hex(), "hp": m.get("hp"), "maxhp": m.get("maxhp"),
                "met": m.get("met") or m.get("met_plat") or m.get("met_dp"), "met_level": m["met_level"],
                "egg": m.get("egg_loc", m.get("egg_plat") or m.get("egg_dp")), "enc_type": m.get("enc_type"), "ball": m["ball"],
                "where": where}

    def _boxes(self, now, party):
        if now - self.last_box_scan < self.BOX_INTERVAL and self.imported:
            return
        self.last_box_scan = now
        box = self.r.boxes()
        if box is None:
            return
        if not self.imported:
            # Einmal pro Sitzung: alle gefangenen Pokémon (Team + Box) mit Fangort melden –
            # damit ein schon laufender Spielstand nachgetragen werden kann.
            self.imported = True
            mons = [self._import_info(m, "team") for m in party if not m.get("is_egg")] + \
                   [self._import_info(m, "box") for m in box if not m.get("is_egg")]
            self.emit({"kind": "import", "mons": mons})
        sig = repr([(m["pid"], m["box"], m["slot"], m["exp"], m["evs"], m["species"], m["item"], m["moves"])
                    for m in box])
        if sig != self.last_box_sig:
            self.last_box_sig = sig
            self.emit({"kind": "box", "mons": [self._box_info(m) for m in box if not m.get("is_egg")]})

    def _team_detail(self, party, now):
        """Schickt das Team erneut, wenn sich KP/EVs/Werte/Attacken geändert haben."""
        mons = [self._team_info(m) for m in party]
        sig = repr([(x["pid"], x.get("hp"), x.get("level"), x.get("evs"), x.get("stats"), x.get("moves"),
                     x.get("pp"), x.get("item"), x.get("status"), x.get("is_egg"), x.get("boosts")) for x in mons])
        if sig != self.last_team_sig and now - self.last_team_sent >= self.TEAM_INTERVAL:
            self.last_team_sig, self.last_team_sent = sig, now
            self.emit({"kind": "team", "mons": mons})

    def tick(self):
        r = self.r
        if r.save_base() is None:
            return
        now = self.clock()
        fighting = r.in_battle()
        if fighting:
            self.no_battle_since = None
        elif self.no_battle_since is None:
            self.no_battle_since = now

        # ---- Kampfbeginn ----
        if fighting and self.battle is None:
            self.battle = {"dto": None, "start": now, "result": 0, "announced": False}
        if self.battle and self.battle["dto"] is None and fighting and now - self.battle["start"] > 0.3:
            self.battle["dto"] = r.find_dto(self.last_enemy)

        new_battle = False
        if self.battle and self.battle["dto"]:
            info = r.read_dto(self.battle["dto"])
            if self.battle.get("announced") and info["enemy"] and \
                    {m["pid"] for m in info["enemy"]} != {e["pid"] for e in self.battle["enemy"]}:
                # GBA: andere Gegner = schon der nächste Kampf (beim Vorspulen ohne erkennbare Pause dazwischen)
                new_battle = getattr(r, "NEW_BATTLE_ON_ENEMY_CHANGE", False)
                info = {"enemy": None, "player": None, "result": 0}   # Speicher wurde überschrieben
            b = self.battle
            if b.get("announced") and b.get("wild") and b.get("label") is None and b.get("map") is None \
                    and info.get("label") is not None and not b.get("late_label"):
                # 3DS: der Kampf-Ort steht manchmal erst ein paar Bilder nach Kampfbeginn im Speicher ->
                # Gebiet nachreichen, damit nicht nach dem Gebiet „von Hand“ gefragt wird
                b["label"], b["late_label"] = info["label"], True
                self.emit({"kind": "begegnung_start", "map": b["map"], "label": b["label"], "mons": b["enemy"],
                           "safari": False, "roamer": b.get("roamer"), "roamer_slot": b.get("roamer_slot"),
                           "static": b.get("static", False), "honey": False, "partner": False,
                           "balls": r.has_balls() if hasattr(r, "has_balls") else None})
            if not b["announced"] and info["enemy"]:
                b["announced"] = True
                b["type"], b["map"], b["label"] = info["type"], info["map"], info["label"]
                b["enemy"] = [self._mon_info(m) for m in info["enemy"]] + \
                             [self._mon_info(m) for m in (info["enemy2"] or [])]
                b["enemy_full"] = [{"pid": m["pid"], "ec": m.get("ec")} for m in info["enemy"] + (info["enemy2"] or [])]
                b["wild"] = not (info["type"] & (BATTLE_TYPE_TRAINER | BATTLE_TYPE_LINK | BATTLE_TYPE_CATCH_TUTORIAL))
                if (info["type"] & BATTLE_TYPE_TRAINER) and not b.get("rest") and \
                        not info["type"] & (BATTLE_TYPE_LINK | BATTLE_TYPE_CATCH_TUTORIAL):
                    self.emit({"kind": "trainerkampf_start", "map": b["map"]})
                if info.get("horde"):
                    self.horde_pids |= {e["pid"] for e in b["enemy"]}
                    self.emit({"kind": "hinweis", "text": "Horde – zählt nach euren Regeln nicht als Begegnung."})
                    self.emit({"kind": "horde", "pids": [e["pid"] for e in b["enemy"]]})
                if b["wild"] and b["enemy"] and {e["pid"] for e in b["enemy"]} <= self.caught_pids:
                    b["wild"] = False       # Rest des gerade beendeten Fangs (Pokédex/Spitzname), kein neuer Kampf
                    b["rest"] = True
                if b["wild"] and b["enemy"] and (b.get("label"), b["enemy"][0].get("level")) in getattr(r, "TOTEMS", ()):
                    b["wild"] = False       # Totem-Pokémon einer Prüfung: kein Fang möglich, zählt nicht als Begegnung
                    b["rest"] = True
                    self.emit({"kind": "hinweis", "text": "Totem-Pokémon – zählt nicht als Begegnung."})
                if b["wild"]:
                    st = info.get("status", 0)
                    lvl = b["enemy"][0].get("level") if b["enemy"] else None
                    static = bool(st & (STATUS_LEGENDARY | STATUS_GIRATINA)) or (r.game == "platin" and (b["map"], lvl) in SCRIPTED_STATICS) or \
                        (len(b["enemy"]) == 1 and (b.get("label"), lvl) in getattr(r, "STATICS", ()))
                    b["static"] = static
                    b["roamer"] = bool(info["type"] & BATTLE_TYPE_ROAMER)
                    b["roamer_slot"] = None
                    if b["roamer"] and b["enemy"]:
                        e0 = b["enemy"][0]
                        b["roamer_slot"] = r.find_roamer_slot(e0["pid"], e0["species"], e0.get("level"))
                    self.emit({"kind": "begegnung_start", "map": b["map"], "label": b["label"],
                               "mons": b["enemy"], "safari": bool(info["type"] & BATTLE_TYPE_SAFARI),
                               "roamer": b["roamer"], "roamer_slot": b["roamer_slot"], "static": static,
                               "honey": bool(st & STATUS_HONEY_TREE),
                               "partner": isinstance(r, PlatinReader) and (bool(info["type"] & BATTLE_TYPE_AI_PARTNER)
                                                                           or len(b["enemy"]) == 2),
                               "balls": r.has_balls() if hasattr(r, "has_balls") else None})
            if info["result"] in RESULTS:
                b["result"] = info["result"]
            if info["enemy"]:
                b["enemy_hp"] = [m.get("hp") for m in info["enemy"]]
            if info["player"]:
                self._live_player(self.battle, info["player"], now)

        elif self.battle is not None and fighting and now - self.battle["start"] > 3.0:
            # Kampf-Übergabe nicht gefunden: K.O.s trotzdem über das eigene Team verfolgen
            b = self.battle
            if not b.get("warned"):
                b["warned"] = True
                self.emit({"kind": "hinweis", "text": "Kampf erkannt, aber die Kampfdaten wurden nicht gefunden – "
                                                      "K.O.s werden trotzdem über dein Team verfolgt."})
            if "party" not in b:
                b["party"] = [m for m in (r.party() or []) if not m.get("is_egg")]
            if b["party"]:
                self._live_player(b, [dict(m) for m in b["party"]], now)

        if fighting and self.last_team_sig is None:
            party = r.party()          # Team noch nie gemeldet (z. B. direkt nach der Starterwahl)
            if party:
                self._team_detail(party, now)

        if self.battle and self.battle.get("enemy"):
            self.last_enemy = {e["pid"] for e in self.battle["enemy"]}

        # ---- Kampfende (erst nach END_DELAY ohne Kampf-Modul; Pokédex/Spitzname laden es kurz aus) ----
        quick = False
        if (not fighting and self.battle is not None and self.battle.get("announced") and self.battle.get("wild")
                and now - self.no_battle_since >= 0.5 and now - getattr(self, "_quick_t", 0) >= 1.0):
            self._quick_t = now          # schneller Fang: Pokémon steht schon im Team/in der Box
            quick = self._caught_anyway(self.battle)
        if self.battle is not None and (new_battle or (not fighting and (quick or now - self.no_battle_since >= self.END_DELAY))):
            b = self.battle
            res = None
            if quick:
                res = "gefangen"
            elif b.get("announced") and b.get("wild"):
                res = RESULTS.get(b["result"], "unbekannt")
                if res == "unbekannt" and b.get("enemy_hp") and all(h == 0 for h in b["enemy_hp"]):
                    res = "besiegt"
                if res == "unbekannt" and getattr(r, "RESULT_INFERRED", False):
                    res = self._infer_result(b, now)      # None = noch warten (Pokédex/Spitzname)
                if res in ("geflohen", "gegner_geflohen", "unbekannt", "besiegt") and self._caught_anyway(b):
                    res = "gefangen"        # z. B. beim Vorspulen war das Ergebnis-Feld schon weg
            if new_battle and res is None:
                res = "unbekannt"
            if res is not None or not (b.get("announced") and b.get("wild")):
                self.battle = None
                if (b.get("announced") and not b.get("wild") and not b.get("rest")
                        and b.get("type", 0) & BATTLE_TYPE_TRAINER
                        and not b.get("type", 0) & (BATTLE_TYPE_LINK | BATTLE_TYPE_CATCH_TUTORIAL)):
                    self.emit({"kind": "trainerkampf_ende", "map": b.get("map"),
                               "verloren": bool(b.get("wipe")) or RESULTS.get(b.get("result")) == "verloren"})
                if RESULTS.get(b.get("result")) == "verloren" and not b.get("wipe"):
                    b["wipe"] = True
                    self.emit({"kind": "niederlage", "map": b.get("map"), "trainer": not b.get("wild", True)})
            if res is not None and b.get("announced") and b.get("wild"):
                self.emit({"kind": "begegnung_ende", "map": b["map"], "label": b["label"],
                           "met": next((x["met"] for x in b.get("enemy_full") or [] if x.get("met")), None),
                           "mons": b["enemy"], "result": res, "static": b.get("static", False),
                           "roamer": b.get("roamer", False), "roamer_slot": b.get("roamer_slot")})
                if res == "gefangen":
                    self.caught_pids |= {e["pid"] for e in b["enemy"]}

        # ---- Team außerhalb des Kampfes ----
        if not fighting and self.battle is None:
            party = r.party()
            if party is not None:
                self._boxes(now, party)
                pids = {m["pid"] for m in party}
                hatched = {m["pid"] for m in party if not m.get("is_egg")}
                if self.known_pids is None:
                    self.known_pids = set(hatched)
                else:
                    for m in party:
                        if m["pid"] not in self.known_pids and m["pid"] not in self.caught_pids and not m.get("is_egg"):
                            loc = r.location() or {}
                            self.emit({"kind": "neu", "mon": self._mon_info(m), "map": loc.get("map"),
                                       "horde": m["pid"] in self.horde_pids})
                    if pids != self.last_party_pids:
                        self.last_team_sent = float('-inf')     # Teamwechsel sofort melden
                    self.known_pids |= hatched     # Eier erst nach dem Schlüpfen als bekannt merken
                self.last_party_pids = pids
                self._team_detail(party, now)
                for m in party:
                    if m.get("hp") == 0 and m["pid"] not in self.fainted:
                        self.fainted.add(m["pid"])
                        loc = r.location() or {}
                        self.emit({"kind": "ko", "mon": self._mon_info(m), "map": loc.get("map")})
                    elif m.get("hp"):
                        self.fainted.discard(m["pid"])
            if hasattr(r, "tutorial_done") and now - getattr(self, "_tut_t", -99) >= 3.0:
                self._tut_t = now
                td = r.tutorial_done()
                if td is not None and td != getattr(self, "_tut_last", None):
                    self._tut_last = td
                    self.emit({"kind": "tutorial", "done": td})
            loc = r.location()
            if loc and loc["map"] != self.last_map:
                self.last_map = loc["map"]
                self.emit({"kind": "ort", "map": loc["map"]})
