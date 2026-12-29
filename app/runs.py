"""Runs verwalten: aktuellen Run archivieren, neuen anfangen, alten wiederherstellen."""
import json
import os
import re
import shutil
import time

import rules

TITLES = {"platin": "Platin", "b2": "Schwarz 2", "x": "X", "y": "Y", "or": "Omega Rubin", "as": "Alpha Saphir", "us": "Ultra Sonne", "um": "Ultra Mond", "e": "Smaragd", "fr": "Feuerrot", "lg": "Blattgrün", "hg": "HeartGold", "ss": "SoulSilver"}


FOLDER_OTHER = "Sonstige"


def game_dir(data_dir, game):
    """Ordner eines Spiels: daten/Platin, daten/Schwarz 2, daten/X, daten/Y (sonst daten/Sonstige)."""
    d = os.path.join(data_dir, TITLES.get(game, FOLDER_OTHER))
    os.makedirs(d, exist_ok=True)
    return d


def run_path(data_dir, cfg):
    if cfg.get("run"):
        return cfg["run"]
    return os.path.join(game_dir(data_dir, cfg.get("game") or "platin"),
                        "solo.json" if cfg.get("mode") == "solo" else "soullink.json")


def migrate(data_dir):
    """Früher: Dateien umbenennen. Heute erledigt organize() beim Start alles."""
    return None


def archive_dir(data_dir, game=None):
    d = os.path.join(game_dir(data_dir, game or "platin"), "alte_runs")
    os.makedirs(d, exist_ok=True)
    return d


def _archive_dirs(data_dir, game=None):
    """Alle Archiv-Ordner (oder nur die eines Spiels + Sonstige)."""
    out = []
    names = [TITLES[game], FOLDER_OTHER] if game in TITLES else \
        (sorted(os.listdir(data_dir)) if os.path.isdir(data_dir) else [])
    for n in names:
        d = os.path.join(data_dir, n, "alte_runs")
        if os.path.isdir(d):
            out.append(d)
    return out


def _unique(path):
    base, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(path):
        path = f"{base}_{i}{ext}"
        i += 1
    return path


def organize(app_dir, data_dir):
    """Einmaliger Umzug in die neue Ordnerstruktur:
    daten/<Spiel>/soullink.json, solo.json, alte_runs/ und daten/einstellungen.json.
    Räumt außerdem die Reste vom EXE-Bauen weg. Wirft nie."""
    try:
        os.makedirs(data_dir, exist_ok=True)
    except OSError:
        return []
    moved = []

    def mv(src, dst):
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(src, _unique(dst))
            moved.append(os.path.basename(src))
        except OSError:
            pass

    # Einstellungen
    old_set = os.path.join(app_dir, "soullink_einstellungen.json")
    new_set = os.path.join(data_dir, "einstellungen.json")
    if os.path.exists(old_set) and not os.path.exists(new_set):
        mv(old_set, new_set)
    # ROM-Daten
    for fn in ("soullink_rom.json", "soullink_typen.json", "soullink_basiswerte.json"):
        src = os.path.join(app_dir, fn)
        if os.path.exists(src) and not os.path.exists(os.path.join(data_dir, fn)):
            mv(src, os.path.join(data_dir, fn))
    try:
        st = json.load(open(new_set, encoding="utf-8"))
        tf = st.get("types_file")
        if tf and not os.path.exists(tf) and os.path.exists(os.path.join(data_dir, os.path.basename(tf))):
            st["types_file"] = os.path.join(data_dir, os.path.basename(tf))
            json.dump(st, open(new_set, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception:
        pass
    # Laufende Runs
    try:
        names = os.listdir(app_dir)
    except OSError:
        names = []
    for fn in names:
        m = re.fullmatch(r"(soullink_run|nuzlocke_solo)(?:_(b2|x|y))?\.json", fn)
        if not m:
            continue
        src = os.path.join(app_dir, fn)
        st = load(src) or {}
        game = st.get("game") or m.group(2) or "platin"
        dst = run_path(data_dir, {"game": game, "mode": "solo" if m.group(1) == "nuzlocke_solo" else "host"})
        if os.path.exists(dst):
            dst = os.path.join(archive_dir(data_dir, game), fn)
        mv(src, dst)
    # Alte Runs
    old_arch = os.path.join(app_dir, "alte_runs")
    if os.path.isdir(old_arch):
        for fn in os.listdir(old_arch):
            src = os.path.join(old_arch, fn)
            if fn.endswith(".json") and os.path.isfile(src):
                st = load(src) or {}
                d = archive_dir(data_dir, st.get("game")) if st.get("game") in TITLES else \
                    os.path.join(game_dir(data_dir, None), "alte_runs")
                mv(src, os.path.join(d, fn))
        try:
            os.rmdir(old_arch)
        except OSError:
            pass
    # Fenster-Profil
    src = os.path.join(app_dir, ".tracker_fenster")
    if os.path.isdir(src) and not os.path.exists(os.path.join(data_dir, ".tracker_fenster")):
        mv(src, os.path.join(data_dir, ".tracker_fenster"))
    # Reste vom EXE-Bauen (nicht in einem Git-Ordner, nicht neben Tracker 1)
    if not os.path.isdir(os.path.join(app_dir, ".git")):
        for d in ("build", "dist"):
            p = os.path.join(app_dir, d)
            if os.path.isdir(p) and any("SoulLink-Tracker-2" in x for x in os.listdir(p)):
                shutil.rmtree(p, ignore_errors=True)
                moved.append(d)
        spec = os.path.join(app_dir, "SoulLink-Tracker-2.spec")
        if os.path.exists(spec):
            try:
                os.remove(spec)
                moved.append("SoulLink-Tracker-2.spec")
            except OSError:
                pass
        bau = os.path.join(app_dir, "programm2", "bauen")
        tracker1 = os.path.exists(os.path.join(app_dir, "EXE bauen.bat")) or os.path.isdir(os.path.join(app_dir, "programm"))
        for fn in ("EXE 2 bauen.bat", "start2.py", "SoulLink.ico"):
            if fn == "SoulLink.ico" and tracker1:
                continue
            p = os.path.join(app_dir, fn)
            if os.path.exists(p) and os.path.exists(os.path.join(bau, fn)):
                try:
                    os.remove(p)
                    moved.append(fn)
                except OSError:
                    pass
        p = os.path.join(app_dir, "Tracker 2 starten (ohne EXE).bat")
        if os.path.exists(p) and os.path.exists(os.path.join(app_dir, "programm2", "Tracker 2 starten (ohne EXE).bat")):
            try:
                os.remove(p)
                moved.append(os.path.basename(p))
            except OSError:
                pass
    return moved


def summary(state):
    areas = state.get("areas", {}).values()
    ks = [k for k in ("p1", "p2", "p3", "p4") if k in state.get("players", {})] or ["p1", "p2"]
    if len(ks) < 2:
        ks = ["p1", "p2"]
    paare = sum(1 for a in areas if all(a.get(k) and a[k].get("result") == "gefangen" for k in ks))
    tote = sum(1 for a in areas if any(a.get(k) and a[k].get("dead") for k in ("p1", "p2", "p3", "p4")))
    names = [p.get("name", "?") for p in state.get("players", {}).values()]
    last = max([state.get("created") or 0] + [l.get("t", 0) for l in state.get("log", [])[-1:]])
    if state.get("solo"):
        paare = sum(1 for a in areas if a.get("p1") and a["p1"].get("result") == "gefangen")
    return {"game": TITLES.get(state.get("game"), "Spiel noch offen"), "players": names, "paare": paare, "tote": tote,
            "solo": bool(state.get("solo")),
            "gebiete": len(state.get("areas", {})), "created": state.get("created"), "last": last,
            "gameover": bool(state.get("gameover")), "nr": state.get("nr"), "done": bool(state.get("done")),
            "orden": max([p.get("badges") or 0 for p in state.get("players", {}).values()] or [0])}


def load(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return None


def current(app_dir, cfg):
    st = load(run_path(app_dir, cfg))
    return summary(st) if st else None


def ensure_numbers(app_dir, cur_state=None, cur_path=None):
    """Jeder Run bekommt eine feste Nummer (Run 1, Run 2 …): ältere zuerst, neue Runs die nächste freie."""
    items = []
    for d in _archive_dirs(app_dir):
        for fn in os.listdir(d):
            if fn.endswith(".json"):
                st = load(os.path.join(d, fn))
                if st is not None:
                    items.append((st, os.path.join(d, fn)))
    if cur_state is not None:
        items.append((cur_state, None))            # läuft gerade: wird vom Tracker selbst gespeichert
    elif cur_path and os.path.exists(cur_path):
        st = load(cur_path)
        if st is not None:
            items.append((st, cur_path))
    missing = [x for x in items if not x[0].get("nr")]
    if not missing:
        return
    nxt = max([x[0].get("nr") or 0 for x in items] + [0]) + 1
    for st, path in sorted(missing, key=lambda x: x[0].get("created") or 0):
        st["nr"] = nxt
        nxt += 1
        if path:
            try:
                json.dump(st, open(path, "w", encoding="utf-8"), ensure_ascii=False)
            except OSError:
                pass


def list_archived(app_dir, game=None):
    out = []
    for d in _archive_dirs(app_dir, game):
        for fn in os.listdir(d):
            if fn.endswith(".json"):
                st = load(os.path.join(d, fn))
                if st and (game is None or st.get("game") in (None, game)):
                    out.append({"file": fn, **summary(st)})
    out.sort(key=lambda r: (r.get("nr") or 0, r.get("created") or 0), reverse=True)
    return out


def _archive(app_dir, cfg, state=None):
    """Aktuellen Run ins Archiv verschieben (Name mit Datum, Spiel und Spielern)."""
    src = run_path(app_dir, cfg)
    if state is None:
        state = load(src)
    if not state or not (state.get("areas") or state.get("players")):
        if os.path.exists(src):
            os.remove(src)
        return None
    sm = summary(state)
    tag = "_".join([time.strftime("%Y-%m-%d_%H-%M"), "Solo" if sm["solo"] else "SoulLink",
                    sm["game"].replace(" ", "")] + sm["players"])
    fn = re.sub(r"[^\w\-]+", "-", tag)[:80] + ".json"
    dst = _unique(os.path.join(archive_dir(app_dir, state.get("game") or cfg.get("game")), fn))
    json.dump(state, open(dst, "w", encoding="utf-8"), ensure_ascii=False)
    if os.path.exists(src):
        os.remove(src)
    return os.path.basename(dst)


def new_run(app_dir, cfg, store=None):
    """Aktuellen Run archivieren und leer neu anfangen. Mit store: live im laufenden Tracker."""
    if store is not None:
        with store.lock:
            old = store.run.s
        name = _archive(app_dir, cfg, old)
        ns = rules.new_state(solo=cfg.get("mode") == "solo")
        if cfg.get("game"):
            ns["game"] = cfg["game"]
        store.replace_state(ns)
        with store.lock:                       # Nummer sofort vergeben – der Mitspieler braucht sie für seine ROM
            try:
                ensure_numbers(app_dir, store.run.s)
            except Exception:
                pass
    else:
        name = _archive(app_dir, cfg)
    return name


def restore(app_dir, cfg, fn, store=None):
    fn = os.path.basename(fn)
    path = next((os.path.join(d, fn) for d in _archive_dirs(app_dir, cfg.get("game"))
                 if os.path.exists(os.path.join(d, fn))), "")
    st = load(path) if path else None
    if st is None:
        raise ValueError("Run nicht gefunden.")
    if st.get("done"):
        raise ValueError("Dieser Run ist geschafft und abgeschlossen – er kann nur noch angesehen werden.")
    if store is not None:
        with store.lock:
            old = store.run.s
        _archive(app_dir, cfg, old)
        os.remove(path)
        store.replace_state(st)
    else:
        _archive(app_dir, cfg)
        shutil.move(path, run_path(app_dir, cfg))
    return fn
