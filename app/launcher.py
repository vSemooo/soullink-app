"""Startfenster für den Soul-Link-Tracker (Version 2): Mitspieler → Konsole → Spiel → Run."""
import json
import os
import socket
import sys
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import runs
import soullink as sl

LOGS = []
STATE = {"session": None, "error": "", "rom_info": ""}


def log(msg):
    line = time.strftime("%H:%M:%S ") + str(msg)
    print(line)
    LOGS.append(line)
    del LOGS[:-200]


def local_ips():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


def start_session(cfg):
    if STATE["session"]:
        return "Tracker läuft bereits."
    try:
        sl.LOG_FN = log
        sess = sl.Session(cfg, log=log)
        sess.on_new_run = _joiner_new_run
        sess.on_pending = prepare_new
        sess.on_pending_cancel = cancel_prep
        STATE["session"] = sess.start()
        if sess.store is not None and sess.mode != "join":
            # „Neuer Run“ im Tracker: Spiel-Leser anhalten, bis switch_rom die neue ROM geladen hat
            def _hold():
                if sl.load_settings().get("launch_emu", True):
                    sess.store.switching = True
                    if sess.watcher:
                        sess.watcher.hold()
            sess.store.on_new_run = _hold

            def _remote_new():               # der Mitspieler hat „Neuer Run“ gedrückt: eigene ROM selbst laden
                def go():
                    res = switch_rom(auto_randomize=True)
                    if res.get("error"):
                        log(f"Neue ROM für den neuen Run: {res['error']}")
                threading.Thread(target=go, daemon=True).start()
            sess.store.on_remote_new_run = _remote_new
            sess.store.on_pending = lambda pend: threading.Thread(target=prepare_new, args=(pend,), daemon=True).start()
            sess.store.on_pending_cancel = lambda: threading.Thread(target=cancel_prep, daemon=True).start()

            def _committed():
                PREP.clear()
                sess.store.switching = False
                _RUNS_CACHE["t"] = 0
                if sess.watcher:
                    sess.watcher.release()
                threading.Thread(target=lambda: (time.sleep(3), purge_pending()), daemon=True).start()
            sess.store.on_committed = _committed
            sess.store.on_gate_open = lambda: sess.watcher and sess.watcher.release()

            def _restored():                # alter Run gewählt: seine ROM + seinen Spielstand laden
                if not sl.load_settings().get("launch_emu", True):
                    return
                res = switch_rom(existing_only=True)
                if res.get("error"):
                    log(f"Run wechseln: {res['error']}")
            sess.store.on_run_restore = lambda: threading.Thread(target=_restored, daemon=True).start()
            sess.store.on_archived = note_purge
        STATE["error"] = ""
        log("Tracker gestartet.")
        return ""
    except Exception as e:
        STATE["error"] = str(e)
        log(f"Fehler: {e}")
        return str(e)


_EMU_CACHE = {"t": 0, "v": {}}


_PROBES = {}


def _probe_3ds():
    from azahar import AzaharRPC, TITLES
    rpc = AzaharRPC(timeout=0.25)
    rpc.connect()
    return {"running": True, "game": TITLES.get(rpc.title)}


def _probe_gba():
    from mgba_client import MGBAClient
    cli = MGBAClient(timeout=0.25)
    code = cli.connect()
    cli.close()
    return {"running": True, "game": sl.GBA_CODES.get(code[:3])}


def _bg_probe(key, fn):
    """Emulator im Hintergrund abfragen und das letzte Ergebnis liefern – Verbindungsversuche können unter
    Windows bis zu 2 s dauern, das darf das Startfenster nicht aufhalten."""
    import threading
    st = _PROBES.setdefault(key, {"busy": False, "t": 0.0, "v": {"running": False}})
    if not st["busy"] and time.time() - st["t"] > 3:
        st["busy"] = True

        def work():
            try:
                v = fn()
            except Exception:
                v = {"running": False}
            st.update(busy=False, t=time.time(), v=v)
        threading.Thread(target=work, daemon=True).start()
    return st["v"]


_DS_GAME = {}      # Prozess-ID -> erkanntes DS-Spiel (Suche läuft im Hintergrund, dauert ein paar Sekunden)


def _ds_game(pid):
    """Welches DS-Spiel läuft in melonDS? Erst nach der Hintergrund-Suche bekannt; danach alle 30 s neu prüfen."""
    import threading
    st = _DS_GAME.get(pid)
    if st and (st["busy"] or time.time() - st["t"] < 30):
        return st["game"]

    def work():
        game = None
        try:
            import memreader
            m = memreader.NDSMemory(pid)
            if m.locate(log=lambda *a: None):
                game = m.game
        except Exception:
            pass
        _DS_GAME[pid] = {"busy": False, "t": time.time(), "game": game}

    _DS_GAME[pid] = {"busy": True, "t": time.time(), "game": (st or {}).get("game")}
    threading.Thread(target=work, daemon=True).start()
    return _DS_GAME[pid]["game"]


def detect_emus():
    """Welche Emulatoren laufen gerade (für das Startfenster)? Höchstens alle 2 s neu prüfen."""
    if time.time() - _EMU_CACHE["t"] < 2:
        return _EMU_CACHE["v"]
    out = {"ds": {"running": False}, "3ds": {"running": False}, "gba": {"running": False}}
    try:
        import memreader
        pids = memreader.find_emulator_pids(None)
        out["ds"]["running"] = bool(pids)
        if pids:
            out["ds"]["game"] = _ds_game(pids[0][0])
    except Exception:
        pass
    out["3ds"] = _bg_probe("3ds", _probe_3ds)
    out["gba"] = _bg_probe("gba", _probe_gba)
    _EMU_CACHE.update(t=time.time(), v=out)
    return out


def rombib_same(a, b):
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _numbers():
    """Run-Nummern vergeben (wie /api/state), damit der ROM-Schlüssel stimmt."""
    s = STATE["session"]
    try:
        if s and s.store:
            with s.store.lock:
                runs.ensure_numbers(sl.DATA_DIR, s.store.run.s)
        else:
            runs.ensure_numbers(sl.DATA_DIR, None, runs.run_path(sl.DATA_DIR, sl.load_settings()))
    except Exception:
        pass


def _rom_key(game, mode, run_summary):
    """Schlüssel, unter dem die ROM des Runs gemerkt wird. Noch nicht angelegter Run: nächste freie Nummer."""
    import emulatoren
    nr = (run_summary or {}).get("nr")
    if mode == "join":
        s = STATE["session"]
        nr = getattr(s, "host_run_nr", None)           # Runs zählt der Host – seine Nummer gilt
        if not nr:                                     # noch nicht verbunden: zuletzt beim Host gesehene Nummer
            c = sl.load_settings()
            nr = (c.get("host_runs_nr") or {}).get(f"{(c.get('host') or '').strip()}|{game}") or 0
        if nr and not emulatoren.get_rom(emulatoren.rom_key(game, mode, nr)) and \
                emulatoren.get_rom(emulatoren.rom_key(game, mode, 0)):
            emulatoren.set_rom(emulatoren.rom_key(game, mode, nr), emulatoren.get_rom(emulatoren.rom_key(game, mode, 0)))
            emulatoren.set_rom(emulatoren.rom_key(game, mode, 0), "")
    elif not nr:
        try:
            nr = 1 + max([x.get("nr") or 0 for x in runs.list_archived(sl.DATA_DIR, game)] or [0])
        except Exception:
            nr = 0
    return emulatoren.rom_key(game, mode, nr)


class _Deferred(Exception):
    """Start ohne Emulator: die ROM wird erst randomisiert (switch_rom startet ihn danach)."""


PURGE = []          # Game-Over-Runs, die nach dem Laden der neuen ROM in den Papierkorb sollen


def note_purge(old_state, fn):
    """Einstellung „Game-Over-Runs löschen“: den eben archivierten Run vormerken."""
    if not sl.load_settings().get("del_gameover") or not fn or not old_state or not old_state.get("gameover"):
        return
    PURGE.append({"file": fn, "nr": old_state.get("nr"), "game": old_state.get("game"),
                  "mode": "solo" if old_state.get("solo") else "host"})


def purge_pending():
    import emulatoren
    import rombib
    while PURGE:
        q = PURGE.pop(0)
        gone = []
        try:
            for d in runs._archive_dirs(sl.DATA_DIR, q["game"]):
                p = os.path.join(d, os.path.basename(q["file"]))
                if os.path.isfile(p):
                    rombib._to_trash([p])
                    gone.append("Tracker-Daten")
            if q.get("nr") and q.get("game"):
                key = emulatoren.rom_key(q["game"], q["mode"], q["nr"])
                rom = emulatoren.get_rom(key)
                others = [k for k, v in (emulatoren.load().get("roms") or {}).items()
                          if k != key and rombib_same(v, rom)]
                if rom and not others:
                    err = rombib.delete_rom(rom)
                    if err:
                        log(f"ROM von Run {q['nr']} nicht gelöscht: {err}")
                    else:
                        gone.append(os.path.basename(rom))
                if emulatoren.CON_OF.get(q["game"]) == "3ds":
                    slot = emulatoren.save_slot(q["game"], q["nr"])
                    for d in (slot, slot + "_vorher"):
                        if os.path.isdir(d):
                            rombib._to_trash([d])
                            if "3DS-Spielstand" not in gone:
                                gone.append("3DS-Spielstand")
            if gone:
                log(f"Game-Over-Run {q.get('nr') or '?'} in den Papierkorb: {', '.join(gone)}.")
        except Exception as e:
            log(f"Game-Over-Run {q.get('nr') or '?'} löschen ging nicht: {e}")


def switch_rom(rom="", auto_randomize=False, existing_only=False):
    res = _switch_rom(rom, auto_randomize, existing_only)
    s = STATE["session"]
    if s and not res.get("randomize"):
        if s.store is not None:
            s.store.switching = False
        elif s.mode == "join" and res.get("ok") and getattr(s, "_host_run", None):
            s.set_rom_run(s._host_run)       # Host weiß jetzt: meine ROM passt zum neuen Run
    if not res.get("randomize"):
        threading.Thread(target=lambda: (time.sleep(3), purge_pending()), daemon=True).start()
    s = STATE["session"]
    if s and s.watcher and not res.get("randomize"):
        s.watcher.release()              # neu verbinden – jetzt mit der neuen ROM
    return res


def _switch_rom(rom="", auto_randomize=False, existing_only=False):
    """Nach „Neuer Run“: ROM für den neuen Run bestimmen (gemerkt → nächste freie → randomisieren) und im
    laufenden Emulator laden. Ohne freie ROM: {"randomize": True} – oder beim Mitspieler gleich eine erzeugen."""
    import emulatoren
    import rombib
    s = STATE["session"]
    if not s:
        return {"error": "Der Tracker läuft nicht."}
    cfg = sl.load_settings()
    if not cfg.get("launch_emu", True):
        return {"ok": True, "info": "Emulator-Start ist ausgeschaltet."}
    game, mode = s.cfg.get("game"), s.mode
    _numbers()
    r = runs.summary(s.store.run.s) if s.store else None
    key = _rom_key(game, mode, r)
    try:
        nr = int(key.rsplit("|", 1)[1]) or None
    except Exception:
        nr = None
    if not rom:
        ch = rombib.choices(game, key)
        if existing_only and not ch["current"]:
            return {"error": f"Für Run {nr or '?'} ist keine ROM gemerkt – im Startfenster eine wählen."}
        rom = ch["current"] or ch["next_free"]
    if not rom and auto_randomize:
        import randomizer
        err = randomizer.generate(game, 1)
        if err:
            return {"error": err}
        t0 = time.time()
        while time.time() - t0 < 600:
            g = randomizer.GEN.get(game) or {}
            if g.get("outputs"):
                rom = g["outputs"][0]
                break
            if not g.get("busy"):
                return {"error": g.get("error") or "Randomisieren ging nicht."}
            time.sleep(1)
    if not rom:
        return {"randomize": True, "game": game}
    fresh = not rombib_same(emulatoren.get_rom(key), rom)
    emulatoren.set_rom(key, rom)
    if not fresh and rombib_same(emulatoren.LAST_ROM.get(game), rom) and \
            not emulatoren.save_needs_change(game, nr, False):
        return {"ok": True, "rom": rom, "info": "Die ROM dieses Runs läuft schon."}
    ok, info = emulatoren.swap_rom(game, rom, new_run=fresh, run_nr=nr)
    if not ok:
        log(f"Emulator: {info}")
        return {"error": info}
    log(f"Run {nr or '?'}: {os.path.basename(rom)} geladen." + (f" {info}" if info else ""))
    return {"ok": True, "rom": rom, "info": info}


# ------------------------------------------------------------ „Neuer Run“ mit Bereit-Check
PREP = {}      # eigene Vorbereitung: id, nr, key, state (busy/choice/ready/error), msg


def _prep_report(ok, err=""):
    s = STATE["session"]
    p = dict(PREP)
    if not s or not p.get("id"):
        return
    me = (s.cfg.get("name") or "").strip()
    if s.store is not None:
        s.store.mark_ready(me, p["id"], ok, err)
        return
    try:
        import urllib.request
        data = json.dumps({"code": s.cfg.get("code", ""), "me": me, "id": p["id"], "ok": ok, "err": err}).encode()
        url = f"http://{(s.cfg.get('host') or '').strip()}:{s.port}/api/run_ready"
        urllib.request.urlopen(urllib.request.Request(url, data, {"Content-Type": "application/json"}), timeout=5)
    except Exception as e:
        log(f"Bereit-Meldung an den Host ging nicht: {e}")


def _prep_swap(rom):
    import emulatoren
    s = STATE["session"]
    if not s or not PREP.get("id"):
        return
    game, nr, key = s.cfg.get("game"), PREP["nr"], PREP["key"]
    PREP.update(state="busy", msg=f"Lade {os.path.basename(rom)} …")
    emulatoren.set_rom(key, rom)
    ok, info = emulatoren.swap_rom(game, rom, new_run=True, run_nr=nr)
    if not PREP.get("id"):
        return                                   # inzwischen abgebrochen
    if ok:
        PREP.update(state="ready", msg=f"{os.path.basename(rom)} läuft")
        log(f"Neuer Run {nr}: {os.path.basename(rom)} geladen – bereit.")
        if s.mode == "join":
            s.prepared_nr = nr
        _prep_report(True)
    else:
        PREP.update(state="error", msg=info or "Laden ging nicht.")
        log(f"Neuer Run {nr}: {info}")
        _prep_report(False, info)


PREFER_ROM = {}   # im Startfenster für den neuen Run gewählte ROM (game -> Pfad)


def next_run_nr(cur_summary):
    nrs = [(cur_summary or {}).get("nr") or 0]
    try:
        nrs += [x.get("nr") or 0 for x in runs.list_archived(sl.DATA_DIR)]
    except Exception:
        pass
    return max(nrs) + 1


def emulatoren_key(game, mode, nr):
    import emulatoren
    return emulatoren.rom_key(game, mode, nr)


def prepare_new(pend):
    """„Neuer Run“ wurde gedrückt: eigene neue ROM laden (gemerkt → nächste freie → Auswahl), dann bereit melden."""
    import emulatoren
    import rombib
    s = STATE["session"]
    if not s:
        return
    game, nr = s.cfg.get("game"), pend.get("nr")
    key = emulatoren.rom_key(game, s.mode, nr)
    PREP.clear()
    PREP.update(id=pend.get("id"), nr=nr, key=key, state="busy", msg="Suche ROM …")
    if s.watcher:
        s.watcher.hold()
    if not sl.load_settings().get("launch_emu", True):
        PREP.update(state="ready", msg="Emulator-Start ist aus – neue ROM bitte selbst laden.")
        if s.mode == "join":
            s.prepared_nr = nr
        return _prep_report(True)
    if pend.get("restart"):
        # 2 vs 2, Team-Neustart: gleicher Run, aber neue ROM – die alte bleibt reserviert (nicht wieder „frei“)
        old = emulatoren.get_rom(key)
        PREP["old_rom"] = old
        if old:
            emulatoren.set_rom(emulatoren.rom_key(game, s.mode, f"{nr}_alt{pend['restart']}"), old)
        ch = rombib.choices(game, key)
        rom = ch["next_free"]
    else:
        ch = rombib.choices(game, key)
        pref = PREFER_ROM.pop(game, "")
        rom = (pref if pref and os.path.isfile(pref) else "") or ch["current"] or ch["next_free"]
    if not rom:
        PREP.update(state="choice", msg="Keine freie ROM im Vorrat.")
        log(f"Neuer Run {nr}: keine freie ROM – bitte randomisieren oder eine Datei wählen.")
        return
    _prep_swap(rom)


def prep_choice(act, path=""):
    s = STATE["session"]
    if not s or not PREP.get("id"):
        return {"error": "Kein neuer Run in Vorbereitung."}
    game = s.cfg.get("game")
    if PREP.get("state") not in ("choice", "error"):
        return {"error": "Gerade nichts zu wählen."}
    if act == "retry":
        threading.Thread(target=prepare_new, args=({"id": PREP["id"], "nr": PREP["nr"]},), daemon=True).start()
    elif act == "pick":
        if not path or not os.path.isfile(path):
            return {"error": "Keine Datei gewählt."}
        threading.Thread(target=_prep_swap, args=(path,), daemon=True).start()
    elif act == "rand":
        def go():
            import randomizer
            PREP.update(state="busy", msg="Randomisiere ROM …")
            err = randomizer.generate(game, 1)
            if err:
                PREP.update(state="choice", msg=err)
                return
            t0 = time.time()
            while time.time() - t0 < 900 and PREP.get("id"):
                g = randomizer.GEN.get(game) or {}
                if g.get("outputs"):
                    return _prep_swap(g["outputs"][0])
                if not g.get("busy"):
                    PREP.update(state="choice", msg=g.get("error") or "Randomisieren ging nicht.")
                    return
                PREP["msg"] = f"Randomisiere ROM … {int(100 * (g.get('done') or 0) / (g.get('total') or 1))} %"
                time.sleep(1)
        threading.Thread(target=go, daemon=True).start()
    return {"ok": True}


def cancel_prep():
    """Neuer Run abgebrochen: zurück zu ROM + Spielstand des bisherigen Runs."""
    had = bool(PREP.get("id"))
    old = PREP.get("old_rom")
    if old and PREP.get("key"):
        try:
            import emulatoren
            emulatoren.set_rom(PREP["key"], old)      # Team-Neustart abgebrochen: alte ROM gehört wieder zum Run
        except Exception:
            pass
    PREP.clear()
    s = STATE["session"]
    if s and s.mode == "join":
        s.prepared_nr = None
    if had:
        res = switch_rom(existing_only=True)
        if res.get("error"):
            log(f"Zurück zum bisherigen Run: {res['error']}")
    elif s and s.watcher:
        s.watcher.release()


def _joiner_new_run(game):
    """Mitspieler: der Host hat einen neuen Run gestartet -> eigene neue ROM laden (ohne Vorrat: eine erzeugen)."""
    time.sleep(0.5)
    s = STATE["session"]
    if s and getattr(s, "starting", False):
        return                     # das Startfenster lädt gerade ohnehin ROM + Spielstand des aktuellen Host-Runs
    res = switch_rom(auto_randomize=True)
    if res.get("error"):
        log(f"Neue ROM für den neuen Run: {res['error']}")


# ------------------------------------------------------------ Freundesliste (Hamachi)
FR = None
_RUNS_CACHE = {"t": 0, "v": []}


def host_runs():
    """Soul-Link-Runs, die auf diesem PC liegen (aktuelle + alte, ohne Game Over) – für „Run 4 mit dir“."""
    if time.time() - _RUNS_CACHE["t"] < 15:
        return _RUNS_CACHE["v"]
    out = []
    try:
        _numbers()
    except Exception:
        pass
    cfg = sl.load_settings()
    s = STATE["session"]
    for g in sl.GAMEDATAS:
        try:
            if s and s.store and s.mode == "host" and s.cfg.get("game") == g:
                r = runs.summary(s.store.run.s)
            else:
                rp = runs.run_path(sl.DATA_DIR, dict(cfg, mode="host", game=g))
                if not os.path.exists(rp):
                    continue
                runs.ensure_numbers(sl.DATA_DIR, None, rp)
                r = runs.current(sl.DATA_DIR, dict(cfg, mode="host", game=g))
        except Exception:
            r = None
        if r and r.get("created") and r.get("players") and not r.get("gameover") and not r.get("done"):
            out.append({"nr": r.get("nr"), "game": g, "players": r["players"], "cur": True, "created": r.get("created"),
                        "last": r.get("last"), "orden": r.get("orden"), "tote": r.get("tote")})
    try:
        for r in runs.list_archived(sl.DATA_DIR):
            if r.get("solo") or r.get("gameover") or r.get("done") or not r.get("players"):
                continue
            g = next((k for k, t in runs.TITLES.items() if t == r.get("game")), None)
            if g:
                out.append({"nr": r.get("nr"), "game": g, "players": r["players"], "cur": False,
                            "file": r["file"], "created": r.get("created"), "last": r.get("last"),
                            "orden": r.get("orden"), "tote": r.get("tote")})
    except Exception:
        pass
    out.sort(key=lambda r: r.get("created") or 0, reverse=True)
    _RUNS_CACHE.update(t=time.time(), v=out[:15])
    return _RUNS_CACHE["v"]


def presence():
    cfg = sl.load_settings()
    s = STATE["session"]
    p = {"name": (cfg.get("name") or "").strip()[:24], "status": "idle", "runs": host_runs()}
    if s:
        g = s.cfg.get("game")
        p.update(status=s.mode, game=g, title=(sl.GAMEDATAS.get(g) or {}).get("title", ""))
        if s.store is not None:
            with s.store.lock:
                st = s.store.run.s
                players = [x.get("name", "") for x in st.get("players", {}).values()]
                p.update(nr=st.get("nr"), players=players)
            if s.mode == "host":
                p["open"] = len(players) < 2
                p["invite"] = {"game": g, "title": p["title"], "nr": p.get("nr"), "players": players,
                               "code": s.cfg.get("code", ""), "port": s.cfg.get("port") or sl.DEFAULT_PORT}
    return p


def _auto_ask(fid, name):
    """Anfrage eines Freundes: läuft hier schon der passende Host-Run, sofort einladen."""
    s = STATE["session"]
    if not (s and s.mode == "host" and s.store is not None):
        return
    want = ((FR.incoming.get(fid) or {}).get("run") or {}) if FR else {}
    with s.store.lock:
        players = [x.get("name", "").lower() for x in s.store.run.s.get("players", {}).values()]
        if want.get("nr") and (want.get("nr") != s.store.run.s.get("nr") or want.get("game") != s.cfg.get("game")):
            return                       # er will einen anderen Run – das entscheidet der Host im Startfenster
    if name.lower() in players or len(players) < 2:
        FR.answer(fid, True)
        FR.invite(fid)
        log(f"{name} will mitspielen – Einladung geschickt.")


def start_friends():
    global FR
    if FR is None:
        import freunde
        FR = freunde.Freunde(sl.DATA_DIR, presence, local_ips, log).start()
        FR.on_ask = _auto_ask
    return FR


def _fix_launch_pref():
    """Bis 0.8.26 wurde „Emulator mit starten“ ausgeschaltet gespeichert, wenn der Emulator beim Start noch nicht
    gefunden war. Einmalig wieder einschalten."""
    cfg = sl.load_settings()
    if not cfg.get("launch_fix_0827"):
        cfg["launch_fix_0827"] = True
        cfg["launch_emu"] = True
        sl.save_settings(cfg)


def public_settings(cfg):
    return {k: cfg.get(k, "") for k in ("mode", "name", "code", "host", "port", "rom_name", "autostart", "values", "game", "launch_emu")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")      # die Tracker-Oberfläche (anderer Port) fragt hier
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass                       # Seite wurde inzwischen geschlossen/neu geladen – egal

    def do_GET(self):
        if self.path.split("?")[0] in ("/", "/index.html"):   # auch /?stop=1 vom Zurück-Knopf
            page = open(os.path.join(sl.HERE, "setup.html"), "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
        elif self.path.startswith("/covers/"):
            # eigene Cover-Bilder aus programm2/covers (nur Bilddateien, keine Unterordner)
            from urllib.parse import unquote
            name = os.path.basename(unquote(self.path.split("?")[0][len("/covers/"):]))
            ext = os.path.splitext(name)[1].lower()
            path = os.path.join(sl.HERE, "covers", name)
            types = {".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
            if ext in types and os.path.isfile(path):
                data = open(path, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", types[ext])
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "max-age=300")
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_error(404)
        elif self.path.startswith("/api/covers"):
            d = os.path.join(sl.HERE, "covers")
            self._json(sorted(f for f in (os.listdir(d) if os.path.isdir(d) else [])
                              if os.path.splitext(f)[1].lower() in (".png", ".webp", ".jpg", ".jpeg")))
        elif self.path.startswith("/api/update"):
            import updater
            st = updater.status(sl.HERE)
            body = json.dumps(st, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")       # auch die Tracker-Oberfläche fragt hier
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                pass
        elif self.path.startswith("/api/roms") or self.path.startswith("/api/rom_choices"):
            import rombib
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            cfg = sl.load_settings()
            mode = q.get("mode", [""])[0] or cfg.get("mode") or "solo"
            _numbers()
            if self.path.startswith("/api/roms"):
                cur = {}
                for g in sl.GAMEDATAS:
                    try:
                        r = runs.current(sl.DATA_DIR, dict(cfg, mode=mode, game=g))
                        if r and r.get("nr"):
                            cur[g] = r["nr"]
                    except Exception:
                        pass
                self._json(rombib.library(cur))
            else:
                game = q.get("game", [""])[0]
                if game not in sl.GAMEDATAS:
                    return self._json({"error": "Spiel fehlt"})
                s = STATE["session"]
                r = runs.summary(s.store.run.s) if s and s.store and s.cfg.get("game") == game else \
                    runs.current(sl.DATA_DIR, dict(cfg, mode=mode, game=game))
                if q.get("next", [""])[0]:
                    # „Neuer Run“ im Startfenster: ROM für die NÄCHSTE Run-Nummer, nicht für den laufenden Run
                    nr = next_run_nr(r)
                    key = emulatoren_key(game, mode, nr)
                    ch = dict(rombib.choices(game, key), key=key, nr=nr, next=True)
                    return self._json(ch)
                key = _rom_key(game, mode, r)
                self._json(dict(rombib.choices(game, key), key=key, nr=(r or {}).get("nr")))
        elif self.path.startswith("/api/rnd"):
            import randomizer
            from urllib.parse import urlparse, parse_qs
            game = parse_qs(urlparse(self.path).query).get("game", [""])[0]
            if game not in sl.GAMEDATAS:
                return self._json({"error": "Spiel fehlt"})
            self._json(randomizer.status(game))
        elif self.path.startswith("/api/bonbons"):
            import bonbons
            s = STATE["session"]
            w = s and s.watcher
            game = getattr(w, "game", None) if w else None
            tid = getattr(w, "tid", None) if w else None
            self._json({"supported": game in bonbons.SUPPORTED, "given": bonbons.given(game, tid) if game else False,
                        "connected": bool(w and str(getattr(w, "status", "")).startswith("verbunden"))})
        elif self.path.startswith("/api/emu_status"):
            import emulatoren
            self._json(emulatoren.status())
        elif self.path.startswith("/api/prep"):
            self._json(dict(PREP))
        elif self.path.startswith("/api/friends"):
            v = start_friends().view()
            v["myname"] = (sl.load_settings().get("name") or "").strip()
            v["auto"] = bool(sl.load_settings().get("auto_accept"))
            v["mine"] = host_runs()
            s = STATE["session"]
            v["running"] = s.mode if s else ""
            self._json(v)
        elif self.path.startswith("/api/emus"):
            self._json(detect_emus())
        elif self.path.startswith("/api/state"):
            s = STATE["session"]
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            want = q.get("mode", [""])[0]
            wantg = q.get("game", [""])[0]
            try:
                cfg_now = dict(sl.load_settings(), **({"mode": want} if want else {}), **({"game": wantg} if wantg else {}))
                if s and s.store:
                    with s.store.lock:
                        runs.ensure_numbers(sl.DATA_DIR, s.store.run.s)
                else:
                    runs.ensure_numbers(sl.DATA_DIR, None, runs.run_path(sl.DATA_DIR, cfg_now))
            except Exception:
                pass
            try:
                import emulatoren
                g_now = (s.cfg.get("game") if s else None) or wantg or sl.load_settings().get("game")
                m_now = (s.mode if s else None) or want or sl.load_settings().get("mode")
                r_now = runs.summary(s.store.run.s) if s and s.store else runs.current(
                    sl.DATA_DIR, dict(sl.load_settings(), **({"mode": want} if want else {}),
                                      **({"game": wantg} if wantg else {})))
                rk = _rom_key(g_now, m_now, r_now)
                rom = {"key": rk, "path": emulatoren.get_rom(rk)}
            except Exception:
                rom = {"key": "", "path": ""}
            self._json({
                "rom_file": rom,
                "settings": public_settings(sl.load_settings()),
                "running": bool(s), "mode": s.mode if s else None,
                "ui_url": s.ui_url if s else None,
                "link": s.link if s else "", "link_ok": s.link_ok if s else False,
                "game": s.game if s else "", "game_ok": bool(s and s.game.startswith("verbunden")),
                "run": runs.summary(s.store.run.s) if s and s.store else
                runs.current(sl.DATA_DIR, dict(sl.load_settings(), **({"mode": want} if want else {}),
                                              **({"game": wantg} if wantg else {}))),
                "solo": (s.mode if s else (want or sl.load_settings().get("mode"))) == "solo",
                "runs": runs.list_archived(sl.DATA_DIR, (s.cfg.get("game") if s else None) or wantg
                                           or sl.load_settings().get("game")),
                "error": STATE["error"], "logs": LOGS[-40:], "ips": local_ips(),
            })
        else:
            self._json({"error": "nicht gefunden"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        if self.path.startswith("/api/restart"):
            import updater
            if not updater.status(sl.HERE).get("frozen"):
                return self._json({"error": "Neustart geht nur in der installierten App."})
            updater.restart()
            return self._json({"ok": True})
        try:
            body = json.loads(self.rfile.read(min(n, 100000)) or b"{}")
        except Exception:
            return self._json({"error": "ungültige Anfrage"}, 400)
        if self.path == "/api/open_folder":
            d = {"abzuege": os.path.join(sl.DATA_DIR, "diagnose", "abzuege"),
                 "daten": sl.DATA_DIR}.get(body.get("which"))
            if not d:
                return self._json({"error": "Unbekannter Ordner."})
            os.makedirs(d, exist_ok=True)
            try:
                if os.name == "nt":
                    os.startfile(d)
                else:
                    subprocess.Popen(["xdg-open", d])
            except OSError as e:
                return self._json({"error": f"Ordner ließ sich nicht öffnen: {e}"})
            return self._json({"ok": True, "path": d})
        if self.path == "/api/bonbons":
            s = STATE["session"]
            w = s and s.watcher
            if not w or not str(getattr(w, "status", "")).startswith("verbunden"):
                return self._json({"error": "Das Spiel ist gerade nicht verbunden."})
            req = {"ev": threading.Event(), "res": None, "again": bool(body.get("again"))}
            w.bonbon_req = req
            if not req["ev"].wait(8):
                return self._json({"error": "Keine Antwort vom Spiel – nochmal versuchen."})
            ok, msg = req["res"]
            return self._json({"ok": True, "info": msg} if ok else {"error": msg})
        if self.path == "/api/watch_release":
            st = STATE["session"]
            if st and st.watcher:
                st.watcher.release()
            return self._json({"ok": True})
        if self.path == "/api/run_switch":
            r = switch_rom(str(body.get("rom") or ""))
            return self._json(r)
        if self.path.startswith("/api/lib_"):
            import rombib
            if self.path == "/api/lib_folder_add":
                d = str(body.get("path") or "").strip().strip('"') or rombib.pick_folder()
                if d and not rombib.add_folder(d):
                    return self._json({"error": f"Ordner nicht gefunden: {d}"})
                if d:
                    log(f"ROM-Ordner hinzugefügt: {d}")
                return self._json({"ok": True, "path": d})
            if self.path == "/api/lib_folder_remove":
                rombib.remove_folder(str(body.get("path") or ""))
                return self._json({"ok": True})
            if self.path == "/api/lib_rescan":
                rombib.scan(force=True)
                return self._json({"ok": True})
            if self.path == "/api/lib_delete":
                st = STATE["session"]
                key = None
                if st:
                    try:
                        key = _rom_key(st.cfg.get("game"), st.mode, runs.summary(st.store.run.s) if st.store else None)
                    except Exception:
                        key = None
                err = rombib.delete_rom(str(body.get("path") or ""), key)
                return self._json({"error": err} if err else {"ok": True})
            if self.path == "/api/lib_files":
                return self._json({"files": [os.path.basename(f) for f in rombib.related_files(str(body.get("path") or ""))]})
            if self.path == "/api/lib_original":
                g = body.get("game")
                if g not in sl.GAMEDATAS:
                    return self._json({"error": "Unbekanntes Spiel."})
                rombib.set_original(g, str(body.get("path") or ""))
                return self._json({"ok": True})
            return self._json({"error": "nicht gefunden"}, 404)
        if self.path.startswith("/api/rnd_"):
            import emulatoren
            import randomizer
            game = body.get("game")
            if self.path == "/api/rnd_open":
                err = randomizer.open_gui()
                return self._json({"error": err} if err else {"ok": True})
            if self.path == "/api/rnd_jar":
                p = emulatoren.pick_file("datei", types=("Randomizer ZX (*.bat;*.jar)", "*.bat;*.jar"))
                if p:
                    err = randomizer.set_choice(p)
                    if err:
                        return self._json({"error": err})
                    log(f"Randomizer gewählt: {p}")
                return self._json({"ok": True, "path": p})
            if self.path == "/api/rnd_setdir":
                import rombib
                d = "" if body.get("reset") else rombib.pick_folder()
                if d or body.get("reset"):
                    randomizer.set_settings_dir(d)
                return self._json({"ok": True, "path": d})
            if game not in sl.GAMEDATAS:
                return self._json({"error": "Unbekanntes Spiel."})
            if self.path == "/api/rnd_fromhost":
                host = str(body.get("host") or "").strip()
                if not host:
                    return self._json({"error": "Erst die IP des Hosts eintragen."})
                try:
                    import json as _j, urllib.request as _u
                    data = _j.dumps({"code": str(body.get("code") or ""), "game": game}).encode("utf-8")
                    req = _u.Request(f"http://{host}:{sl.DEFAULT_PORT}/api/rnqs", data, {"Content-Type": "application/json"})
                    resp = _j.loads(_u.urlopen(req, timeout=5).read())
                except Exception:
                    return self._json({"error": "Host nicht erreichbar – der Host muss seinen Run zuerst starten (und Hamachi/VPN muss verbunden sein)."})
                if not isinstance(resp, dict) or resp.get("error") or not resp.get("data"):
                    return self._json({"error": (resp or {}).get("error") or "Der Host hat für dieses Spiel noch keine Randomizer-Einstellungen geladen."})
                if resp.get("game") != game:
                    return self._json({"error": "Der Host spielt gerade ein anderes Spiel."})
                randomizer.import_from_host(resp)
                return self._json({"ok": True})
            if self.path == "/api/rnd_rnqs":
                p = emulatoren.pick_file("datei", types=("Randomizer-Einstellungen (*.rnqs)", "*.rnqs"),
                                         start=randomizer.settings_dir() or None)
                if not p:
                    return self._json({"ok": True})
                try:
                    randomizer.load_rnqs_file(game, p)
                except Exception as e:
                    return self._json({"error": f"Einstellungen nicht geladen: {e}"})
                log(f"Randomizer-Einstellungen für {sl.GAMEDATAS[game]['title']}: {os.path.basename(p)}")
                return self._json({"ok": True})
            if self.path == "/api/rnd_gen":
                err = randomizer.generate(game, body.get("n") or 1, body.get("prefix"))
                return self._json({"error": err} if err else {"ok": True})
            if self.path == "/api/rnd_stop":
                randomizer.stop(game)
                return self._json({"ok": True})
            return self._json({"error": "nicht gefunden"}, 404)
        if self.path.startswith("/api/emu_"):
            import emulatoren
            con = body.get("con")
            if self.path == "/api/emu_pick":
                if con not in emulatoren.EMUS:
                    return self._json({"error": "Unbekannte Konsole."})
                p = emulatoren.pick_file("emu", con)
                if p:
                    emulatoren.set_path(con, p)
                    log(f"{emulatoren.EMUS[con]['name']}: Pfad gesetzt ({p}).")
                return self._json({"ok": True, "path": p})
            if self.path == "/api/emu_path":
                p = str(body.get("path") or "").strip().strip('"')
                if con not in emulatoren.EMUS:
                    return self._json({"error": "Unbekannte Konsole."})
                if p and not os.path.isfile(p):
                    return self._json({"error": f"Datei nicht gefunden: {p}"})
                emulatoren.set_path(con, p)
                return self._json({"ok": True})
            if self.path == "/api/emu_download":
                err = emulatoren.download(con)
                return self._json({"error": err} if err else {"ok": True})
            if self.path == "/api/emu_rescan":
                return self._json(emulatoren.status(force=True))
            if self.path == "/api/emu_rom_pick":
                p = emulatoren.pick_file("rom", emulatoren.CON_OF.get(body.get("game")))
                if p and body.get("key"):
                    emulatoren.set_rom(body["key"], p)
                return self._json({"ok": True, "path": p})
            if self.path == "/api/emu_rom_set":
                p = str(body.get("path") or "").strip().strip('"')
                if p and not os.path.isfile(p):
                    return self._json({"error": f"ROM nicht gefunden: {p}"})
                if body.get("key"):
                    emulatoren.set_rom(body["key"], p)
                return self._json({"ok": True})
            if self.path == "/api/emu_launch":
                ok, msg = emulatoren.launch(body.get("game"), str(body.get("rom") or ""))
                return self._json({"ok": ok, "info": msg} if ok else {"error": msg})
            return self._json({"error": "nicht gefunden"}, 404)
        if self.path == "/api/prep":
            return self._json(prep_choice(str(body.get("act") or ""), str(body.get("path") or "")))
        if self.path == "/api/friend":
            f = start_friends()
            fid, act = str(body.get("id", "")), body.get("act")
            if act == "ask":
                return self._json({"ok": f.ask(fid, body.get("run") if isinstance(body.get("run"), dict) else None)})
            if act == "invite":
                f.invite(fid)
                return self._json({"ok": True})
            if act == "answer":
                return self._json({"ok": bool(f.answer(fid, body.get("yes")))})
            if act == "forget":
                f.forget(fid)
                return self._json({"ok": True})
            if act == "players":
                cfg = sl.load_settings()
                cfg["players"] = max(2, min(5, int(body.get("n") or 2)))      # 5 = 2 vs 2
                sl.save_settings(cfg)
                return self._json({"ok": True})
            if act == "auto":
                cfg = sl.load_settings()
                cfg["auto_accept"] = bool(body.get("on"))
                sl.save_settings(cfg)
                return self._json({"ok": True})
            if act == "name":
                cfg = sl.load_settings()
                cfg["name"] = str(body.get("name", "")).strip()[:24]
                sl.save_settings(cfg)
                return self._json({"ok": True})
            return self._json({"error": "unbekannt"})
        if self.path == "/api/start":
            cfg = sl.load_settings()
            cfg["values"] = "original"         # randomisierte Typen/Werte gibt es nicht mehr
            if body.get("game") in sl.GAMEDATAS:
                cfg["game"] = body["game"]
            if cfg.get("game") not in sl.GAMEDATAS:
                return self._json({"error": "Bitte das Spiel auswählen."})
            if "launch_pref" in body:
                cfg["launch_emu"] = bool(body["launch_pref"])     # nur der Haken selbst, nicht „Emulator gefunden?“
            for k in ("mode", "name", "code", "host", "autostart"):
                if k in body:
                    cfg[k] = body[k]
            cfg["port"] = int(body.get("port") or cfg.get("port") or sl.DEFAULT_PORT)
            if cfg.get("mode") not in ("host", "join", "solo"):
                return self._json({"error": "Bitte auswählen: hosten, mitspielen oder allein spielen."})
            if not (cfg.get("name") or "").strip():
                return self._json({"error": "Bitte einen Namen eingeben."})
            rom = str(body.get("rom") or "").strip().strip('"')
            if body.get("launch") and rom and not os.path.isfile(rom):
                return self._json({"error": f"ROM nicht gefunden: {rom}"})
            body["rom"] = rom
            sl.save_settings(cfg)
            err = start_session(cfg)
            if err:
                return self._json({"error": err})
            info = ""
            s = STATE["session"]
            if cfg.get("mode") == "host" and s and s.store is not None and body.get("max_players"):
                n = max(2, min(4, int(body.get("max_players") or 2)))
                with s.store.lock:
                    have = len(s.store.players_now())
                    if not have or n > s.store.run.nmax():
                        s.store.run.s["max_players"] = max(n, have)
                        s.store.save()
                seats = body.get("vs_seats") if isinstance(body.get("vs_seats"), dict) else None
                with s.store.lock:
                    if seats and not s.store.run.s.get("areas"):
                        s.store.run.action({"type": "vs_setup", "seats": seats})
                        s.store.save()
                    elif not seats and s.store.run.s.get("vs") and not s.store.run.s.get("areas"):
                        s.store.run.action({"type": "vs_setup", "off": True})
                        s.store.save()
                s.store.next_max = n             # für einen neuen Run aus dem Startfenster
                s.store.next_vs = seats or False   # False = bewusst kein 2 vs 2
            new_run = bool(body.get("new_run")) and cfg.get("mode") == "host" and s and s.store is not None \
                and bool(s.store.players_now())        # leerer Run: einfach diesen nehmen, kein Bereit-Check nötig
            if new_run:
                # „Neuer Run“ aus dem Startfenster: Tracker läuft erst mit dem bisherigen Run, dann Bereit-Check –
                # jeder lädt seine neue ROM, erst wenn alle bereit sind, wird der neue Run angelegt
                if body.get("launch") and body.get("rom"):
                    PREFER_ROM[cfg["game"]] = str(body["rom"])
                cb = getattr(s.store, "on_new_run", None)
                if cb:
                    cb()
                s.store.start_pending((cfg.get("name") or "Host").strip()[:24], full=True)
                body["launch"] = False
                info = "Neuer Run wird vorbereitet – sobald alle ihre neue ROM geladen haben, geht es los."
            if cfg.get("mode") == "join" and s:
                # erst beim Host nachfragen, welcher Run läuft – dann passende ROM + Spielstand, dann Emulator
                s.starting = True
                for _ in range(60):
                    if getattr(s, "host_run_nr", None):
                        break
                    time.sleep(0.1)
                time.sleep(0.4)
                if getattr(s, "_pend_id", None):
                    log("Beim Host wird gerade ein neuer Run vorbereitet – lade die ROM dafür.")
                    body["launch"] = False
                elif getattr(s, "host_run_nr", None):
                    log(f"Host spielt Run {s.host_run_nr}.")
                else:
                    log("Host hat noch nicht geantwortet – Emulator startet mit der zuletzt bekannten Run-Nummer.")
            if body.get("launch"):
                try:
                    import emulatoren
                    rom = str(body.get("rom") or "")
                    s = STATE["session"]
                    _numbers()
                    try:
                        key = _rom_key(cfg["game"], cfg.get("mode"),
                                       runs.summary(s.store.run.s) if s and s.store else None)
                    except Exception:
                        key = body.get("rom_key")
                    if cfg.get("mode") == "join" and body.get("rc") in ("cur", "free") and key:
                        import rombib
                        kr = emulatoren.get_rom(key)
                        if kr and os.path.isfile(kr):
                            rom = kr                             # dieser Host-Run hat schon eine ROM -> die nehmen
                        elif rom and any(rombib_same(p, rom) and k != key and not k.endswith("|0")
                                         for k, p in (emulatoren.load().get("roms") or {}).items()):
                            # vorgeschlagen war die ROM eines anderen Runs (Host hat inzwischen neu angefangen)
                            rom = rombib.choices(cfg["game"], key).get("next_free") or ""
                            if rom:
                                log(f"Neuer Run beim Host – nehme die freie ROM {os.path.basename(rom)}.")
                            else:
                                log("Neuer Run beim Host – keine freie ROM, es wird randomisiert.")
                                threading.Thread(target=lambda: switch_rom(auto_randomize=True), daemon=True).start()
                                body["launch"] = False
                    fresh_rom = bool(rom and key and not rombib_same(emulatoren.get_rom(key), rom))
                    if rom and key:
                        emulatoren.set_rom(key, rom)
                    try:
                        run_nr = int(str(key).rsplit("|", 1)[1]) or None
                    except Exception:
                        run_nr = None
                    if rom and emulatoren.save_needs_change(cfg["game"], run_nr, fresh_rom):
                        # 3DS: Spielstand hängt an der Spiel-ID → zum Run passenden Spielstand hinlegen
                        if emulatoren._emu_pids("3ds"):
                            for pid in emulatoren._emu_pids("3ds"):
                                emulatoren._kill(pid)
                            time.sleep(1.5)
                        ok_a, where = emulatoren.prepare_3ds_save(cfg["game"], run_nr, fresh_rom)
                        if not ok_a:
                            log(f"3DS-Spielstand ließ sich nicht tauschen: {where}")
                        elif where:
                            log(where)
                    if not body.get("launch"):
                        raise _Deferred()
                    ok, info = emulatoren.launch(cfg["game"], rom, force=fresh_rom)
                    log(f"Emulator: {info}" if info else f"Emulator gestartet: {os.path.basename(rom) or 'ohne ROM'}")
                    if ok and cfg.get("mode") == "join" and s and getattr(s, "_host_run", None) and run_nr:
                        s.set_rom_run(s._host_run)               # geladene ROM gehört zum aktuellen Host-Run
                except _Deferred:
                    info = "Neue ROM wird randomisiert – der Emulator startet danach."
                except Exception as e:
                    info = f"Emulator konnte nicht gestartet werden: {e}"
                    log(info)
            if s is not None:
                s.starting = False
            if PURGE:
                threading.Thread(target=lambda: (time.sleep(5), purge_pending()), daemon=True).start()
            return self._json({"ok": True, "info": info})
        if self.path in ("/api/new_run", "/api/restore_run"):
            s = STATE["session"]
            if s and s.mode == "join":
                return self._json({"error": "Den Run verwaltet der Host – bitte bei ihm anlegen."})
            store = s.store if s else None
            cfg = sl.load_settings()
            if s:
                cfg["mode"] = s.mode
                cfg["game"] = s.cfg.get("game") or cfg.get("game")
            else:
                if body.get("mode") in ("host", "join", "solo"):
                    cfg["mode"] = body["mode"]
                if body.get("game") in sl.GAMEDATAS:
                    cfg["game"] = body["game"]
            try:
                if self.path == "/api/new_run":
                    if store is not None:
                        with store.lock:
                            old_state = store.run.s
                    else:
                        old_state = runs.load(runs.run_path(sl.DATA_DIR, cfg))
                    fn = runs.new_run(sl.DATA_DIR, cfg, store)
                    _RUNS_CACHE["t"] = 0
                    note_purge(old_state, fn)
                    log("Neuer Run gestartet." + (f" Alter Run archiviert als {fn}." if fn else ""))
                else:
                    fn = runs.restore(sl.DATA_DIR, cfg, str(body.get("file", "")), store)
                    _RUNS_CACHE["t"] = 0
                    log(f"Run wiederhergestellt: {fn}")
            except Exception as e:
                return self._json({"error": f"Ging nicht: {e}"})
            return self._json({"ok": True})
        if self.path == "/api/stop":
            s = STATE["session"]
            if s:
                try:
                    s.stop()
                except Exception as e:
                    log(f"Beenden: {e}")
                STATE["session"] = None
            return self._json({"ok": True})
        if self.path == "/api/quit":
            self._json({"ok": True})
            threading.Timer(0.3, lambda: os._exit(0)).start()
            return
        self._json({"error": "nicht gefunden"}, 404)


def serve():
    if getattr(sl, "_MOVED", None):
        log("Ordner aufgeräumt – Runs und Einstellungen liegen jetzt im Ordner „daten“ (nach Spiel sortiert).")
    """Startfenster-Server starten (im Hintergrund). Gibt die Adresse zurück oder None."""
    srv = None
    for port in range(8766, 8776):
        try:
            srv = sl.QuietServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if srv is None:
        return None
    url = f"http://localhost:{srv.server_address[1]}"
    sl.LAUNCHER_URL = url          # damit der Zurück-Knopf der Oberfläche das Startfenster sicher findet
    log(f"Startfenster: {url}")
    cfg = sl.load_settings()
    if cfg.get("autostart") and cfg.get("mode") and cfg.get("name") and cfg.get("game") in sl.GAMEDATAS:
        log("Automatischer Start mit gespeicherten Einstellungen …")
        if not start_session(cfg) and cfg.get("launch_emu"):
            try:
                import emulatoren
                s = STATE["session"]
                r = runs.summary(s.store.run.s) if s and s.store else runs.current(sl.DATA_DIR, cfg)
                rom = emulatoren.get_rom(_rom_key(cfg["game"], cfg.get("mode"), r))
                ok, info = emulatoren.launch(cfg["game"], rom)
                if info:
                    log(f"Emulator: {info}")
            except Exception as e:
                log(f"Emulator konnte nicht gestartet werden: {e}")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        _fix_launch_pref()
    except Exception:
        pass
    try:
        start_friends()
    except Exception as e:
        log(f"Freundesliste aus: {e}")
    try:
        import emulatoren
        threading.Thread(target=emulatoren.status, daemon=True).start()   # Emulatoren schon mal suchen
    except Exception:
        pass
    return url


def open_webview(url):
    """Eigenes Fenster mit pywebview. True, wenn es lief (und jetzt geschlossen wurde)."""
    try:
        import webview      # Windows: Edge WebView2
        webview.create_window("SoulLink Tracker", url, width=1320, height=860, min_size=(900, 600),
                              background_color="#0b0d14")
        webview.start()     # blockiert, bis das Fenster zu ist
        return True
    except Exception as e:
        log(f"Eigenes Fenster (pywebview) nicht verfügbar ({e.__class__.__name__}) – nehme Edge-App-Fenster.")
        return False


def open_app_window(url):
    """Edge/Chrome im App-Modus: eigenes Fenster ohne Adressleiste. True, wenn es lief und geschlossen wurde."""
    import shutil
    import subprocess
    cands = []
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            cands += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                      os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    cands += [shutil.which("msedge") or "", shutil.which("chrome") or "", shutil.which("google-chrome") or ""]
    exe = next((c for c in cands if c and os.path.isfile(c)), None)
    if not exe:
        return False
    prof = os.path.join(sl.DATA_DIR, ".tracker_fenster")
    try:
        log("Öffne Tracker-Fenster …")
        t0 = time.time()
        subprocess.run([exe, f"--app={url}", f"--user-data-dir={prof}", "--window-size=1320,860",
                        "--no-first-run", "--no-default-browser-check", "--disable-features=Translate"])
        return time.time() - t0 > 5      # sofort beendet = hat nicht geklappt
    except Exception as e:
        log(f"App-Fenster ging nicht ({e}) – öffne im Browser.")
        return False


def run():
    url = serve()
    if url is None:
        print("Kein freier Port für das Startfenster gefunden.")
        return
    window = "--browser" not in sys.argv and "--kein-browser" not in sys.argv
    if window and open_webview(url):
        os._exit(0)
    if window and open_app_window(url):
        os._exit(0)
    if "--kein-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    print("Dieses Fenster offen lassen, solange ihr spielt. Schließen beendet den Tracker.")
    while True:
        time.sleep(3600)
