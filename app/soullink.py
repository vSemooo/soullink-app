#!/usr/bin/env python3
"""
Soul-Link-Tracker für Pokémon Platin (DE) mit melonDS
=====================================================
Liest das laufende Spiel live aus melonDS und trägt Begegnungen, Fänge und K.O.s
automatisch in einen gemeinsamen Soul-Link-Run ein.

  Host (startet den Run, Oberfläche läuft hier):
      python soullink.py host --name Ben
  Mitspieler (verbindet sich zum Host):
      python soullink.py join --name Tim --host 26.12.34.56

  Oberfläche im Browser:  http://<Host-IP>:8765
"""
import argparse
import json
import urllib.parse
import os

def _idna_fallback():
    """Notnagel: fehlt in der EXE das Modul encodings.idna, gehen weder Netzwerk noch Server.
    Dann einen einfachen idna-Codec nachrüsten (reicht für normale ASCII-Hostnamen)."""
    import codecs
    try:
        codecs.lookup("idna")
        return
    except LookupError:
        pass

    def enc(s, errors="strict"):
        return s.encode("ascii", errors), len(s)

    def dec(b, errors="strict"):
        return bytes(b).decode("ascii", errors), len(b)
    info = codecs.CodecInfo(enc, dec, name="idna")
    codecs.register(lambda n: info if n in ("idna", "idna2003") else None)


_idna_fallback()
import queue
import struct
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FROZEN = getattr(sys, "frozen", False)
HERE = os.path.dirname(os.path.abspath(__file__))     # Programmdateien (Ordner "programm" oder in der EXE)
APP_DIR = (os.environ.get("SOULLINK_APP_DIR")   # vom Starter gesetzt: Ordner der EXE bzw. von start.py
           or (os.path.dirname(sys.executable) if FROZEN else os.path.dirname(os.path.abspath(__file__))))  # Speicherort
sys.path.insert(0, HERE)
DATA_DIR = os.path.join(APP_DIR, "daten")      # Runs, Einstellungen, ROM-Daten – nach Spiel sortiert
import runs as _runs  # noqa: E402
_MOVED = _runs.organize(APP_DIR, DATA_DIR)      # einmaliger Umzug in die neue Ordnerstruktur
SETTINGS_FILE = os.path.join(DATA_DIR, "einstellungen.json")

import rules  # noqa: E402
from platin_mem import EventTracker, PlatinReader  # noqa: E402
from b2_mem import B2Reader  # noqa: E402

GAMEDATA = json.load(open(os.path.join(HERE, "gamedata_platin_de.json"), encoding="utf-8"))
GAMEDATA.update(game="platin", title="Platin", starter_places=[1, 16])
GAMEDATA_B2 = json.load(open(os.path.join(HERE, "gamedata_b2_de.json"), encoding="utf-8"))
GAMEDATA_B2.update(game="b2", title="Schwarz 2", starter_places=[117])
GAMEDATA_XY = json.load(open(os.path.join(HERE, "gamedata_xy_de.json"), encoding="utf-8"))
GAMEDATA_X = dict(GAMEDATA_XY, game="x", title="X", starter_places=[10])
GAMEDATA_Y = dict(GAMEDATA_XY, game="y", title="Y", starter_places=[10])
# Omega Rubin / Alpha Saphir: gleiche Gen-6-Daten (Orte 170–354 sind die Hoenn-Orte), eigene Caps und Gebiete
ORAS_ENC = [204 + 2 * i for i in range(34)] + [272, 274, 278, 280, 282, 284, 286, 288, 290, 294, 296, 298, 300, 302,
            304, 306, 308, 310, 312, 316, 320, 324, 326, 328, 330, 332, 334, 336, 338, 340, 342, 344, 346, 350, 352,
            184, 196]
ORAS_CAPS = {"gyms": [14, 16, 21, 28, 30, 35, 45, 46], "e4": [52, 53, 54, 55], "champ": 59}
GAMEDATA_OR = dict(GAMEDATA_XY, game="or", title="Omega Rubin", starter_places=[204], caps=ORAS_CAPS,
                   enc_locations=ORAS_ENC, map_label=[])
GAMEDATA_AS = dict(GAMEDATA_OR, game="as", title="Alpha Saphir")
GAMEDATA_US = json.load(open(os.path.join(HERE, "gamedata_usum_de.json"), encoding="utf-8"))
GAMEDATA_US.update(game="us", title="Ultra Sonne", starter_places=[8])
GAMEDATA_UM = dict(GAMEDATA_US, game="um", title="Ultra Mond")
GAMEDATA_E = json.load(open(os.path.join(HERE, "gamedata_emerald_de.json"), encoding="utf-8"))
GAMEDATA_E.update(game="e", title="Smaragd", starter_places=[16])
_FRLG = json.load(open(os.path.join(HERE, "gamedata_frlg_de.json"), encoding="utf-8"))
GAMEDATA_FR = dict(_FRLG, game="fr", title="Feuerrot", starter_places=[88])
GAMEDATA_LG = dict(_FRLG, game="lg", title="Blattgrün", starter_places=[88])
_HGSS = json.load(open(os.path.join(HERE, "gamedata_hgss_de.json"), encoding="utf-8"))
GAMEDATA_HG = dict(_HGSS, game="hg", title="HeartGold", starter_places=[126])
GAMEDATA_SS = dict(_HGSS, game="ss", title="SoulSilver", starter_places=[126])
GBA_CODES = {"BPE": "e", "BPR": "fr", "BPG": "lg"}       # Spielcode (ohne Sprachbuchstaben) -> Spiel
GAMEDATAS = {"platin": GAMEDATA, "b2": GAMEDATA_B2, "x": GAMEDATA_X, "y": GAMEDATA_Y, "or": GAMEDATA_OR, "as": GAMEDATA_AS,
             "us": GAMEDATA_US, "um": GAMEDATA_UM, "e": GAMEDATA_E,
             "fr": GAMEDATA_FR, "lg": GAMEDATA_LG, "hg": GAMEDATA_HG, "ss": GAMEDATA_SS}
CONSOLE_OF_GAME = {"platin": "ds", "b2": "ds", "x": "3ds", "y": "3ds", "or": "3ds", "as": "3ds", "us": "3ds", "um": "3ds",
                   "e": "gba", "fr": "gba", "lg": "gba", "hg": "ds", "ss": "ds"}
GEN6 = ("x", "y", "or", "as", "us", "um")      # 3DS-Spiele (Gen 6 und 7, gleiches Pokémon-Format)
GAME_OF_CODE = {"CPU": "platin", "IRE": "b2", "IRD": "b2", "IPK": "hg", "IPG": "ss"}
CHARS = {int(k, 16): v for k, v in GAMEDATA["chars"].items()}
DEFAULT_PORT = 8765


def decode_nick(hexstr, game="platin"):
    raw = bytes.fromhex(hexstr or "")
    out = []
    for i in range(0, len(raw) - 1, 2):
        c = struct.unpack_from("<H", raw, i)[0]
        if c == 0xFFFF:
            break
        if game in ("b2",) + GEN6:        # Gen 5/6: Unicode
            if c == 0:
                break
            out.append(chr(c) if c < 0xD800 else "")
        else:
            out.append(CHARS.get(c, ""))
    return "".join(out)


def is_shiny(pid, otid):
    if otid is None:
        return False
    return ((otid & 0xFFFF) ^ (otid >> 16) ^ (pid >> 16) ^ (pid & 0xFFFF)) < 8


# ======================================================================= Emulator-Seite
class GameChanged(Exception):
    pass


class GameWatcher(threading.Thread):
    """Verbindet sich mit melonDS, liest Ereignisse und gibt sie an send(event) weiter."""

    def hold(self, seconds=900):
        """Ab jetzt nichts mehr melden und neu verbinden, sobald release() kommt (neue ROM wird geladen)."""
        self._hold_until = time.time() + seconds
        self._reset = True

    def release(self):
        self._hold_until = 0.0
        self._reset = True

    def __init__(self, send, profiles, pid=None, emu_name=None, log=print, only_game=None):
        """profiles: {spiel: {"types": [...], "base": [...]}} – aus der ROM oder Standard."""
        super().__init__(daemon=True)
        self.stop_ev = threading.Event()
        self.send, self.fixed_pid, self.emu_name, self.log = send, pid, emu_name, log
        self.only_game = only_game if only_game in GAMEDATAS else None
        self.profiles = profiles if isinstance(profiles, dict) else {"platin": {"types": profiles}}
        self.game = "platin"
        self.otid = None
        self.status = "Suche Emulator …"
        self._hold_until = 0.0          # „Neuer Run“: bis die neue ROM geladen ist, nichts vom alten Spiel melden
        self._reset = False
        self.types, self.base = GAMEDATA["types"], GAMEDATA["base"]
        self.evos, self.learn, self.caps = GAMEDATA["evos"], GAMEDATA["learn"], GAMEDATA["caps"]

    def set_game(self, game):
        self.game = game
        prof = self.profiles.get(game) or {}
        gd = GAMEDATAS[game]
        self.types = prof.get("types") or gd["types"]
        self.base = prof.get("base") or gd["base"]
        self.evos = prof.get("evos") or gd["evos"]
        self.learn = prof.get("learn") or gd["learn"]
        self.caps = prof.get("caps") or gd["caps"]
        # Entwicklungslinien aus den (evtl. randomisierten) Entwicklungen – für die Dupes-Klausel
        n = len(self.evos)
        parent = list(range(n))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for sp, evs in enumerate(self.evos):
            for _m, _p, t in evs:
                if 0 < t < n:
                    a, b = find(sp), find(t)
                    if a != b:
                        parent[max(a, b)] = min(a, b)
        self.family = [find(i) for i in range(n)]
        self.otid = None
        self.status = "Suche Emulator …"

    def enrich(self, ev):
        def mon(m):
            m = dict(m)
            raw = m.pop("nick_raw", "")
            if CONSOLE_OF_GAME.get(self.game) == "gba":   # Gen 3: eigener Zeichensatz
                import pkm3
                m["nick"] = pkm3.text(bytes.fromhex(raw) if isinstance(raw, str) else raw)
            else:
                m["nick"] = decode_nick(raw, self.game)
            sp = m.get("species", 0)
            m["types"] = self.types[sp] if sp < len(self.types) else None
            return m
        ev["game"] = self.game
        if getattr(self, "tid", None):
            ev["tid"] = self.tid
        fam = getattr(self, "family", None)
        if fam:
            for m in (ev.get("mons") or []) + ([ev["mon"]] if isinstance(ev.get("mon"), dict) else []):
                sp = m.get("species", 0)
                if 0 < sp < len(fam):
                    m["fam"] = fam[sp]
        if ev.get("kind") == "team" and ev.get("mons"):
            # eigene OT-ID (für Shiny-Erkennung) vom ersten Pokémon
            ev["otid"] = self.otid
        for key in ("mons",):
            if key in ev:
                ev[key] = [mon(m) for m in ev[key]]
        if "mon" in ev:
            ev["mon"] = mon(ev["mon"])
        if ev.get("kind") == "box":
            import pkm4
            for m in ev["mons"]:
                b = self.base[m["species"]] if m["species"] < len(self.base) else None
                if b and m.get("exp") is not None:
                    m["level"] = pkm4.level_from_exp(m["exp"], b[6])
                    m["stats"] = pkm4.calc_stats(m["species"], b[:6], m["ivs"], m["evs"], m["level"], m["nature"])
                    m["maxhp"] = m["hp"] = m["stats"][0]
        if ev.get("kind") == "team" and self.game not in GEN6:
            import pkm4
            for m in ev.get("mons") or []:
                if m.get("is_egg"):
                    continue
                b = self.base[m["species"]] if m["species"] < len(self.base) else None
                if not b or m.get("exp") is None:
                    continue
                lv = pkm4.level_from_exp(m["exp"], b[6])
                hp, mx = m.get("hp"), m.get("maxhp")
                broken = (m.get("level") != lv or not mx or hp is None or hp > mx or mx > 999)
                if broken:
                    # Teil-Daten waren gerade unlesbar (Spiel schreibt sie neu) -> aus den sicheren Daten rechnen
                    m["level"] = lv
                    if m.get("ivs") and m.get("evs") and m.get("nature") is not None:
                        m["stats"] = pkm4.calc_stats(m["species"], b[:6], m["ivs"], m["evs"], lv, m["nature"])
                        m["maxhp"] = m["stats"][0]
                    m["hp"] = None          # unbekannt -> keine K.O.-Auswertung aus Müllwerten
                    m["status"] = 0
                    m["unsure"] = True
        if ev.get("kind") in ("team", "box"):
            for m in ev.get("mons") or []:
                sp = m.get("species", 0)
                if 0 < sp < len(self.evos):
                    m["evo"] = self.evos[sp]
                    lv = m.get("level") or 0
                    m["next_moves"] = [x for x in self.learn[sp] if x[0] > lv][:3] if sp < len(self.learn) else []
        if ev.get("kind") == "import":
            import pkm4
            for m in ev["mons"]:
                b = self.base[m["species"]] if m["species"] < len(self.base) else None
                if m.get("level") is None and b and m.get("exp") is not None:
                    m["level"] = pkm4.level_from_exp(m["exp"], b[6])
                m["shiny"] = is_shiny(m["pid"], self.otid)
        if ev.get("kind") == "begegnung_start":
            for m in ev["mons"]:
                m["shiny"] = is_shiny(m["pid"], self.otid)
        return ev

    def run(self):
        if CONSOLE_OF_GAME.get(self.only_game) == "3ds":
            return self._loop(self._connect_3ds)
        if CONSOLE_OF_GAME.get(self.only_game) == "gba":
            return self._loop(self._connect_gba)
        return self._loop(self._connect_ds)

    def _connect_ds(self):
        import memreader
        pids = [(self.fixed_pid, "?")] if self.fixed_pid else memreader.find_emulator_pids(self.emu_name)
        if not pids:
            self.status = "melonDS nicht gefunden – läuft der Emulator?"
            return None
        for pid, name in pids:
            m = memreader.NDSMemory(pid)
            if m.locate(log=self.log, only=self.only_game):
                game = m.game or "platin"
                if game == "b2":
                    reader = B2Reader(m.read, GAMEDATA_B2["map_label"])
                elif game in ("hg", "ss"):
                    from hgss_mem import HGSSReader
                    reader = HGSSReader(m.read, game)
                else:
                    reader = PlatinReader(m.read)
                reader.write = m.write          # für die Sonderbonbons
                return game, reader, getattr(m, "still_same", None)
        self.status = (f"melonDS läuft, aber Pokémon {GAMEDATAS[self.only_game]['title']} (DE) noch nicht im Spiel "
                       f"gefunden – Spielstand geladen? Richtiges Spiel gewählt?") if self.only_game else \
            "melonDS läuft, aber Pokémon Platin, Schwarz 2, HeartGold oder SoulSilver (DE) noch nicht im Spiel gefunden"
        return None

    def _connect_gba(self):
        from mgba_client import MGBAClient
        from gba_mem import EmeraldReader, FRLGReader
        cli = MGBAClient()
        try:
            code = cli.connect()
        except OSError:
            self.status = ("mGBA antwortet nicht – läuft mGBA, und ist das Skript soullink_mgba.lua geladen? "
                           "(Werkzeuge → Skripting → Datei → Skript laden)")
            return None
        game = GBA_CODES.get(code[:3])
        want = self.only_game
        if not game or (want and want != game):
            title = GAMEDATAS[want]["title"] if want in GAMEDATAS else "Smaragd, Feuerrot oder Blattgrün"
            self.status = f"mGBA läuft, aber nicht mit Pokémon {title} (Spielcode {code})"
            cli.close()
            return None
        reader = (EmeraldReader if game == "e" else FRLGReader)(cli.read, game)
        reader.write = cli.write                  # für die Sonderbonbons
        reader.region = code[3:4]
        try:
            if not reader.party():
                self.status = "mGBA verbunden – noch kein Pokémon im Team (Spielstand laden / Starter holen)"
                cli.close()
                return None
        except OSError:
            self.status = "mGBA verbunden – Spiel startet noch …"
            return None
        return game, reader, cli.still_same

    def _connect_3ds(self):
        from azahar import AzaharRPC, TITLES
        from xy_mem import XYReader, ORASReader, USUMReader
        rpc = AzaharRPC()
        try:
            rpc.connect()
        except OSError:
            self.status = ("Azahar antwortet nicht – läuft Azahar und ist unter Debug → Weiteres "
                           "„RPC-Server aktivieren“ eingeschaltet?")
            return None
        game = TITLES.get(rpc.title, self.only_game)
        if rpc.title and rpc.title not in TITLES:
            self.status = "Azahar läuft, aber nicht mit einem unterstützten Pokémon-Spiel"
            return None
        cls = ORASReader if game in ("or", "as") else USUMReader if game in ("us", "um") else XYReader
        reader = cls(rpc.read, game, GAMEDATAS.get(game, GAMEDATA_Y).get("map_label"))
        reader.write = rpc.write                  # für die Sonderbonbons
        try:
            if not reader.party():
                self.status = "Azahar verbunden – noch kein Pokémon im Team (Spielstand laden / Starter holen)"
                return None
        except OSError:
            self.status = "Azahar verbunden – Spiel startet noch …"
            return None
        return game, reader, rpc.still_same

    def _loop(self, connect):
        while not self.stop_ev.is_set():
            if time.time() < self._hold_until:
                self.status = "Neuer Run – neue ROM wird geladen …"
                try:
                    self.send({"kind": "status", "connected": False, "battle": None, "info": self.status})
                except Exception:
                    pass
                self.stop_ev.wait(1)
                continue
            try:
                self._reset = False
                got = connect()
                if not got:
                    try:       # Partner/Oberfläche sehen, woran es hängt (z. B. „noch kein Team gefunden“)
                        self.send({"kind": "status", "connected": False, "battle": None, "info": self.status})
                    except Exception:
                        pass
                    time.sleep(3)
                    continue
                game, reader, still_same = got
                self.set_game(game)
                tracker = EventTracker(reader, lambda e: self.send(self.enrich(e)))
                if CONSOLE_OF_GAME.get(self.game) == "3ds":
                    tracker.BOX_INTERVAL = 8.0      # 31 Boxen über die Skript-Schnittstelle sind teuer; Fänge kommen anders
                    tracker.END_DELAY = 0.6         # Kampfende ist eindeutig (Kampfblock weg), Fang über die Fang-Kopie
                self.status = "verbunden – " + GAMEDATAS[self.game]["title"]
                self.log("Spiel gefunden – Tracker läuft.")
                last_status = 0
                fails = 0
                while not self.stop_ev.is_set():
                  if self._reset:
                    raise GameChanged("neuer Run – verbinde neu")
                  try:
                    req = getattr(self, "dump_req", None)
                    if req:
                        self.dump_req = None
                        try:
                            req["done"](make_dump(reader, self.game, req.get("note", ""), req.get("who", "")))
                        except Exception as e:
                            req["done"](None, str(e))
                    if not reader.in_battle():
                        party = reader.party()
                        if party:
                            self.otid = party[0]["otid"]
                    try:
                        self.tid = reader.trainer_id()
                    except Exception:
                        self.tid = None
                    tracker.tick()
                    breq = getattr(self, "bonbon_req", None)
                    if breq:
                        self.bonbon_req = None
                        try:
                            import bonbons
                            breq["res"] = bonbons.give(reader, self.game, self.tid, breq.get("again"))
                            if breq["res"][0]:
                                self.log(breq["res"][1])
                        except Exception as e:
                            breq["res"] = (False, f"Ging nicht: {e}")
                        breq["ev"].set()
                    bstate = tracker.battle is not None and bool(tracker.battle.get("announced"))
                    if time.time() - last_status > 2 or bstate != getattr(self, "_bstate", None):
                        self._bstate = bstate         # Kampfbeginn/-ende sofort melden, nicht erst nach 2 s
                        last_status = time.time()
                        if still_same and not still_same():
                            raise GameChanged("anderes Spiel oder neue ROM geladen")
                        loc = reader.location() or {}
                        b = tracker.battle
                        battle = None
                        if b and b.get("announced") and b.get("wild"):
                            battle = {"label": b["label"], "mons": [
                                {"species": x["species"], "level": x["level"]} for x in b["enemy"]]}
                        elif b:
                            battle = {"trainer": True}
                        try:
                            badges = reader.badges()
                        except Exception:
                            badges = None
                        try:
                            champ = reader.champion() if hasattr(reader, "champion") else None
                            bmask = reader.badge_mask() if hasattr(reader, "badge_mask") else None
                        except Exception:
                            champ = bmask = None
                        self.send({"kind": "status", "map": loc.get("map"), "battle": battle, "connected": True,
                                   "game": self.game, "badges": badges, "caps": self.caps, "champ": champ, "badge_mask": bmask,
                                   "console": CONSOLE_OF_GAME.get(self.game)})
                    fails = 0
                  except GameChanged:
                    raise
                  except OSError:
                    # einzelne Lesefehler (Emulator kurz beschäftigt) nicht gleich als Verbindungsabbruch werten –
                    # sonst gehen laufende Kämpfe verloren
                    fails += 1
                    if fails >= 12:
                        raise
                  time.sleep(0.1 if CONSOLE_OF_GAME.get(self.game) == "3ds" else 0.25)
            except Exception as e:  # Emulator geschlossen, Spiel neu gestartet …
                self.tid = None
                self.status = f"Verbindung verloren ({e}) – suche erneut"
                self.log(self.status)
                try:
                    self.send({"kind": "status", "connected": False, "battle": None, "info": self.status})
                except Exception:
                    pass
                time.sleep(3)


def dump_ranges(game):
    con = CONSOLE_OF_GAME.get(game)
    if con == "ds":
        return [(0x02000000, 0x02400000)]
    if con == "gba":
        return [(0x02000000, 0x02040000), (0x03000000, 0x03008000)]
    r = [(0x08000000, 0x09000000)]
    if game in ("us", "um"):
        r.append((0x30000000, 0x34800000))
    return r


def make_dump(reader, game, note="", who=""):
    """Speicherabzug wie die Diagnose: eine Zip (Name, Bytes) mit gepacktem Speicher + info.json."""
    import io
    import zipfile
    import zlib
    parts = {}
    for lo, hi in dump_ranges(game):
        comp, out = zlib.compressobj(6), []
        for base in range(lo, hi, 0x10000):
            try:
                buf = reader.read(base, 0x10000)
            except OSError:
                buf = None
            out.append(comp.compress(buf if buf and len(buf) == 0x10000 else bytes(0x10000)))
        out.append(comp.flush())
        parts[f"speicher_{lo:08X}.bin.z"] = b"".join(out)
    info = {"spiel": game, "situation": note, "ort": "", "info": note, "von": who, "quelle": "Tracker-Knopf",
            "zeit": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        info["team"] = [[m["species"], m.get("level")] for m in (reader.party() or [])]
        info["im_kampf"] = bool(reader.in_battle())
    except Exception:
        pass
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_STORED) as z:
        for n, d in parts.items():
            z.writestr(n, d)
        z.writestr("info.json", json.dumps(info, ensure_ascii=False, indent=1))
    title = GAMEDATAS.get(game, {}).get("title", game or "Spiel").replace(" ", "")
    safe = "".join(ch for ch in (who or "") if ch.isalnum())
    return f"{title}_{safe or 'Spieler'}_{time.strftime('%H%M%S')}.zip", bio.getvalue()


def save_dump(name, data):
    d = os.path.join(DATA_DIR, "diagnose", "abzuege")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, os.path.basename(name))
    with open(path, "wb") as f:
        f.write(data)
    return path


class QuietServer(ThreadingHTTPServer):
    """Wie ThreadingHTTPServer, aber ohne Fehlerausgabe, wenn der Browser eine Anfrage abbricht."""
    daemon_threads = True

    def server_bind(self):
        # wie HTTPServer.server_bind, aber ohne socket.getfqdn() (langsam und braucht den idna-Codec)
        import socketserver
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


# ======================================================================= Host-Seite
class RunStore:
    def __init__(self, path, solo=False, game=None, host=None):
        self.path = path
        self.host = host
        self.lock = threading.Lock()
        if os.path.exists(path):
            state = json.load(open(path, encoding="utf-8"))
        else:
            state = rules.new_state(solo=solo)
        if game in GAMEDATAS and not state.get("game"):
            state["game"] = game
        if host and not solo:
            state["host"] = host
        self.run = rules.Run(state, GAMEDATAS.get(state.get("game"), GAMEDATA))
        self.wrong = {}          # Mitspieler mit anderem Spiel: name -> (spiel, zeit)
        self.join_req = {}       # fremder Spieler will in einen vollen Run: name.lower() -> {name, t, run}
        self.join_no = {}        # abgelehnt: name.lower() -> zeit
        self.rom_runs = {}       # Mitspieler: name.lower() -> zu welchem Run (created) seine geladene ROM gehört
        self.switching = False   # Host lädt gerade die ROM für einen neuen Run
        self.pending = None      # „Neuer Run“ gedrückt, wartet bis alle ihre neue ROM geladen haben
        self.done_req = None     # „Run geschafft“: wer hat schon bestätigt
        self.seen_at = {}        # name.lower() -> letztes Lebenszeichen
        self.versions = {}       # name.lower() -> App-Version
        self.gate_open = False   # zählt erst, wenn alle Spieler einmal gleichzeitig verbunden waren
        self.run_ctx = None

    def next_nr(self):
        import runs as _r
        nrs = [self.run.s.get("nr") or 0]
        try:
            nrs += [x.get("nr") or 0 for x in _r.list_archived(self.run_ctx[0])] if self.run_ctx else []
        except Exception:
            pass
        return max(nrs) + 1

    def start_pending(self, by, full=False):
        """„Neuer Run“: noch nichts archivieren – erst wenn alle ihn selbst gedrückt und ihre neue ROM geladen haben.
        Wer schon läuft und nochmal drückt, ist damit dabei. Bei 2 vs 2 (aus dem Tracker) startet nur das eigene
        Team neu, das andere spielt im selben Rennen weiter."""
        import uuid
        go = False
        with self.lock:
            me = (by or "").lower()
            p = self.pending
            if p:
                if me in [n.lower() for n in p["need"]] and me not in p["pressed"]:
                    p["pressed"].append(me)
                    self.run.log(None, f"{by} ist beim {'Neustart' if p.get('team') is not None else 'neuen Run'} dabei.")
                    go = me == (self.host or "").lower()
                pend = dict(p)
            else:
                team = None
                if self.run.vs() and not full:
                    sl_ = self.run.slot_of(by) if hasattr(self.run, "slot_of") else None
                    if sl_:
                        team = next(i for i, t in enumerate(self.run.teams()) if sl_ in t)
                if team is not None:
                    tslots = self.run.teams()[team]
                    need = [self.run.s["players"][k]["name"] for k in tslots if k in self.run.s["players"]]
                    nr = self.run.s.get("nr")
                else:
                    need = self.players_now()
                    if self.host and self.host.lower() not in [n.lower() for n in need]:
                        need.insert(0, self.host)
                    nr = self.next_nr()
                self.pending = {"id": uuid.uuid4().hex[:10], "nr": nr, "by": by, "need": need, "pressed": [me],
                                "ready": {}, "err": {}, "t": time.time(), "team": team,
                                "restart": (self.run.s.get("restarts") or [0, 0])[team] + 1 if team is not None else None}
                if team is not None:
                    self.run.log(None, f"{by} will mit Team {self.run.team_name(team)} neu starten – "
                                       f"jeder im Team drückt selbst „Neuer Run“. Das andere Team spielt weiter.")
                else:
                    self.run.log(None, f"{by} will einen neuen Run – jeder drückt selbst „Neuer Run“, dann lädt er seine neue ROM.")
                go = me == (self.host or "").lower() or self.run.s.get("solo")
                pend = dict(self.pending)
        cb = getattr(self, "on_pending", None)
        if cb and go:
            cb(pend)
        return pend

    def pend_blocks(self, name):
        """Zählt für diesen Spieler gerade nichts? (neuer Run in Vorbereitung – bei 2 vs 2 nur sein Team)"""
        p = self.pending
        if not p:
            return False
        return p.get("team") is None or (name or "").lower() in [n.lower() for n in p["need"]]

    def mark_ready(self, name, pid, ok=True, err=""):
        with self.lock:
            p = self.pending
            if not p or p["id"] != pid:
                return {"error": "Kein neuer Run in Vorbereitung."}
            if ok:
                p["ready"][name.lower()] = True
                p["err"].pop(name.lower(), None)
            else:
                p["err"][name.lower()] = err or "Fehler"
            done = all(n.lower() in p["ready"] for n in p["need"])
        if done:
            if p.get("team") is not None:
                self.commit_restart()
            else:
                self.commit_pending()
        return {"ok": True}

    def run_done(self, me, act):
        """Run als geschafft markieren – erst wenn ALLE Spieler bestätigt haben."""
        with self.lock:
            if self.run.s.get("done"):
                return {"ok": True}
            names = self.players_now() or [me]
            if act == "no":
                if self.done_req:
                    self.run.log(None, f"{me} will den Run noch nicht abschließen.")
                self.done_req = None
                return {"ok": True}
            if me.lower() not in [n.lower() for n in names]:
                return {"error": "Nur Spieler dieses Runs können ihn abschließen."}
            if not self.done_req:
                self.done_req = {"by": me, "ok": [], "t": time.time()}
                self.run.log(None, f"{me} will Run {self.run.s.get('nr') or ''} als geschafft markieren.")
            if me.lower() not in self.done_req["ok"]:
                self.done_req["ok"].append(me.lower())
            if all(n.lower() in self.done_req["ok"] for n in names):
                self.run.s["done"] = {"t": time.time(), "by": names}
                self.done_req = None
                self.run.log(None, f"🏆 Run {self.run.s.get('nr') or ''} geschafft!")
                self.save()
            return {"ok": True}

    def cancel_pending(self, by=""):
        with self.lock:
            if not self.pending:
                return
            self.pending = None
            self.run.log(None, f"Neuer Run abgebrochen{' von ' + by if by else ''} – es geht mit dem bisherigen Run weiter.")
        cb = getattr(self, "on_pending_cancel", None)
        if cb:
            cb()

    def commit_restart(self):
        """2 vs 2: nur ein Team startet neu – gleicher Run, das andere Team behält alles."""
        with self.lock:
            p = self.pending
            if not p or p.get("team") is None:
                return
            self.run.action({"type": "team_reset", "team": p["team"]})
            self.pending = None
            self.last_commit = p["id"]
            self.save()
        cb = getattr(self, "on_committed", None)
        if cb and (self.host or "").lower() in [n.lower() for n in p["need"]]:
            cb()

    def commit_pending(self):
        import runs as _r
        with self.lock:
            p = self.pending
            if not p or not self.run_ctx:
                return
            old_state = self.run.s
        fn = _r.new_run(self.run_ctx[0], self.run_ctx[1], self)
        with self.lock:
            self.run.s["nr"] = p["nr"]
            self.run.s["max_players"] = getattr(self, "next_max", None) or old_state.get("max_players") or 2
            self.next_max = None
            nv = getattr(self, "next_vs", None)
            if nv:
                self.run.action({"type": "vs_setup", "seats": nv})
            elif old_state.get("vs") and nv is None:      # „Neuer Run“ im Tracker: bleibt 2 vs 2
                self.run.action({"type": "vs_setup", "seats": old_state.get("seats") or {}})   # Folge-Run bleibt 2 vs 2
            self.next_vs = None
            self.save()
            cr = self.run.s.get("created")
            for n in p["need"]:
                if n.lower() != (self.host or "").lower():
                    self.rom_runs[n.lower()] = cr   # die vorbereitete ROM gehört zu diesem neuen Run
            self.pending = None
            self.last_commit = p["id"]
            self.run.log(None, f"Neuer Run {p['nr']} gestartet – alle haben ihre neue ROM.")
        ca = getattr(self, "on_archived", None)
        if ca:
            ca(old_state, fn)
        cb = getattr(self, "on_committed", None)
        if cb:
            cb()

    def replace_state(self, state):
        """Anderen Run übernehmen (neuer Run oder wiederhergestellter) – auch während der Tracker läuft."""
        with self.lock:
            if self.host and not state.get("solo"):
                state["host"] = self.host
            self.run = rules.Run(state, GAMEDATAS.get(state.get("game"), GAMEDATA))
            self.save()

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.run.s, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def players_now(self):
        return [p.get("name", "") for p in self.run.s.get("players", {}).values() if p.get("name")]

    def _gate(self, name):
        """Soul Link: erst zählen, wenn beide (alle) Spieler einmal gleichzeitig da waren."""
        self.seen_at[name.lower()] = time.time()
        if self.gate_open or self.run.s.get("solo"):
            self.gate_open = True
            return True
        now = time.time()
        live = {k for k, t in self.seen_at.items() if now - t < 20}
        if self.host:
            live.add(self.host.lower())         # der Host ist immer da
        if len(live) >= self.run.nmax():        # alle Spieler des Runs (2 bis 4) gleichzeitig da
            self.gate_open = True
            self.run.log(None, "Alle Spieler verbunden – der Tracker zählt.")
            cb = getattr(self, "on_gate_open", None)
            if cb:
                threading.Thread(target=cb, daemon=True).start()   # eigenes Spiel neu einlesen
        return self.gate_open

    def event(self, name, ev):
        with self.lock:
            if not self._gate(name) or self.pend_blocks(name) or self.run.s.get("done"):
                if ev.get("kind") != "status":
                    return {}                    # noch nicht alle da / neuer Run wird vorbereitet
            g = ev.get("game")
            if g in GAMEDATAS:
                cur = self.run.s.get("game")
                if cur is None:
                    self.run.s["game"] = g
                    self.run = rules.Run(self.run.s, GAMEDATAS[g])
                    self.run.log(None, f"Spiel erkannt: {GAMEDATAS[g]['title']}.")
                elif cur != g:
                    if name not in self.wrong:
                        self.run.log(None, f"Achtung: {name} spielt {GAMEDATAS[g]['title']}, der Run ist aber "
                                           f"{GAMEDATAS[cur]['title']}. Bis {name} wechselt, zählt von ihm nichts.")
                    self.wrong[name] = (g, time.time())
                elif name in self.wrong:
                    self.wrong.pop(name, None)
                    self.run.log(None, f"{name} spielt jetzt auch {GAMEDATAS[cur]['title']}.")
            w = self.wrong.get(name)
            if w and time.time() - w[1] < 20 and ev.get("kind") != "status":
                return {"ignored": "anderes Spiel", "game": self.run.s.get("game")}   # nichts in den falschen Run
            r = self.run.apply(name, ev)
            self.run.vs_check()
            if isinstance(r, dict) and r.get("error") == "Run ist voll":
                self._join_request(name)
            if isinstance(r, dict):
                r = dict(r, game=self.run.s.get("game"))
                req = self.dump_pending.pop(name.lower(), None) if getattr(self, "dump_pending", None) else None
                if req:
                    r["dump"] = req
            if ev.get("kind") != "status":
                self.save()
            return r

    def note(self, text):
        with self.lock:
            self.run.log(None, text)
            self.save()

    def request_dumps(self, who, note):
        """Speicherabzug anfordern: who = me | partner | both. Partner bekommen die Bitte mit der nächsten Antwort."""
        msgs = []
        if who in ("me", "both"):
            fn = getattr(self, "local_dump", None)
            if fn and fn(note):
                msgs.append("bei dir")
            else:
                msgs.append("bei dir nicht möglich (Spiel nicht verbunden)")
        if who in ("partner", "both"):
            if not hasattr(self, "dump_pending"):
                self.dump_pending = {}
            host = (self.host or "").lower()
            for p in self.run.s.get("players", {}).values():
                nm = (p.get("name") or "").lower()
                if nm and nm != host:
                    self.dump_pending[nm] = {"note": note, "t": time.time()}
                    msgs.append(f"bei {p.get('name')} angefordert")
        self.note("Speicherabzug: " + ", ".join(msgs) + ".")
        return {"ok": True, "msg": ", ".join(msgs)}

    UNDO_TYPES = {"tut_done", "set_result", "set_dead", "reroll", "promote", "set_species", "clear_slot", "manual_enc", "move",
                  "override", "prompt", "start_challenge", "badges"}

    def action(self, act, me=""):
        with self.lock:
            if act.get("type") == "undo":
                if not getattr(self, "undo", None):
                    return {"error": "Nichts zum Rückgängigmachen"}
                state, what = self.undo.pop()
                self.run = rules.Run(state, GAMEDATAS.get(state.get("game"), GAMEDATA))
                self.run.log(None, f"Rückgängig: {what}")
                self.save()
                return {}
            before = json.dumps(self.run.s) if act.get("type") in self.UNDO_TYPES else None
            r = self.run.action(act, me=me)
            if before is not None and not (r or {}).get("error"):
                last = self.run.s["log"][-1]["text"] if self.run.s.get("log") else act.get("type")
                self.undo = (getattr(self, "undo", None) or [])[-19:] + [(json.loads(before), last)]
            self.save()
            return r

    def _join_request(self, name):
        """Jemand, der nicht zum aktuellen Run gehört, ist verbunden: dem Host anbieten, zu seinem Run zu
        wechseln (gleicher Partnername, gleiches Spiel) oder einen neuen mit ihm zu starten."""
        k = name.lower()
        now = time.time()
        if now - self.join_no.get(k, 0) < 600:
            return
        old = self.join_req.get(k)
        if old:
            old["t"] = now
            return
        run = None
        try:
            import runs
            me = [p.get("name", "").lower() for p in self.run.s.get("players", {}).values()]
            for r in runs.list_archived(DATA_DIR, self.run.s.get("game")):
                names = [n.lower() for n in r.get("players") or []]
                if k in names and not r.get("solo") and not r.get("gameover"):
                    run = {"file": r["file"], "nr": r.get("nr"), "players": r.get("players")}
                    break
        except Exception:
            pass
        self.join_req[k] = {"name": name, "t": now, "run": run,
                            "can_add": not self.run.s.get("solo") and self.run.nmax() < 4}
        self.run.log(None, f"{name} möchte mitspielen – dieser Run gehört aber "
                           f"{' & '.join(p.get('name', '?') for p in self.run.s.get('players', {}).values())}.")

    def view(self):
        with self.lock:
            v = rules.view(self.run)
            now = time.time()
            for k, q in list(self.join_req.items()):
                if now - q["t"] > 20 or any(p.get("name", "").lower() == k for p in self.run.s.get("players", {}).values()):
                    self.join_req.pop(k, None)
            if self.join_req:
                v["join_request"] = max(self.join_req.values(), key=lambda q: q["t"])
            cur = self.run.s.get("game")
            for name, (g, t) in self.wrong.items():
                if time.time() - t < 20 and cur in GAMEDATAS:
                    v["warnings"] = [f"{name} hat {GAMEDATAS[g]['title']} geladen, der Run ist aber "
                                     f"{GAMEDATAS[cur]['title']} – bis er wechselt, wird von ihm nichts gezählt."] + \
                        list(v.get("warnings") or [])
            now = time.time()
            if self.pending:
                v["pending"] = {**self.pending, "names": self.pending["need"]}
            others = [n for n in self.players_now() if n.lower() != (self.host or "").lower()]
            if not self.run.s.get("solo") and self.host:
                if not self.gate_open:
                    miss = self.run.nmax() - len(self.players_now())
                    v["gate_wait"] = [n for n in others if now - self.seen_at.get(n.lower(), 0) > 20] + \
                        ([f"{miss} weitere{'n' if miss == 1 else ''} Mitspieler"] if miss > 0 else [])
                    if not v["gate_wait"]:
                        v["gate_wait"] = ["alle Mitspieler"]
                v["offline"] = [n for n in others if now - self.seen_at.get(n.lower(), 0) > 25]
            v["versions"] = dict(self.versions)
            v["done"] = self.run.s.get("done")
            if self.done_req:
                v["done_req"] = dict(self.done_req)
            pl = [p for p in self.run.s.get("players", {}).values() if p.get("name")]
            v["champ_all"] = bool(pl) and all(p.get("champ") for p in pl)
            v["app_version"] = APP_VERSION
            cr = self.run.s.get("created")
            wait = [p.get("name") for p in self.run.s.get("players", {}).values()
                    if p.get("name") and self.rom_runs.get(p["name"].lower()) not in (None, cr)]
            if self.switching and self.host:
                wait.insert(0, self.host)
            v["waiting"] = wait
        return v


def _app_version():
    for d in (HERE, os.path.dirname(HERE)):
        for fn in (".version", "VERSION"):
            try:
                v = open(os.path.join(d, fn), encoding="utf-8").read().strip()
                if v:
                    return v.lstrip("v")
            except OSError:
                pass
    return "dev"


APP_VERSION = _app_version()
_STARTER_LOGGED = set()
LOG_FN = print                                   # Startfenster setzt hier sein Protokoll ein


def starters_for(game):
    """USUM: welche Pokémon hinter Bauz/Flamiau/Robball stecken (aus der geöffneten ROM)."""
    try:
        import emulatoren
        import starter3ds
    except ImportError:
        return {}
    rom = emulatoren.LAST_ROM.get(game)
    if game not in starter3ds.GIFT_PATH or not rom:
        return {}
    try:
        st = starter3ds.read_starters(rom, game)
    except Exception as ex:
        if (rom, "err") not in _STARTER_LOGGED:
            _STARTER_LOGGED.add((rom, "err"))
            LOG_FN(f"Starter aus der ROM nicht lesbar ({os.path.basename(rom)}): {ex}")
        return {}
    if rom not in _STARTER_LOGGED:
        _STARTER_LOGGED.add(rom)
        LOG_FN(f"Starter in {os.path.basename(rom)}: " + ", ".join(f"#{sp} Lv. {lv}" for sp, _f, lv in st))
    return {"starters": [{"orig": o, "species": sp, "form": f, "level": lv}
                         for o, (sp, f, lv) in zip(starter3ds.ORIG, st)]}


def gamedata_of(store):
    g = store.run.g
    out = {k: g[k] for k in ("game", "title", "species", "locations", "type_names", "natures",
                             "abilities", "items", "moves")}
    out["egg_givers"] = g.get("egg_givers") or {}
    out["enc_locations"] = g.get("enc_locations") or []
    return out


def archived_list():
    """Alte Runs für die Handy-Ansicht: [(Zusammenfassung mit file, Pfad)] aller Spiele."""
    out = []
    for d in _runs._archive_dirs(DATA_DIR):
        for fn in os.listdir(d):
            if fn.endswith(".json"):
                path = os.path.join(d, fn)
                st = _runs.load(path)
                if st:
                    out.append(({"file": fn, **_runs.summary(st)}, path))
    out.sort(key=lambda x: (x[0].get("nr") or 0, x[0].get("created") or 0), reverse=True)
    return out


def archived_payload(path):
    """Einen alten Run so aufbereiten, wie ihn die Handy-Ansicht braucht (Ansicht + Spieldaten)."""
    import copy
    st = _runs.load(path)
    run = rules.Run(copy.deepcopy(st), GAMEDATAS.get(st.get("game"), GAMEDATA))
    g = run.g
    gd = {k: g[k] for k in ("game", "title", "species", "locations", "type_names", "natures",
                            "abilities", "items", "moves")}
    gd["egg_givers"] = g.get("egg_givers") or {}
    gd["enc_locations"] = g.get("enc_locations") or []
    return {"state": rules.view(run), "gamedata": gd}


def make_handler(store, code, run_ctx=None):
    ui = open(os.path.join(HERE, "ui.html"), "rb").read()
    store.run_ctx = run_ctx

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, status=200):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _local(self):
            return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

        def _code_ok(self):
            """Ansehen nur mit Raum-Code (auf dem eigenen PC immer)."""
            if not code or self._local():
                return True
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return (self.headers.get("X-Code") or (q.get("code") or [""])[0]) == code

        def do_GET(self):
            if self.path.startswith("/api/") and not self.path.startswith("/api/launcher") and not self._code_ok():
                return self._json({"error": "Raum-Code nötig", "need_code": True}, 401)
            if self.path.startswith("/api/starters"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                return self._json(starters_for((q.get("game") or [""])[0]))
            if self.path.startswith("/api/launcher"):
                return self._json({"url": globals().get("LAUNCHER_URL") if self._local() else None})
            if self.path.split("?")[0] in ("/", "/index.html"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(ui)))
                self.end_headers()
                self.wfile.write(ui)
            elif self.path.split("?")[0] == "/overlay":
                ov = open(os.path.join(HERE, "overlay.html"), "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(ov)))
                self.end_headers()
                self.wfile.write(ov)
            elif self.path == "/api/state":
                self._json(store.view())
            elif self.path == "/api/runs":
                import runs
                manage = run_ctx is not None and self._local()
                out = {"manage": manage, "archived": []}
                if run_ctx is not None:
                    with store.lock:
                        runs.ensure_numbers(run_ctx[0], store.run.s)
                        out["current"] = runs.summary(store.run.s)
                    out["archived"] = runs.list_archived(run_ctx[0], run_ctx[1].get("game"))
                out["del_gameover"] = bool(load_settings().get("del_gameover"))
                self._json(out)
            elif self.path == "/api/gamedata":
                self._json(gamedata_of(store))
            elif self.path == "/api/online":
                if not self._local():
                    return self._json({"error": "nur auf dem PC des Hosts"}, 403)
                import online
                self._json(online.public(DATA_DIR))
            else:
                self._json({"error": "nicht gefunden"}, 404)

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", 0))
                cap = 300_000_000 if self.path == "/api/dump_upload" else 1_000_000
                body = json.loads(self.rfile.read(min(n, cap)) or b"{}")
            except Exception:
                return self._json({"error": "ungültige Anfrage"}, 400)
            if code and body.get("code") != code:
                return self._json({"error": "Falscher Raum-Code"}, 403)
            if self.path == "/api/event":
                nm, ev = str(body.get("name", "?"))[:24], body.get("event") or {}
                if body.get("ver"):
                    store.versions[nm.lower()] = str(body["ver"])[:16]
                if ev.get("kind") == "ping":
                    with store.lock:
                        store._gate(nm)
                        rr0 = body.get("rom_run")
                        if rr0 is not None:
                            store.rom_runs[nm.lower()] = rr0
                        out = {"ok": True, "run_created": store.run.s.get("created"), "run_nr": store.run.s.get("nr"),
                               "game": store.run.s.get("game"), "version": APP_VERSION, "pending": None}
                        if store.pending:
                            out["pending"] = {"id": store.pending["id"], "nr": store.pending["nr"],
                                              "pressed": list(store.pending.get("pressed") or []),
                                              "need": [n.lower() for n in store.pending["need"]],
                                              "restart": store.pending.get("restart")}
                        out["committed"] = getattr(store, "last_commit", None)
                    return self._json(out)
                rr = body.get("rom_run")
                if rr is not None:
                    with store.lock:
                        store.rom_runs[nm.lower()] = rr
                        stale = rr != store.run.s.get("created")
                    if stale and ev.get("kind") != "status":
                        # Mitspieler hat noch die ROM des alten Runs geladen – nichts davon in den neuen Run
                        return self._json({"ok": True, "waiting": True, "run_created": store.run.s.get("created"),
                                           "run_nr": store.run.s.get("nr")})
                res = store.event(nm, ev)
                if isinstance(res, dict):
                    res = dict(res, run_created=store.run.s.get("created"), run_nr=store.run.s.get("nr"),
                               version=APP_VERSION, pending=None)
                    if store.pending:
                        res["pending"] = {"id": store.pending["id"], "nr": store.pending["nr"],
                                          "pressed": list(store.pending.get("pressed") or []),
                                          "need": [n.lower() for n in store.pending["need"]],
                                          "restart": store.pending.get("restart")}
                    res["committed"] = getattr(store, "last_commit", None)
                self._json(res)
            elif self.path == "/api/run_opts":
                if not self._local():
                    return self._json({"error": "nur auf dem PC des Hosts"}, 403)
                c = load_settings()
                if "del_gameover" in body:
                    c["del_gameover"] = bool(body["del_gameover"])
                save_settings(c)
                self._json({"ok": True, "del_gameover": bool(c.get("del_gameover"))})
            elif self.path == "/api/join_no":
                if not self._local():
                    return self._json({"error": "nur auf dem PC des Hosts"}, 403)
                k = str(body.get("name") or "").lower()
                with store.lock:
                    store.join_no[k] = time.time()
                    store.join_req.pop(k, None)
                self._json({"ok": True})
            elif self.path == "/api/online":
                if not self._local():
                    return self._json({"error": "nur auf dem PC des Hosts"}, 403)
                import online
                d = online.load(DATA_DIR)
                msg = ""
                if "token" in body:
                    tok = str(body.get("token") or "").strip()
                    if tok:
                        ok, msg = online.check_token(tok)
                        if not ok:
                            return self._json({"error": msg})
                    d["token"] = tok
                if "enabled" in body:
                    d["enabled"] = bool(body["enabled"])
                online.save(DATA_DIR, d)
                self._json(dict(online.public(DATA_DIR), info=msg))
            elif self.path == "/api/action":
                self._json(store.action(body.get("action") or {}, me=str(body.get("me") or "")[:24]))
            elif self.path == "/api/dump":
                if not self._local():
                    return self._json({"error": "Speicherabzüge kann nur der Host auf seinem PC anfordern."}, 403)
                who = body.get("who") if body.get("who") in ("me", "partner", "both") else "me"
                self._json(store.request_dumps(who, str(body.get("note") or "")[:300]))
            elif self.path == "/api/dump_upload":
                import base64
                who = str(body.get("name") or "?")[:24]
                if body.get("error"):
                    store.note(f"Speicherabzug bei {who} ging nicht: {str(body['error'])[:200]}")
                    return self._json({"ok": True})
                try:
                    path = save_dump(str(body.get("file") or "abzug.zip"), base64.b64decode(body.get("data") or ""))
                except Exception as e:
                    return self._json({"error": f"Speichern ging nicht: {e}"})
                store.note(f"Speicherabzug von {who} gespeichert: daten\\diagnose\\abzuege\\{os.path.basename(path)}")
                self._json({"ok": True})
            elif self.path == "/api/rnqs":
                try:
                    import randomizer
                    g = body.get("game") if body.get("game") in GAMEDATAS else store.run.s.get("game")
                    out = randomizer.export_rnqs(g)
                    with store.lock:
                        out.update(run_created=store.run.s.get("created"), run_nr=store.run.s.get("nr"))
                    self._json(out)
                except Exception as e:
                    self._json({"error": f"Einstellungen nicht verfügbar: {e}"})
            elif self.path in ("/api/run_new", "/api/run_restore"):
                import runs
                remote = not self._local()
                if run_ctx is None or (remote and self.path == "/api/run_restore"):
                    return self._json({"error": "Den Run kann nur der Host auf seinem PC wechseln."}, 403)
                if remote:
                    me = str(body.get("me") or "").lower()
                    with store.lock:
                        pl = [p.get("name", "").lower() for p in store.run.s.get("players", {}).values()]
                    if store.run.s.get("solo") or not me or me not in pl:
                        return self._json({"error": "Nur Spieler dieses Runs können einen neuen Run starten."}, 403)
                try:
                    if self.path == "/api/run_new":
                        who = str(body.get("me") or store.host or "Spieler")[:24]
                        pend = store.start_pending(who)
                        cb = getattr(store, "on_new_run", None)
                        if cb and not remote and who.lower() == (store.host or "").lower() and \
                                who.lower() in [n.lower() for n in pend.get("need", [])]:
                            cb()                  # Spiel-Leser anhalten, bis die neue ROM läuft
                    else:
                        cb = getattr(store, "on_new_run", None)
                        if cb:
                            cb()                  # Spiel-Leser anhalten, bis ROM + Spielstand des Runs geladen sind
                        runs.restore(run_ctx[0], run_ctx[1], str(body.get("file", "")), store)
                        cb2 = getattr(store, "on_run_restore", None)
                        if cb2:
                            cb2()
                except Exception as e:
                    return self._json({"error": f"Ging nicht: {e}"})
                self._json({"ok": True})
            elif self.path == "/api/run_ready":
                self._json(store.mark_ready(str(body.get("me") or "")[:24], str(body.get("id") or ""),
                                            bool(body.get("ok", True)), str(body.get("err") or "")[:200]))
            elif self.path == "/api/run_done":
                self._json(store.run_done(str(body.get("me") or "")[:24], str(body.get("act") or "yes")))
            elif self.path == "/api/run_cancel":
                store.cancel_pending(str(body.get("me") or "")[:24])
                self._json({"ok": True})
            else:
                self._json({"error": "nicht gefunden"}, 404)

    return H


# ======================================================================= Start
class Session:
    """Ein laufender Tracker (Host oder Mitspieler). Wird von Konsole und Startfenster genutzt."""

    def __init__(self, cfg, log=print):
        self.cfg, self.log = cfg, log
        self.mode = cfg["mode"]
        self.port = int(cfg.get("port") or DEFAULT_PORT)
        self.ui_url = None
        self.link = "–"          # Verbindungsstatus (Host-Server bzw. Erreichbarkeit des Hosts)
        self.link_ok = False
        self.watcher = None
        self.store = None
        self.srv = None
        self.stop_ev = threading.Event()

    def profiles(self):
        """Typen + Basiswerte: immer die Originalwerte (Einlesen randomisierter ROMs wurde entfernt)."""
        return {}

    def start(self, with_game=True):
        c = self.cfg
        name, code = (c.get("name") or "Spieler")[:24], c.get("code", "")
        if self.mode in ("host", "solo"):
            solo = self.mode == "solo"
            import runs
            store = RunStore(runs.run_path(DATA_DIR, c), solo=solo, game=c.get("game"), host=None if solo else name)
            self.store = store
            try:
                srv = QuietServer(("127.0.0.1" if solo else "0.0.0.0", self.port),
                                          make_handler(store, "" if solo else code, (DATA_DIR, dict(c))))
            except OSError as e:
                raise RuntimeError(f"Port {self.port} ist belegt – läuft der Tracker schon? ({e})")
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.srv = srv
            try:
                import online

                def _build():
                    import runs
                    with store.lock:
                        runs.ensure_numbers(DATA_DIR, store.run.s)
                        cur = runs.summary(store.run.s)
                    return store.view(), cur, gamedata_of(store)
                online.start(DATA_DIR, _build, self.stop_ev, self.log, archived_list, archived_payload)
            except Exception as e:
                self.log(f"Online teilen nicht verfügbar ({e}).")
            self.ui_url = f"http://localhost:{self.port}/?me={urllib.parse.quote(name)}"
            self.link, self.link_ok = f"Server läuft auf Port {self.port}", True
            if solo:
                self.link = "Einzelspieler – nur auf diesem PC"
                self.log(f"Tracker-Oberfläche: {self.ui_url}")
            else:
                self.log(f"Tracker-Oberfläche: {self.ui_url}   (für den Mitspieler: http://<deine-IP>:{self.port})")
            send = lambda ev: store.event(name, ev)  # noqa: E731
        else:
            host = (c.get("host") or "").strip()
            if not host:
                raise RuntimeError("Bitte die IP des Hosts angeben.")
            url = f"http://{host}:{self.port}/api/event"
            self.rom_run = self.seen_run()
            self.ui_url = f"http://{host}:{self.port}/?me={urllib.parse.quote(name)}&code={urllib.parse.quote(code)}"
            q = queue.Queue()

            def sender():
                while not self.stop_ev.is_set():
                    try:
                        ev = q.get(timeout=1)
                    except queue.Empty:
                        continue
                    while True:
                        try:
                            pl = {"code": code, "name": name, "event": ev, "ver": APP_VERSION}
                            if getattr(self, "rom_run", None) is not None:
                                pl["rom_run"] = self.rom_run
                            data = json.dumps(pl).encode("utf-8")
                            req = urllib.request.Request(url, data, {"Content-Type": "application/json"})
                            resp = json.loads(urllib.request.urlopen(req, timeout=5).read())
                            if resp.get("error"):
                                self.link, self.link_ok = f"Host meldet: {resp['error']}", False
                                self.log(self.link)
                            else:
                                self.link, self.link_ok = f"Mit Host {host} verbunden", True
                                if isinstance(resp, dict) and resp.get("dump"):
                                    self.partner_dump(resp["dump"], host, code, name)
                                if isinstance(resp, dict):
                                    self._host_run_seen(resp)     # neuer Run beim Host? -> sofort neue ROM laden
                                hg = resp.get("game") if isinstance(resp, dict) else None
                                if hg in GAMEDATAS and hg != self.cfg.get("game"):
                                    self.follow_game(hg)
                            break
                        except Exception as e:
                            self.link, self.link_ok = f"Host {host} nicht erreichbar", False
                            if ev.get("kind") in ("status", "ping"):
                                break
                            self.log(f"Host nicht erreichbar ({e}) – neuer Versuch in 3 s")
                            time.sleep(3)

            def heartbeat():
                n = 0
                while not self.stop_ev.is_set():
                    if self.watcher is None or not self.watcher.status.startswith("verbunden"):
                        q.put({"kind": "status", "connected": False, "battle": None,
                               "info": self.watcher.status if self.watcher else ""})
                    elif n % 2 == 0:
                        q.put({"kind": "ping"})          # Lebenszeichen: „Almir ist verbunden“ beim Host
                    n += 1
                    time.sleep(4)
            threading.Thread(target=sender, daemon=True).start()
            threading.Thread(target=heartbeat, daemon=True).start()

            def rnqs_sync():
                """Randomizer-Einstellungen des Hosts übernehmen (gleiche Einstellungen, eigene Seeds)."""
                while not self.stop_ev.is_set():
                    try:
                        import randomizer
                        data = json.dumps({"code": code, "game": self.cfg.get("game")}).encode("utf-8")
                        req = urllib.request.Request(f"http://{host}:{self.port}/api/rnqs", data,
                                                     {"Content-Type": "application/json"})
                        resp = json.loads(urllib.request.urlopen(req, timeout=5).read())
                        if isinstance(resp, dict) and not resp.get("error"):
                            randomizer.import_from_host(resp)
                            self._host_run_seen(resp)
                    except Exception:
                        pass
                    self.stop_ev.wait(10)
            threading.Thread(target=rnqs_sync, daemon=True).start()
            send = q.put
            self.link = f"Verbinde mit {host} …"
            self.log(f"Verbinde mit Host {host}:{self.port} … Oberfläche: {self.ui_url}")
        self._send = send
        if self.store is not None:
            self.store.local_dump = self.local_dump
        if with_game:
            self.watcher = GameWatcher(send, self.profiles(), pid=c.get("pid"), emu_name=c.get("emu"), log=self.log,
                                       only_game=c.get("game"))
            self.watcher.start()
        return self

    _RUN_LOCK = threading.Lock()

    def _seen_key(self):
        return f"{(self.cfg.get('host') or '').strip()}|{self.cfg.get('game')}"

    def seen_run(self):
        """Zu welchem Host-Run gehört die ROM, die hier zuletzt geladen wurde? (dauerhaft gespeichert)"""
        return (load_settings().get("host_runs_seen") or {}).get(self._seen_key())

    def set_rom_run(self, rc):
        """Mitspieler: die geladene ROM gehört jetzt zum Host-Run rc."""
        self.rom_run = rc
        c = load_settings()
        c.setdefault("host_runs_seen", {})[self._seen_key()] = rc
        if getattr(self, "host_run_nr", None):
            c.setdefault("host_runs_nr", {})[self._seen_key()] = self.host_run_nr
        save_settings(c)

    def _host_run_seen(self, resp):
        rc = resp.get("run_created")
        if resp.get("run_nr"):
            self.host_run_nr = resp.get("run_nr")
        if not rc:
            return
        with Session._RUN_LOCK:
            old = getattr(self, "_host_run", None)
            if old is None:
                old = self.seen_run()              # auch wenn der neue Run gestartet wurde, als wir nicht verbunden waren
                if old is None:
                    self.set_rom_run(rc)           # erstes Mal bei diesem Host: die geladene ROM gilt
            self._host_run = rc
        pend = resp.get("pending")
        pid = getattr(self, "_pend_id", None)
        me = (self.cfg.get("name") or "").lower()
        if pend and pend.get("id") != pid and (pend.get("pressed") is None or me in pend.get("pressed")):
            # erst laden, wenn ich selbst „Neuer Run“ gedrückt habe
            self._pend_id = pend.get("id")
            cbp = getattr(self, "on_pending", None)
            if cbp:
                threading.Thread(target=cbp, args=(dict(pend),), daemon=True).start()
        elif "pending" in resp and not pend and pid and "run_created" in resp:
            self._pend_id = None
            if old and rc != old and getattr(self, "prepared_nr", None) == resp.get("run_nr"):
                self.prepared_nr = None
                self.set_rom_run(rc)              # neuer Run ist da – die vorbereitete ROM läuft schon
                if self.watcher:
                    self.watcher.release()
                self.log(f"Neuer Run {resp.get('run_nr')} gestartet.")
                return
            if rc == old and resp.get("committed") == pid:
                self.prepared_nr = None          # 2 vs 2: unser Team hat neu gestartet (gleicher Run)
                if self.watcher:
                    self.watcher.release()
                self.log("Neustart fürs Team – neue ROM läuft.")
                return
            if rc == old:
                cbc = getattr(self, "on_pending_cancel", None)
                if cbc:
                    threading.Thread(target=cbc, daemon=True).start()
                return
        if old and rc != old:
            self.log("Der Host hat einen neuen Run gestartet.")
            if self.watcher and getattr(self, "on_new_run", None):
                self.watcher.hold()
            cb = getattr(self, "on_new_run", None)
            if cb:
                threading.Thread(target=cb, args=(self.cfg.get("game"),), daemon=True).start()

    def _dump(self, note, done):
        """Abzug im Spiel-Thread anstoßen; done(ergebnis, fehler) wird dort aufgerufen."""
        w = self.watcher
        if not w or not getattr(w, "status", "").startswith("verbunden"):
            return False
        w.dump_req = {"note": note, "who": self.cfg.get("name") or "", "done": done}
        return True

    def local_dump(self, note):
        def done(res, err=None):
            if res:
                path = save_dump(*res)
                self.store.note(f"Speicherabzug gespeichert: daten\\diagnose\\abzuege\\{os.path.basename(path)}")
            else:
                self.store.note(f"Speicherabzug ging nicht: {err}")
        return self._dump(note, done)

    def partner_dump(self, req, host, code, name):
        """Mitspieler: der Host hat einen Abzug angefordert -> machen und an den Host schicken."""
        import base64
        self.log("Der Host hat einen Speicherabzug angefordert – wird erstellt und geschickt …")

        def done(res, err=None):
            def upload():
                body = {"code": code, "name": name}
                if res:
                    body.update(file=res[0], data=base64.b64encode(res[1]).decode("ascii"))
                else:
                    body["error"] = err or "Spiel nicht verbunden"
                try:
                    req_ = urllib.request.Request(f"http://{host}:{self.port}/api/dump_upload",
                                                  json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"})
                    urllib.request.urlopen(req_, timeout=120).read()
                    self.log("Speicherabzug an den Host geschickt.")
                except Exception as e:
                    self.log(f"Speicherabzug konnte nicht geschickt werden ({e}).")
            threading.Thread(target=upload, daemon=True).start()
        if not self._dump(req.get("note", ""), done):
            done(None, "Spiel bei ihm nicht verbunden")

    @property
    def game(self):
        return self.watcher.status if self.watcher else "aus"

    def follow_game(self, game):
        """Mitspieler: der Host spielt jetzt ein anderes Spiel – mitwechseln (Emulator-Anbindung neu starten)."""
        self.log(f"Der Host spielt jetzt {GAMEDATAS[game]['title']} – wechsle mit. "
                 f"Bitte das Spiel auch im Emulator laden.")
        self.cfg["game"] = game
        try:
            st = load_settings()
            st["game"] = game
            save_settings(st)
        except Exception:
            pass
        if self.watcher:
            self.watcher.stop_ev.set()
            self.watcher = GameWatcher(self._send, self.profiles(), pid=self.cfg.get("pid"), emu_name=self.cfg.get("emu"),
                                       log=self.log, only_game=game)
            self.watcher.start()

    def stop(self):
        """Tracker beenden, ohne das Programm zu schließen (zurück zur Spielauswahl)."""
        self.stop_ev.set()
        if self.watcher:
            self.watcher.stop_ev.set()
        if self.srv:
            try:
                self.srv.shutdown()
                self.srv.server_close()
            except Exception:
                pass
        if self.store:
            try:
                with self.store.lock:
                    self.store.save()
            except Exception:
                pass
        self.log("Tracker beendet – zurück zur Spielauswahl.")


def load_settings():
    try:
        return json.load(open(SETTINGS_FILE, encoding="utf-8"))
    except Exception:
        return {}


def save_settings(cfg):
    try:
        json.dump(cfg, open(SETTINGS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except OSError:
        pass


def main():
    if len(sys.argv) == 1 or set(sys.argv[1:]) <= {"--fenster", "--kein-browser", "--browser"}:
        import launcher
        launcher.run()
        return
    ap = argparse.ArgumentParser(description="Soul-Link-Tracker für Pokémon Platin (melonDS)")
    ap.add_argument("mode", choices=["host", "join", "solo"],
                    help="host = Run starten, join = beim Host mitmachen, solo = normaler Nuzlocke allein")
    ap.add_argument("--name", required=True, help="dein Spielername")
    ap.add_argument("--host", help="IP des Hosts (nur bei join)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--code", default="", help="Raum-Code (beide gleich), schützt vor fremden Eingaben")
    ap.add_argument("--run", default=None, help="Speicherdatei des Runs (Standard: soullink_run.json bzw. nuzlocke_solo.json)")
    ap.add_argument("--rom", help="eure (randomisierte) ROM, damit die Typen stimmen (braucht: pip install ndspy)")
    ap.add_argument("--pid", type=int, help="Prozess-ID des Emulators (falls automatisch nicht gefunden)")
    ap.add_argument("--emu", help="Teil des Prozessnamens, falls nicht melonDS (z. B. 'desmume')")
    ap.add_argument("--no-game", action="store_true", help="nur Oberfläche/Server, kein Spiel auslesen")
    a = ap.parse_args()
    cfg = {"mode": a.mode, "name": a.name, "host": a.host, "port": a.port, "code": a.code, "run": a.run,
           "rom": a.rom, "pid": a.pid, "emu": a.emu}
    try:
        sess = Session(cfg).start(with_game=not a.no_game)
    except RuntimeError as e:
        ap.error(str(e))
    last = None
    while True:
        if sess.game != last:
            print("Spiel:", sess.game)
            last = sess.game
        time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
