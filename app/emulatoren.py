"""Emulatoren verwalten: finden, herunterladen, mit ROM starten (Stufe 2 der SoulLink-App).

- Pfade stehen in daten/emulatoren.json (selbst angegeben oder automatisch gefunden).
- Fehlt ein Emulator, lädt die App ihn nach %LOCALAPPDATA%\\SoulLink\\emulatoren (keine Adminrechte).
- Beim Start: Emulator mit ROM öffnen, bei mGBA das Lua-Skript mitgeben, bei Azahar vorher den RPC-Server
  in der Konfiguration einschalten.
- Die ROM merkt sich die App pro Run (neuer Run = neue ROM wählen).
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile

import soullink as sl

CFG_FILE = os.path.join(sl.DATA_DIR, "emulatoren.json")
EMU_DIR = os.path.join(sl.APP_DIR, "emulatoren")
LUA = os.path.join(sl.HERE, "mgba", "soullink_mgba.lua")

# Konsole -> Anzeigename, mögliche EXE-Namen, Download-Quelle
EMUS = {
    "ds": {"name": "melonDS", "exe": ["melonDS.exe"], "gh": "melonDS-emu/melonDS",
           "rom": [".nds"]},
    "gba": {"name": "mGBA", "exe": ["mGBA.exe"],
            "url": "https://s3.amazonaws.com/mgba/mGBA-build-latest-win64.7z", "rom": [".gba"]},
    "3ds": {"name": "Azahar", "exe": ["azahar.exe", "azahar-qt.exe"], "gh": "azahar-emu/azahar",
            "rom": [".3ds", ".cci", ".cxi", ".3dsx", ".app", ".elf"]},
}
CON_OF = {"e": "gba", "fr": "gba", "lg": "gba", "platin": "ds", "hg": "ds", "ss": "ds", "b2": "ds",
          "x": "3ds", "y": "3ds", "or": "3ds", "as": "3ds", "us": "3ds", "um": "3ds"}

DL = {}          # Konsole -> {"busy", "pct", "msg", "error"}
_LOCK = threading.Lock()


def _log(msg):
    try:
        import launcher
        launcher.log(msg)
    except Exception:
        print(msg)


# ---------------------------------------------------------------- Einstellungen

def load():
    try:
        c = json.load(open(CFG_FILE, encoding="utf-8"))
        return c if isinstance(c, dict) else {}
    except Exception:
        return {}


def save(c):
    os.makedirs(os.path.dirname(CFG_FILE), exist_ok=True)
    tmp = CFG_FILE + ".tmp"
    json.dump(c, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, CFG_FILE)


def set_path(con, path):
    with _LOCK:
        c = load()
        c.setdefault("pfade", {})
        if path:
            c["pfade"][con] = path
        else:
            c["pfade"].pop(con, None)
        save(c)


def rom_key(game, mode, nr):
    kind = "join" if mode == "join" else ("solo" if mode == "solo" else "sl")
    return f"{game}|{kind}|{nr or 0}"


def get_rom(key):
    return (load().get("roms") or {}).get(key, "")


def set_rom(key, path):
    with _LOCK:
        c = load()
        c.setdefault("roms", {})
        if path:
            c["roms"][key] = path
            c["letzter_ordner"] = os.path.dirname(path)
        else:
            c["roms"].pop(key, None)
        save(c)


# ---------------------------------------------------------------- Finden

def _search_dirs():
    env = os.environ.get
    home = os.path.expanduser("~")
    bases = [EMU_DIR, env("ProgramFiles"), env("ProgramFiles(x86)"), env("LOCALAPPDATA"),
             os.path.join(env("LOCALAPPDATA") or home, "Programs"), env("APPDATA"),
             os.path.join(home, "Desktop"), os.path.join(home, "Downloads"), os.path.join(home, "Documents"),
             os.path.join(home, "OneDrive", "Desktop"), "C:\\Emulatoren", "C:\\Emulators", "C:\\Games", "D:\\Emulatoren",
             "D:\\Emulators", "D:\\Games"]
    return [b for b in bases if b and os.path.isdir(b)]


def _find_in(base, exes, depth=3):
    """EXE in base und Unterordnern (bis depth Ebenen) suchen."""
    want = {e.lower() for e in exes}
    base_depth = base.rstrip("\\/").count(os.sep)
    for root, dirs, files in os.walk(base):
        if root.count(os.sep) - base_depth >= depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if not d.startswith((".", "$")) and d.lower() not in
                   ("windows", "node_modules", "steamapps", "cache", "temp", "microsoft", "packages")]
        for f in files:
            if f.lower() in want:
                return os.path.join(root, f)
    return None


def mgba_version(path):
    """Versionsnummer der mGBA.exe aus den Windows-Dateiinfos (None, wenn nicht lesbar)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        ver.GetFileVersionInfoW(path, 0, size, buf)
        p = ctypes.c_void_p()
        n = wintypes.UINT()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(p), ctypes.byref(n)):
            return None
        ms, ls = ctypes.cast(p, ctypes.POINTER(ctypes.c_uint32 * 13)).contents[2:4]
        return (ms >> 16, ms & 0xFFFF, ls >> 16)
    except Exception:
        return None


def mgba_is_dev(path):
    """Entwicklerversionen (die --script können) liegen bei uns in emulatoren/ oder sind > 0.10."""
    if path and os.path.abspath(path).lower().startswith(os.path.abspath(EMU_DIR).lower()):
        return True
    v = mgba_version(path)
    return bool(v and v[:2] > (0, 10))


_FOUND = {"t": 0, "v": {}, "busy": False}


def _scan():
    found = {}
    dirs = _search_dirs()
    for con, e in EMUS.items():
        hit = None
        for b in dirs:
            hit = _find_in(b, e["exe"], 2 if b in (os.environ.get("ProgramFiles"),
                                                   os.environ.get("ProgramFiles(x86)")) else 3)
            if hit:
                break
        found[con] = hit
    _FOUND.update(t=time.time(), v=found, busy=False)


def status(force=False):
    """Pro Konsole: Pfad, Herkunft (eigener Pfad/gefunden/geladen), Hinweise, Download-Stand.
    Gesucht wird einmal beim Start und bei „Erneut suchen“."""
    if (force or not _FOUND["t"]) and not _FOUND["busy"]:       # nur einmal suchen, danach nur auf Knopfdruck
        _FOUND["busy"] = True
        if force or not _FOUND["t"]:
            _scan()                     # erstes Mal / „Erneut suchen“: Ergebnis abwarten
        else:
            threading.Thread(target=_scan, daemon=True).start()
    own = load().get("pfade") or {}
    out = {}
    for con, e in EMUS.items():
        p, src = own.get(con), "eigener Pfad"
        if p and not os.path.isfile(p):
            p, src = None, "fehlt"
        if not p:
            p, src = _FOUND["v"].get(con), "gefunden"
        if p and p.lower().startswith(EMU_DIR.lower()):
            src = "von der App geladen"
        st = {"name": e["name"], "path": p or "", "src": src if p else "", "ok": bool(p),
              "dl": DL.get(con) or {}}
        if con == "gba" and p and not mgba_is_dev(p):
            st["warn"] = "Ältere Version – das Skript muss von Hand geladen werden. Neue Version laden?"
        out[con] = st
    return out


def exe_for(con):
    return status().get(con, {}).get("path") or ""


# ---------------------------------------------------------------- Herunterladen

def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "SoulLink-App", "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=timeout)


def _asset_url(con):
    e = EMUS[con]
    if e.get("url"):
        return e["url"], os.path.basename(e["url"])
    rel = json.load(_get(f"https://api.github.com/repos/{e['gh']}/releases/latest"))
    assets = [(a["name"], a["browser_download_url"]) for a in rel.get("assets", [])]
    win = [a for a in assets if re.search(r"(?i)win", a[0]) and a[0].lower().endswith((".zip", ".7z"))
           and not re.search(r"(?i)arm64|aarch64|debug|pdb|symbols", a[0])]
    if con == "3ds":
        win.sort(key=lambda a: (0 if "msvc" in a[0].lower() else 1, a[0]))
    else:
        win.sort(key=lambda a: (0 if re.search(r"(?i)x86_64|x64|win64", a[0]) else 1, a[0]))
    if not win:
        raise RuntimeError(f"Im neuesten {e['name']}-Release ({rel.get('tag_name')}) gibt es keinen Windows-Download.")
    return win[0][1], win[0][0]


def _extract(archive, dest):
    if archive.lower().endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)
        return
    try:
        import py7zr
        with py7zr.SevenZipFile(archive, "r") as z:
            z.extractall(dest)
        return
    except ImportError:
        pass
    except Exception as e:
        _log(f"7z entpacken mit py7zr ging nicht ({e}) – versuche Windows-tar.")
    # Windows 10/11 bringt tar.exe (libarchive) mit, das auch 7z lesen kann
    r = subprocess.run(["tar", "-xf", archive, "-C", dest], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode:
        raise RuntimeError("7z-Archiv konnte nicht entpackt werden. Bitte mGBA selbst installieren und den Pfad angeben.")


def _download(con):
    e = EMUS[con]
    st = DL[con]
    try:
        st["msg"] = "Suche neueste Version …"
        url, name = _asset_url(con)
        os.makedirs(EMU_DIR, exist_ok=True)
        tmp = os.path.join(EMU_DIR, "_" + name)
        st["msg"] = f"Lade {name} …"
        with _get(url, timeout=60) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total:
                    st["pct"] = int(done * 100 / total)
        st.update(msg="Entpacke …", pct=100)
        dest = os.path.join(EMU_DIR, e["name"])
        new = dest + ".neu"
        shutil.rmtree(new, ignore_errors=True)
        os.makedirs(new)
        _extract(tmp, new)
        os.remove(tmp)
        if os.path.isdir(dest):
            try:
                shutil.rmtree(dest)
            except OSError:
                raise RuntimeError(f"{e['name']} ist noch offen – bitte schließen und nochmal laden.")
        os.replace(new, dest)
        exe = _find_in(dest, e["exe"], 4)
        if not exe:
            raise RuntimeError(f"In {name} wurde keine {e['exe'][0]} gefunden.")
        set_path(con, exe)
        _FOUND["t"] = 0
        st.update(busy=False, msg="Fertig", error="")
        _log(f"{e['name']} heruntergeladen: {exe}")
    except Exception as ex:
        st.update(busy=False, error=str(ex), msg="")
        _log(f"{e['name']} herunterladen fehlgeschlagen: {ex}")


def download(con):
    if con not in EMUS:
        return "Unbekannte Konsole."
    if (DL.get(con) or {}).get("busy"):
        return ""
    DL[con] = {"busy": True, "pct": 0, "msg": "Startet …", "error": ""}
    threading.Thread(target=_download, args=(con,), daemon=True).start()
    return ""


# ---------------------------------------------------------------- Azahar: RPC-Server einschalten

def azahar_ini(exe):
    """qt-config.ini: liegt neben der EXE (Ordner user), sonst in %APPDATA%\\Azahar\\config."""
    local = os.path.join(os.path.dirname(exe), "user")
    if os.path.isdir(local):
        return os.path.join(local, "config", "qt-config.ini")
    return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Azahar", "config", "qt-config.ini")


def enable_rpc(ini):
    """[Debugging] enable_rpc_server=true setzen (und \\default=false, sonst nimmt Azahar den Standard).
    True, wenn etwas geändert wurde."""
    try:
        text = open(ini, encoding="utf-8").read()
    except FileNotFoundError:
        text = ""
    lines = text.splitlines()
    want = {"enable_rpc_server\\default": "false", "enable_rpc_server": "true"}
    sec_start = next((i for i, l in enumerate(lines) if l.strip() == "[Debugging]"), None)
    changed = False
    if sec_start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += ["[Debugging]"] + [f"{k}={v}" for k, v in want.items()]
        changed = True
    else:
        end = next((i for i in range(sec_start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
        for k, v in want.items():
            idx = next((i for i in range(sec_start + 1, end) if lines[i].split("=", 1)[0].strip() == k), None)
            if idx is None:
                lines.insert(sec_start + 1, f"{k}={v}")
                end += 1
                changed = True
            elif lines[idx].split("=", 1)[1].strip() != v:
                lines[idx] = f"{k}={v}"
                changed = True
    if changed:
        os.makedirs(os.path.dirname(ini), exist_ok=True)
        open(ini, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    return changed


# ---------------------------------------------------------------- Starten

def _running(con):
    try:
        import launcher
        return bool(launcher.detect_emus().get(con, {}).get("running"))
    except Exception:
        return False


def launch(game, rom=""):
    """Emulator für das Spiel öffnen. Gibt (ok, Meldung) zurück."""
    con = CON_OF.get(game)
    if not con:
        return False, "Unbekanntes Spiel."
    e = EMUS[con]
    exe = exe_for(con)
    if not exe:
        return False, f"{e['name']} ist nicht eingerichtet – unter „Emulatoren“ Pfad wählen oder herunterladen."
    if rom and not os.path.isfile(rom):
        return False, f"ROM nicht gefunden: {rom}"
    if _running(con):
        return True, f"{e['name']} läuft schon – wird nicht nochmal geöffnet."
    args = [exe]
    if con == "gba":
        if mgba_is_dev(exe) and os.path.isfile(LUA):
            args += ["--script", LUA]
        else:
            _log("mGBA ist eine ältere Version: Skript bitte von Hand laden (Werkzeuge → Skripting).")
    if con == "3ds":
        try:
            ini = azahar_ini(exe)
            if enable_rpc(ini):
                _log(f"Azahar: RPC-Server eingeschaltet ({ini}).")
        except OSError as ex:
            _log(f"Azahar-Einstellungen konnten nicht geändert werden: {ex}")
    if rom:
        args.append(rom)
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(args, cwd=os.path.dirname(exe), creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as ex:
        return False, f"{e['name']} ließ sich nicht starten: {ex}"
    _log(f"{e['name']} gestartet" + (f" mit {os.path.basename(rom)}" if rom else "") + ".")
    return True, ""


# ---------------------------------------------------------------- Datei-Auswahl (echter Windows-Dialog)

def pick_file(kind, con=None, types=None, start=None):
    """Öffnet einen Datei-Dialog und gibt den Pfad zurück ('' bei Abbruch). kind: 'emu', 'rom' oder 'datei'
    (dann types=(Beschreibung, "*.ext"))."""
    if kind == "datei":
        start = start or os.path.join(os.path.expanduser("~"), "Downloads")
    elif kind == "emu":
        types = (f"{EMUS[con]['name']} (*.exe)", "*.exe")
        start = os.environ.get("ProgramFiles") or ""
    else:
        exts = EMUS[con]["rom"] if con in EMUS else [".nds", ".gba", ".3ds"]
        types = ("ROM (" + ";".join("*" + x for x in exts) + ")", ";".join("*" + x for x in exts))
        start = load().get("letzter_ordner") or os.path.expanduser("~")
    try:
        import webview
        if webview.windows:
            res = webview.windows[0].create_file_dialog(webview.OPEN_DIALOG, directory=start,
                                                        file_types=(f"{types[0]}", "Alle Dateien (*.*)"))
            return (res[0] if res else "") or ""
    except Exception:
        pass
    result = {"p": ""}

    def tk_dialog():
        try:
            import tkinter
            from tkinter import filedialog
            root = tkinter.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            result["p"] = filedialog.askopenfilename(parent=root, initialdir=start,
                                                     filetypes=[(types[0], types[1].replace(";", " ")),
                                                                ("Alle Dateien", "*.*")]) or ""
            root.destroy()
        except Exception as ex:
            _log(f"Datei-Dialog ging nicht: {ex}")
    t = threading.Thread(target=tk_dialog)
    t.start()
    t.join()
    return os.path.normpath(result["p"]) if result["p"] else ""
