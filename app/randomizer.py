"""Randomizer (Stufe 4): Vorrat randomisierter ROMs mit dem Universal Pokemon Randomizer ZX erzeugen.

- Einstellungen pro Spiel als .rnqs (aus der ZX-Oberfläche gespeichert). Die App legt eine Kopie in
  daten/randomizer/<spiel>.rnqs ab. Beim Mitspieler (Beitreten) kommen die Einstellungen automatisch vom Host –
  gleiche Einstellungen, aber jeder Durchlauf hat seinen eigenen Zufalls-Seed.
- Erzeugt wird aus der Original-ROM der Bibliothek in <erster ROM-Ordner>\\Randomizer\\<Spiel>\\.
  Danach tauchen sie in der Bibliothek als „Frei“ auf.
- Aufruf: java -Xmx4096M -jar PokeRandoZX.jar cli -i <Original> -o <Ziel> -s <.rnqs>
"""
import base64
import glob
import hashlib
import os
import shutil
import subprocess
import threading
import time

import emulatoren as em
import soullink as sl

RND_DIR = os.path.join(sl.DATA_DIR, "randomizer")
GEN = {}            # Spiel -> {"busy", "done", "total", "msg", "error"}
_STOP = {}


def _cfg():
    return em.load().get("randomizer") or {}


def _set(**kw):
    with em._LOCK:
        c = em.load()
        r = c.setdefault("randomizer", {})
        for k, v in kw.items():
            if v is None:
                r.pop(k, None)
            else:
                r[k] = v
        em.save(c)


# ---------------------------------------------------------------- Java und Randomizer finden

def find_java():
    own = _cfg().get("java")
    if own and os.path.isfile(own):
        return own
    names = ["java.exe", "java"] if os.name == "nt" else ["java"]
    jh = os.environ.get("JAVA_HOME")
    if jh:
        for n in names:
            p = os.path.join(jh, "bin", n)
            if os.path.isfile(p):
                return p
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if not base:
            continue
        for pat in ("Java\\*\\bin\\java.exe", "Eclipse Adoptium\\*\\bin\\java.exe", "Microsoft\\jdk*\\bin\\java.exe",
                    "Zulu\\*\\bin\\java.exe", "Amazon Corretto\\*\\bin\\java.exe", "Common Files\\Oracle\\Java\\javapath\\java.exe"):
            hits = sorted(glob.glob(os.path.join(base, pat)), reverse=True)
            if hits:
                return hits[0]
    return ""


_JAR = {"t": 0, "v": ""}


def find_jar():
    own = _cfg().get("jar")
    if own and os.path.isfile(own):
        return own
    if time.time() - _JAR["t"] < 60:
        return _JAR["v"]
    home = os.path.expanduser("~")
    import rombib
    bases = [os.path.join(home, d) for d in ("Downloads", "Desktop", "Documents", os.path.join("OneDrive", "Desktop"))]
    bases += rombib.folders() + [os.path.join(sl.APP_DIR, "randomizer")]
    hit = ""
    for b in bases:
        if not os.path.isdir(b):
            continue
        depth0 = b.rstrip("\\/").count(os.sep)
        for root, dirs, files in os.walk(b):
            if root.count(os.sep) - depth0 >= 3:
                dirs[:] = []
            for f in files:
                fl = f.lower()
                if fl.endswith(".jar") and ("pokerandozx" in fl or ("randomizer" in fl and "zx" in fl)):
                    hit = os.path.join(root, f)
                    break
            if hit:
                break
        if hit:
            break
    _JAR.update(t=time.time(), v=hit)
    return hit


def set_choice(path):
    """Gewählt wurde die launcher-.bat oder die .jar – beides liegt im ZX-Ordner."""
    if path.lower().endswith(".bat"):
        d = os.path.dirname(path)
        jars = [f for f in os.listdir(d) if f.lower().endswith(".jar")]
        jars.sort(key=lambda f: (0 if "pokerandozx" in f.lower() else 1, f))
        if not jars:
            return "Neben der .bat liegt keine PokeRandoZX.jar."
        set_jar(os.path.join(d, jars[0]))
        _set(bat=path)
    else:
        set_jar(path)
        _set(bat=None)
    return ""


def set_jar(path):
    _set(jar=path or None)
    _JAR["t"] = 0


# ---------------------------------------------------------------- Einstellungen (.rnqs)

def rnqs_path(game):
    return os.path.join(RND_DIR, f"{game}.rnqs")


def rnqs_info(game):
    p = rnqs_path(game)
    meta = (_cfg().get("rnqs") or {}).get(game) or {}
    if not os.path.isfile(p):
        return {}
    return {"name": meta.get("name") or os.path.basename(p), "from": meta.get("from") or "eigene",
            "t": os.path.getmtime(p), "hash": meta.get("hash") or ""}


def set_rnqs(game, data, name, source="eigene"):
    os.makedirs(RND_DIR, exist_ok=True)
    tmp = rnqs_path(game) + ".tmp"
    open(tmp, "wb").write(data)
    os.replace(tmp, rnqs_path(game))
    with em._LOCK:
        c = em.load()
        c.setdefault("randomizer", {}).setdefault("rnqs", {})[game] = {
            "name": name, "from": source, "hash": hashlib.sha1(data).hexdigest()}
        em.save(c)


def settings_dir():
    """Ordner, in dem das .rnqs-Auswahlfenster aufgeht: selbst gewählt, sonst zuletzt benutzt,
    sonst ein Ordner namens „…Settings…“ in den ROM-Ordnern, sonst der ZX-Ordner."""
    c = _cfg()
    for d in (c.get("settings_dir"), c.get("last_rnqs_dir")):
        if d and os.path.isdir(d):
            return d
    import rombib
    for base in rombib.folders():
        try:
            for f in os.listdir(base):
                if "setting" in f.lower() and os.path.isdir(os.path.join(base, f)):
                    return os.path.join(base, f)
        except OSError:
            pass
    jar = find_jar()
    return os.path.dirname(jar) if jar else ""


def set_settings_dir(d):
    _set(settings_dir=d or None)


def load_rnqs_file(game, path):
    data = open(path, "rb").read()
    if not data or len(data) > 200_000:
        raise ValueError("Das sieht nicht nach einer .rnqs-Einstellungsdatei aus.")
    set_rnqs(game, data, os.path.basename(path), "eigene")
    _set(last_rnqs_dir=os.path.dirname(path))


def export_rnqs(game):
    """Für den Mitspieler: Einstellungen des Hosts als Base64."""
    p = rnqs_path(game)
    if not os.path.isfile(p):
        return {"game": game, "data": ""}
    data = open(p, "rb").read()
    return {"game": game, "name": rnqs_info(game).get("name"), "hash": hashlib.sha1(data).hexdigest(),
            "data": base64.b64encode(data).decode("ascii")}


def import_from_host(resp):
    """Antwort des Hosts übernehmen (nur wenn sich etwas geändert hat). True, wenn neu gespeichert."""
    game, data = resp.get("game"), resp.get("data")
    if game not in sl.GAMEDATAS or not data:
        return False
    if rnqs_info(game).get("hash") == resp.get("hash"):
        return False
    set_rnqs(game, base64.b64decode(data), resp.get("name") or f"{game}.rnqs", "Host")
    em._log(f"Randomizer-Einstellungen für {sl.GAMEDATAS[game]['title']} vom Host übernommen.")
    return True


# ---------------------------------------------------------------- Erzeugen

def out_dir(game):
    import rombib
    title = sl.GAMEDATAS[game]["title"] if game in sl.GAMEDATAS else game
    base = next((d for d in rombib.folders() if os.path.isdir(d)), os.path.join(sl.DATA_DIR, "roms"))
    return os.path.join(base, "Randomizer", title)


def status(game):
    import rombib
    orig = (em.load().get("original") or {}).get(game, "")
    return {"java": find_java(), "jar": find_jar(), "rnqs": rnqs_info(game),
            "original": orig if orig and os.path.isfile(orig) else "", "out": out_dir(game),
            "bat": launcher_bat(s_jar) if (s_jar := find_jar()) else "", "settings_dir": settings_dir(),
            "settings_own": bool(_cfg().get("settings_dir")), "gen": GEN.get(game) or {}, "folders": bool(rombib.folders()), "prefix": prefix_for(game),
            "next_index": int((_cfg().get("index") or {}).get(prefix_for(game).lower(), 0)) + 1,
            "index": {k: v for k, v in (_cfg().get("index") or {}).items()}}


def prefix_for(game):
    p = (_cfg().get("prefix") or {}).get(game)
    return p or (sl.GAMEDATAS[game]["title"] if game in sl.GAMEDATAS else game).replace(" ", "_")


def clean_prefix(p):
    import re
    p = re.sub(r'[<>:"/\\|?*]+', "", str(p or "")).strip().strip(".")
    return p[:40]


def _next_names(game, ext, n, prefix=None):
    """Neue, nie benutzte Dateinamen. Ein Name gilt als benutzt, wenn es im Zielordner irgendeine Datei mit
    diesem Namen gibt (auch Spielstände wie .sav/.dsv) oder die Nummer für diesen Namen schon einmal vergeben
    war – sonst lädt der Emulator womöglich den Spielstand einer alten ROM."""
    d = out_dir(game)
    prefix = prefix or prefix_for(game)
    stems = {os.path.splitext(f)[0].lower() for f in os.listdir(d)} if os.path.isdir(d) else set()
    last = int((_cfg().get("index") or {}).get(prefix.lower(), 0))
    out, i = [], last + 1
    while len(out) < n:
        name = f"{prefix}_{i:04d}"
        if name.lower() not in stems:
            out.append(os.path.join(d, name + ext))
        i += 1
    with em._LOCK:
        c = em.load()
        c.setdefault("randomizer", {}).setdefault("index", {})[prefix.lower()] = \
            int(os.path.splitext(os.path.basename(out[-1]))[0].rsplit("_", 1)[1])
        em.save(c)
    return out


def _find_output(out, t0):
    """Hat ZX die Datei unter anderem Namen/mit anderer Endung abgelegt? (z. B. .cxi statt .3ds)"""
    stem = os.path.splitext(out)[0]
    cands = [p for p in glob.glob(glob.escape(stem) + "*") if os.path.getmtime(p) >= t0 - 2]
    files = [p for p in cands if os.path.isfile(p) and p.lower().endswith((".cxi", ".3ds", ".cci", ".nds", ".gba"))]
    if files:
        return max(files, key=os.path.getmtime)
    dirs = [p for p in cands if os.path.isdir(p)]
    if dirs:
        raise RuntimeError("ZX hat einen LayeredFS-Ordner statt einer ROM erzeugt. Bitte im ZX-Fenster als "
                           "Ausgabe „CXI“ einstellen, die .rnqs neu speichern und hier laden.")
    return None


def _work(game, n, prefix=None):
    st = GEN[game]
    try:
        s = status(game)
        java, jar, src = s["java"], s["jar"], s["original"]
        ext = os.path.splitext(src)[1].lower()
        if ext in (".3ds", ".cci", ".cxi"):
            ext = ".cxi"                          # 3DS: ZX schreibt eine .cxi (die Azahar direkt starten kann)
        targets = _next_names(game, ext, n, prefix)
        os.makedirs(os.path.dirname(targets[0]), exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        for i, out in enumerate(targets):
            if _STOP.get(game):
                st["msg"] = "Abgebrochen."
                break
            st.update(done=i, msg=f"Erzeuge {i + 1} von {n} … {os.path.basename(out)}")
            t0 = time.time()
            r = subprocess.run([java, "-Xmx4096M", "-jar", jar, "cli", "-i", src, "-o", out, "-s",
                                rnqs_path(game)], cwd=os.path.dirname(jar), capture_output=True,
                               timeout=1800, creationflags=flags)
            if not os.path.isfile(out):
                found = _find_output(out, t0)
                if found and found != out:
                    try:
                        os.replace(found, out)            # z. B. „…_0007.cxi.cxi“ -> „…_0007.cxi“
                    except OSError:
                        out = found
                targets[i] = out
            if not os.path.isfile(out):
                msg = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
                raise RuntimeError("Randomizer meldet: " + (" ".join(msg[-3:])[:400] or f"Rückgabewert {r.returncode}"))
            em._log(f"Randomisiert: {os.path.basename(out)} ({time.time() - t0:.0f} s)")
            st["done"] = i + 1
            st.setdefault("outputs", []).append(out)
            import rombib
            rombib.scan(force=True)
        else:
            st["msg"] = f"Fertig – {n} neue ROM{'s' if n > 1 else ''} im Vorrat."
        st.update(busy=False, error="")
    except subprocess.TimeoutExpired:
        st.update(busy=False, error="Der Randomizer hat zu lange gebraucht (über 30 min) und wurde abgebrochen.")
    except Exception as ex:
        st.update(busy=False, error=str(ex))
        em._log(f"Randomizer: {ex}")
    finally:
        _STOP.pop(game, None)
        import rombib
        rombib.scan(force=True)


def generate(game, n, prefix=None):
    if game not in sl.GAMEDATAS:
        return "Unbekanntes Spiel."
    if (GEN.get(game) or {}).get("busy"):
        return "Läuft schon."
    s = status(game)
    if not s["java"]:
        return "Java wurde nicht gefunden. Ist Java installiert?"
    if not s["jar"]:
        return "Randomizer ZX nicht gefunden – bitte unter „📁 ROMs“ die PokeRandoZX.jar wählen."
    if not s["rnqs"]:
        return "Für dieses Spiel sind noch keine Randomizer-Einstellungen (.rnqs) geladen."
    if not s["original"]:
        return "Bitte zuerst die Original-ROM dieses Spiels markieren („Als Original“)."
    try:
        n = max(1, min(20, int(n)))
    except (TypeError, ValueError):
        n = 1
    if prefix is not None:
        prefix = clean_prefix(prefix)
        if not prefix:
            return "Bitte einen Dateinamen angeben."
        with em._LOCK:
            c = em.load()
            c.setdefault("randomizer", {}).setdefault("prefix", {})[game] = prefix
            em.save(c)
    GEN[game] = {"busy": True, "done": 0, "total": n, "msg": "Startet …", "error": "", "outputs": [], "t": time.time()}
    threading.Thread(target=_work, args=(game, n, prefix), daemon=True).start()
    return ""


def stop(game):
    _STOP[game] = True


def launcher_bat(jar):
    """Die ZX-Startdatei neben der .jar (launcher_WINDOWS.bat o. ä.)."""
    own = _cfg().get("bat")
    if own and os.path.isfile(own) and os.path.dirname(own) == os.path.dirname(jar):
        return own
    d = os.path.dirname(jar)
    bats = [f for f in os.listdir(d) if f.lower().endswith(".bat")] if os.path.isdir(d) else []
    bats.sort(key=lambda f: (0 if "windows" in f.lower() else 1 if "launcher" in f.lower() else 2, f))
    return os.path.join(d, bats[0]) if bats else ""


def open_gui():
    """Das normale ZX-Fenster öffnen – über die launcher-.bat von ZX (Einstellungen ändern, als .rnqs speichern)."""
    jar = find_jar()
    if not jar:
        return "Randomizer ZX nicht gefunden – bitte unter „⚙ Emulatoren“ die PokeRandoZX.jar wählen."
    bat = launcher_bat(jar)
    try:
        if bat and os.name == "nt":
            os.startfile(bat)                           # wie Doppelklick auf die launcher.bat
        else:
            java = find_java()
            if not java:
                return "Java wurde nicht gefunden."
            subprocess.Popen([java, "-Xmx4096M", "-jar", jar], cwd=os.path.dirname(jar), close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as ex:
        return f"Randomizer ließ sich nicht starten: {ex}"
    em._log(f"Randomizer ZX geöffnet ({os.path.basename(bat) if bat else 'jar'}).")
    return ""
