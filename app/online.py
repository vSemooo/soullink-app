"""Run online teilen: der Host lädt den aktuellen Stand in ein geheimes GitHub-Gist,
die Handy-Seite (vsemooo.github.io/soullink-view) liest ihn von dort.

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

VIEW_URL = "https://vsemooo.github.io/soullink-view/"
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
        for k in ("p1", "p2"):
            e = a.get(k)
            if e:
                parts.append((k, e.get("pid"), e.get("result"), bool(e.get("dead"))))
    for k, p in sorted((state.get("players") or {}).items()):
        cap = p.get("cap") or {}
        parts.append((k, p.get("deaths"), cap.get("badges"), tuple(m.get("pid") for m in p.get("team") or [])))
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def start(data_dir, build, stop_ev, log=print):
    """build() -> (state, runs_summary, gamedata). Läuft als Hintergrund-Thread, solange der Tracker läuft."""
    def loop():
        last_full = last_imp = None
        last_t = 0.0
        warned = ""
        while not stop_ev.wait(2):
            d = load(data_dir)
            if not d.get("enabled") or not d.get("token"):
                continue
            try:
                state, runs, gd = build()
            except Exception:
                continue
            imp = _important(state, runs)
            full = hashlib.sha1(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()
            now = time.time()
            due = (imp != last_imp and now - last_t >= FAST) or (full != last_full and now - last_t >= SLOW)
            if not due:
                continue
            payload = {"v": 1, "t": int(now), "state": state, "runs": {"manage": False, "archived": [], "current": runs},
                       "gamedata": gd}
            body = {"files": {FILE: {"content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}}}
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
                STATUS.update(last=int(now), error="", uploads=STATUS["uploads"] + 1)
                warned = ""
            except Exception as e:
                msg = str(e)
                if getattr(e, "code", None) == 404 and d.get("gist"):
                    msg = "Gist nicht gefunden – wird neu angelegt."
                    d = load(data_dir)
                    d["gist"] = ""
                    save(data_dir, d)
                elif getattr(e, "code", None) == 401:
                    msg = "GitHub-Token ungültig oder abgelaufen."
                STATUS["error"] = msg
                if msg != warned:
                    log(f"Online teilen: Hochladen fehlgeschlagen ({msg}). Der Tracker läuft normal weiter.")
                    warned = msg
                last_t = now          # nicht im Sekundentakt erneut versuchen
    threading.Thread(target=loop, daemon=True).start()
