"""Run online teilen: der Host lädt den aktuellen Stand in ein geheimes GitHub-Gist,
die Handy-Seite (vsemooo.github.io/soullink-app) liest ihn von dort. Alte Runs liegen als
run_….json daneben, damit man auf dem Handy zwischen den Runs wählen kann.

- Standardmäßig aus. Einstellungen in daten/online.json (Token bleibt nur auf diesem PC).
- Wichtige Ereignisse (Fang, Tod, Gebiet entschieden, Orden, neuer Run) sofort,
  alles andere (KP, Level …) höchstens alle 30 Sekunden – und nur, wenn sich etwas geändert hat.
- Fehler beim Hochladen stören den Tracker nie, sie landen nur einmal im Protokoll.
"""
import hashlib
import json
import os
import threading
import time
import urllib.request

VIEW_URL = "https://vsemooo.github.io/soullink-app/"
FILE = "soullink.json"
SLOW = 30          # Sekunden zwischen normalen Uploads
FAST = 3           # Mindestabstand auch bei wichtigen Ereignissen
_lock = threading.Lock()
STATUS = {"last": 0, "error": "", "uploads": 0}


def _path(data_dir):
    return os.path.join(data_dir, "online.json")


def load(data_dir):
    try:
        with open(_path(data_dir), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save(data_dir, d):
    os.makedirs(data_dir, exist_ok=True)
    tmp = _path(data_dir) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(tmp, _path(data_dir))


def public(data_dir):
    """Was die Oberfläche sehen darf (ohne Token)."""
    d = load(data_dir)
    gid = d.get("gist") or ""
    return {"enabled": bool(d.get("enabled")), "has_token": bool(d.get("token")), "gist": gid,
            "url": f"{VIEW_URL}#{gid}" if gid else "", "last": STATUS["last"], "error": STATUS["error"],
            "uploads": STATUS["uploads"]}


def _api(method, url, token, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data, method=method, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "User-Agent": "SoulLink-Tracker", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or b"{}")


def check_token(token):
    """Prüft, ob das Token Gists schreiben darf. Gibt (ok, Meldung) zurück."""
    try:
        req = urllib.request.Request("https://api.github.com/user", headers={
            "Authorization": f"Bearer {token}", "User-Agent": "SoulLink-Tracker"})
        with urllib.request.urlopen(req, timeout=15) as r:
            scopes = r.headers.get("X-OAuth-Scopes")
            user = json.loads(r.read()).get("login", "?")
        if scopes is not None and "gist" not in [s.strip() for s in scopes.split(",")]:
            return False, f"Token von {user} gefunden, aber ohne Haken bei „gist“."
        return True, f"Token von {user} ok."
    except urllib.error.HTTPError as e:
        return False, "GitHub kennt dieses Token nicht (abgelaufen oder falsch kopiert?)." if e.code == 401 else f"GitHub-Fehler {e.code}."
    except Exception as e:
        return False, f"GitHub nicht erreichbar ({e})."


def _important(state, runs):
    """Fingerabdruck der wichtigen Dinge – ändert er sich, wird sofort hochgeladen."""
    parts = [runs.get("nr") if isinstance(runs, dict) else None, state.get("gameover") is not None]
    for a in state.get("areas") or []:
        parts.append((a.get("label"), a.get("status")))
        for k in ("p1", "p2", "p3", "p4"):
            e = a.get(k)
            if e:
                parts.append((k, e.get("pid"), e.get("result"), bool(e.get("dead"))))
    for k, p in sorted((state.get("players") or {}).items()):
        cap = p.get("cap") or {}
        parts.append((k, p.get("deaths"), cap.get("badges"), tuple(m.get("pid") for m in p.get("team") or [])))
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def gist_name(path):
    """Dateiname eines alten Runs im Gist (eindeutig, ohne den PC-Pfad zu verraten)."""
    return "run_" + hashlib.sha1(os.path.abspath(path).encode("utf-8")).hexdigest()[:12] + ".json"


def start(data_dir, build, stop_ev, log=print, archived=None, arch_payload=None):
    """build() -> (state, runs_summary, gamedata); archived() -> [(Zusammenfassung, Pfad)] der alten Runs.
    Läuft als Hintergrund-Thread, solange der Tracker läuft. Alte Runs liegen als eigene Dateien im Gist
    und werden nur hochgeladen, wenn sie sich geändert haben (neu archiviert, zurückgeholt, gelöscht)."""
    def loop():
        last_full = last_imp = None
        last_t = 0.0
        warned = ""
        sent = {}           # Gist-Dateiname -> Änderungszeit der hochgeladenen alten Runs
        arch_t = 0.0
        arch = []
        while not stop_ev.wait(2):
            d = load(data_dir)
            if not d.get("enabled") or not d.get("token"):
                continue
            try:
                state, runs, gd = build()
            except Exception:
                continue
            now = time.time()
            if archived and arch_payload and now - arch_t >= 10:          # alte Runs selten nachsehen, die ändern sich kaum
                arch_t = now
                try:
                    arch = archived()
                except Exception:
                    pass
            files_now = {}
            for summ, path in arch:
                try:
                    files_now[gist_name(path)] = (summ, path, os.path.getmtime(path))
                except OSError:
                    pass
            arch_changed = {n: v for n, v in files_now.items() if sent.get(n) != v[2]}
            gone = [n for n in sent if n not in files_now]
            imp = _important(state, runs) + str(sorted(files_now))
            full = hashlib.sha1(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()
            due = (imp != last_imp and now - last_t >= FAST) or (full != last_full and now - last_t >= SLOW) or \
                ((arch_changed or gone) and now - last_t >= FAST)
            if not due:
                continue
            lst = [{**v[0], "gf": n} for n, v in files_now.items()]
            lst.sort(key=lambda r: (r.get("nr") or 0, r.get("created") or 0), reverse=True)
            payload = {"v": 2, "t": int(now), "state": state, "runs": {"manage": False, "archived": lst, "current": runs},
                       "gamedata": gd}
            files = {FILE: {"content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}}
            for n, (summ, path, mt) in arch_changed.items():
                try:
                    files[n] = {"content": json.dumps({"t": int(mt), **arch_payload(path)},
                                                      ensure_ascii=False, separators=(",", ":"))}
                except Exception:
                    pass
            for n in gone:
                if d.get("gist"):
                    files[n] = None                    # im Gist löschen
            body = {"files": files}
            try:
                with _lock:
                    if d.get("gist"):
                        _api("PATCH", f"https://api.github.com/gists/{d['gist']}", d["token"], body)
                    else:
                        body.update(public=False, description="SoulLink – aktueller Run (für die Handy-Ansicht)")
                        r = _api("POST", "https://api.github.com/gists", d["token"], body)
                        d = load(data_dir)
                        d["gist"] = r.get("id", "")
                        save(data_dir, d)
                        log(f"Online-Ansicht angelegt: {VIEW_URL}#{d['gist']}")
                last_full, last_imp, last_t = full, imp, now
                for n in arch_changed:
                    if n in files:
                        sent[n] = arch_changed[n][2]
                for n in gone:
                    sent.pop(n, None)
                STATUS.update(last=int(now), error="", uploads=STATUS["uploads"] + 1)
                warned = ""
            except Exception as e:
                msg = str(e)
                if getattr(e, "code", None) == 404 and d.get("gist"):
                    msg = "Gist nicht gefunden – wird neu angelegt."
                    d = load(data_dir)
                    d["gist"] = ""
                    save(data_dir, d)
                    sent.clear()
                elif getattr(e, "code", None) == 401:
                    msg = "GitHub-Token ungültig oder abgelaufen."
                STATUS["error"] = msg
                if msg != warned:
                    log(f"Online teilen: Hochladen fehlgeschlagen ({msg}). Der Tracker läuft normal weiter.")
                    warned = msg
                last_t = now          # nicht im Sekundentakt erneut versuchen
    threading.Thread(target=loop, daemon=True).start()
