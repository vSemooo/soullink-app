"""Updates der SoulLink-App über GitHub-Releases.

Aufbau der Installation (Benutzerordner, z. B. %LOCALAPPDATA%\\SoulLink):
  SoulLink.exe        Starter (ändert sich selten, aktualisiert sich bei Bedarf selbst)
  app\\                der eigentliche Tracker – kommt aus dem neuesten Release
  app\\.version        Tag des installierten Releases, z. B. v0.1.0
  daten\\              Runs, Einstellungen, Diagnose – wird von Updates nie angefasst

Ein Update gibt es nur, wenn auf GitHub ein Release veröffentlicht wird. Während der Testphase zählen
auch Vorabversionen („Pre-release“). Ändert sich der Starter selbst (starter/STARTER_VERSION höher als
der eingebaute Wert), hängt man beim Release zusätzlich die neue SoulLink.exe an – sie ersetzt sich dann
beim Start selbst.
"""
import io
import json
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
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile

REPO = "vSemooo/soullink-app"
UA = {"User-Agent": "SoulLink-App", "Accept": "application/vnd.github+json"}
CHECK_EVERY = 600          # Sekunden zwischen zwei Prüfungen, während die App läuft

STATE = {"installed": None, "latest": None, "notes": "", "checked": 0.0, "error": None, "busy": False}


def _get(url, timeout=10, raw=False):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    return data if raw else json.loads(data.decode("utf-8"))


def _vkey(tag):
    """v0.10.2 -> (0, 10, 2) zum Vergleichen."""
    out = []
    for p in (tag or "").lstrip("vV").replace("-", ".").split("."):
        out.append(int(p) if p.isdigit() else 0)
    return tuple(out + [0] * (4 - len(out)))


def installed_version(code_dir):
    try:
        return open(os.path.join(code_dir, ".version"), encoding="utf-8").read().strip() or None
    except OSError:
        return None


def latest_release(include_pre=True):
    """Neuestes veröffentlichtes Release (Entwürfe nie)."""
    rels = _get(f"https://api.github.com/repos/{REPO}/releases?per_page=20")
    rels = [r for r in rels if not r.get("draft") and (include_pre or not r.get("prerelease"))]
    if not rels:
        return None
    return max(rels, key=lambda r: _vkey(r.get("tag_name")))


def _extract_app(tag, code_dir):
    """Ordner app/ aus dem Quellcode-Zip des Releases nach code_dir bringen."""
    data = _get(f"https://codeload.github.com/{REPO}/zip/refs/tags/{tag}", timeout=120, raw=True)
    zf = zipfile.ZipFile(io.BytesIO(data))
    new = code_dir + ".neu"
    shutil.rmtree(new, ignore_errors=True)
    os.makedirs(new)
    n = 0
    for info in zf.infolist():
        parts = info.filename.split("/")
        if len(parts) < 3 or parts[1] != "app" or info.is_dir():
            continue
        rel = parts[2:]
        if any(p in ("", "..") for p in rel):
            continue
        dst = os.path.join(new, *rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(zf.read(info))
        n += 1
    if not os.path.isfile(os.path.join(new, "soullink.py")):
        shutil.rmtree(new, ignore_errors=True)
        raise RuntimeError("Download unvollständig")
    open(os.path.join(new, ".version"), "w", encoding="utf-8").write(tag)
    _swap(new, code_dir)
    return n


def _swap(new, code_dir):
    """Neuen Ordner an die Stelle des alten setzen. Hält ein anderes Programm (Explorer, Emulator mit
    geladenem Skript …) eine Datei im alten Ordner fest, werden die Dateien stattdessen einzeln überschrieben."""
    old = code_dir + ".alt"
    shutil.rmtree(old, ignore_errors=True)
    try:
        if os.path.isdir(code_dir):
            os.rename(code_dir, old)
        os.rename(new, code_dir)
        shutil.rmtree(old, ignore_errors=True)
        return
    except OSError:
        if not os.path.isdir(code_dir) and os.path.isdir(old):
            os.rename(old, code_dir)
    for root, _dirs, files in os.walk(new):
        rel = os.path.relpath(root, new)
        dst_dir = os.path.join(code_dir, rel) if rel != "." else code_dir
        os.makedirs(dst_dir, exist_ok=True)
        for fn in files:
            try:
                shutil.copy2(os.path.join(root, fn), os.path.join(dst_dir, fn))
            except OSError:
                pass                       # gesperrte Datei (z. B. geladenes mGBA-Skript) – beim nächsten Mal
    shutil.rmtree(new, ignore_errors=True)


def _starter_wanted(tag):
    try:
        return int(_get(f"https://raw.githubusercontent.com/{REPO}/{tag}/starter/STARTER_VERSION", raw=True)
                   .decode().strip())
    except Exception:
        return None


def _self_update(rel, exe, starter_version):
    """Neue SoulLink.exe aus dem Release holen und die laufende ersetzen. True = Neustart nötig."""
    want = _starter_wanted(rel["tag_name"])
    if not want or want <= starter_version:
        return False
    asset = next((a for a in rel.get("assets", []) if a.get("name", "").lower() == "soullink.exe"), None)
    if not asset:
        return False
    data = _get(asset["browser_download_url"], timeout=180, raw=True)
    if len(data) < 1_000_000:
        return False
    new, old = exe + ".neu", os.path.splitext(exe)[0] + ".old.exe"
    with open(new, "wb") as f:
        f.write(data)
    try:
        if os.path.exists(old):
            os.remove(old)
    except OSError:
        pass
    os.rename(exe, old)               # Windows erlaubt das Umbenennen der laufenden EXE
    os.rename(new, exe)
    return True


def startup(install_dir, code_dir, starter_version, frozen, offline=False, log=print):
    """Beim Start: App-Ordner auf den neuesten Stand bringen. Gibt 'restart' zurück, wenn die EXE ersetzt wurde."""
    STATE["installed"] = installed_version(code_dir)
    if not frozen or offline:
        return None
    try:
        old = os.path.splitext(sys.executable)[0] + ".old.exe"
        if os.path.exists(old):
            os.remove(old)
    except OSError:
        pass
    try:
        rel = latest_release()
    except Exception as e:
        log(f"Update-Prüfung nicht möglich ({e.__class__.__name__}) – starte vorhandene Version.")
        return None
    if not rel:
        log("Noch kein Release veröffentlicht – starte vorhandene Version.")
        return None
    tag = rel["tag_name"]
    STATE.update(latest=tag, notes=rel.get("body") or "", checked=time.time())
    try:
        if _self_update(rel, sys.executable, starter_version):
            log(f"Neuer Starter installiert ({tag}) – starte neu …")
            return "restart"
    except Exception as e:
        log(f"Starter-Update fehlgeschlagen ({e}) – mache mit dem alten weiter.")
    if STATE["installed"] == tag and os.path.isfile(os.path.join(code_dir, "soullink.py")):
        log(f"SoulLink ist aktuell ({tag}).")
        return None
    try:
        n = _extract_app(tag, code_dir)
        STATE["installed"] = tag
        log(f"Update installiert: {tag} ({n} Dateien).")
    except Exception as e:
        log(f"Update fehlgeschlagen ({e}) – starte vorhandene Version.")
    return None


def status(code_dir):
    """Für die Oberfläche: installierte und neueste Version (prüft höchstens alle 10 Minuten im Hintergrund)."""
    STATE["installed"] = STATE["installed"] or installed_version(code_dir)
    if not STATE["busy"] and time.time() - STATE["checked"] > CHECK_EVERY:
        STATE["busy"] = True

        def work():
            try:
                rel = latest_release()
                if rel:
                    STATE.update(latest=rel["tag_name"], notes=rel.get("body") or "", error=None)
            except Exception as e:
                STATE["error"] = e.__class__.__name__
            STATE.update(checked=time.time(), busy=False)
        threading.Thread(target=work, daemon=True).start()
    inst, latest = STATE["installed"], STATE["latest"]
    return {"installed": inst, "latest": latest, "notes": STATE["notes"][:2000],
            "update": bool(inst and latest and _vkey(latest) > _vkey(inst)),
            "frozen": bool(getattr(sys, "frozen", False))}


def restart(delay=1.0):
    """App neu starten (lädt dabei das Update). Antwortet erst, dann beendet sich der alte Prozess."""
    if getattr(sys, "frozen", False):
        cmd = [sys.executable] + [a for a in sys.argv[1:] if a != "--offline"]
    else:
        cmd = [sys.executable] + sys.argv
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0      # DETACHED_PROCESS | NEW_PROCESS_GROUP

    def go():
        time.sleep(delay)
        subprocess.Popen(cmd + ["--warte", "2"], creationflags=flags, close_fds=True)
        os._exit(0)
    threading.Thread(target=go, daemon=True).start()
