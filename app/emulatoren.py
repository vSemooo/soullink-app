"""Emulatoren verwalten: finden, herunterladen, mit ROM starten (Stufe 2 der SoulLink-App).

- Pfade stehen in daten/emulatoren.json (selbst angegeben oder automatisch gefunden).
- Fehlt ein Emulator, lädt die App ihn nach %LOCALAPPDATA%\\SoulLink\\emulatoren (keine Adminrechte).
- Beim Start: Emulator mit ROM öffnen, bei mGBA das Lua-Skript mitgeben, bei Azahar vorher den RPC-Server
  in der Konfiguration einschalten.
- Die ROM merkt sich die App pro Run (neuer Run = neue ROM wählen).
"""
import glob
import json
import ctypes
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


def _same_path(a, b):
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except Exception:
        return False


def set_rom(key, path):
    """ROM einem Run zuordnen. Eine ROM gehört immer nur zu genau einem Run: war sie vorher woanders
    eingetragen, wird sie dort ausgetragen (und das im Protokoll gemeldet)."""
    with _LOCK:
        c = load()
        c.setdefault("roms", {})
        if path:
            for k, p in list(c["roms"].items()):
                if k != key and p and _same_path(p, path):
                    c["roms"].pop(k)
                    if not k.endswith("|0"):
                        _log(f"ROM {os.path.basename(path)} gehörte zu {k.replace('|', ' / ')} – jetzt zu "
                             f"{key.replace('|', ' / ')}.")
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


LAST_ROM = {}                                   # zuletzt geöffnete ROM je Spiel (für die Starter-Anzeige)


def launch(game, rom="", force=False):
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
    if rom:
        LAST_ROM[game] = rom
    if not force and _running(con):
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


# ---------------------------------------------------------------- Neue ROM im laufenden Emulator-Fenster laden
# Damit z. B. ein Discord-Stream des Fensters weiterläuft: wie von Hand „Datei → ROM öffnen“ (Strg+O), Pfad in den
# Windows-Öffnen-Dialog eintragen, bestätigen. Klappt das nicht, wird der Emulator geschlossen und neu gestartet.

def _emu_pids(con):
    import memreader
    names = {e.lower() for e in EMUS[con]["exe"]}
    return [pid for pid, n in memreader.list_processes() if str(n).lower() in names]


def _bring_front(u32, hwnd):
    """Fenster zuverlässig in den Vordergrund holen – auch wenn gerade ein anderes Programm (z. B. das
    Tracker-Fenster) vorne ist. Windows erlaubt das nur mit Tricks: an den Eingabe-Thread des aktuellen
    Vordergrundfensters anhängen, Alt antippen, dann SetForegroundWindow. Mehrfach versuchen und prüfen."""
    k32 = ctypes.WinDLL("kernel32")
    me = k32.GetCurrentThreadId()
    for _ in range(6):
        if u32.GetForegroundWindow() == hwnd:
            return True
        fg = u32.GetForegroundWindow()
        other = u32.GetWindowThreadProcessId(fg, None) if fg else 0
        target = u32.GetWindowThreadProcessId(hwnd, None)
        try:
            if other and other != me:
                u32.AttachThreadInput(me, other, True)
            if target and target != me:
                u32.AttachThreadInput(me, target, True)
            u32.keybd_event(0x12, 0, 0, 0)                   # Alt antippen
            u32.keybd_event(0x12, 0, 2, 0)
            u32.ShowWindow(hwnd, 5)                          # SW_SHOW
            u32.BringWindowToTop(hwnd)
            u32.SetForegroundWindow(hwnd)
            u32.SetFocus(hwnd)
        finally:
            if other and other != me:
                u32.AttachThreadInput(me, other, False)
            if target and target != me:
                u32.AttachThreadInput(me, target, False)
        time.sleep(0.25)
    return u32.GetForegroundWindow() == hwnd


def _win_swap(pid, rom, log):
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    WNDENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPVOID]
    u32.SendMessageW.restype = ctypes.c_ssize_t

    def windows_of(pid):
        out = []

        def cb(h, _):
            p = wintypes.DWORD()
            u32.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid and u32.IsWindowVisible(h):
                cls = ctypes.create_unicode_buffer(256)
                u32.GetClassNameW(h, cls, 256)
                r = wintypes.RECT()
                u32.GetWindowRect(h, ctypes.byref(r))
                out.append((h, cls.value, (r.right - r.left) * (r.bottom - r.top)))
            return True
        u32.EnumWindows(WNDENUM(cb), 0)
        return out

    mains = [w for w in windows_of(pid) if w[1] != "#32770"]
    if not mains:
        return False
    main = max(mains, key=lambda w: w[2])[0]
    if u32.IsIconic(main):
        u32.ShowWindow(main, 9)                          # SW_RESTORE
    if not _bring_front(u32, main):
        log("Emulator-Fenster ließ sich nicht nach vorne holen.")
        return False
    time.sleep(0.3)
    for vk, up in ((0x11, 0), (0x4F, 0), (0x4F, 2), (0x11, 2)):     # Strg+O
        u32.keybd_event(vk, 0, up, 0)
        time.sleep(0.03)
    dlg = None
    for _ in range(40):
        time.sleep(0.15)
        d = [w for w in windows_of(pid) if w[1] == "#32770"]
        if d:
            dlg = d[0][0]
            break
    if not dlg:
        log("Öffnen-Dialog ist nicht aufgegangen.")
        return False
    time.sleep(0.3)
    edit = None
    combo = u32.GetDlgItem(dlg, 0x47C)                   # Dateiname-Feld des Windows-Öffnen-Dialogs
    if combo:
        cb = u32.FindWindowExW(combo, None, "ComboBox", None) or combo
        edit = u32.FindWindowExW(cb, None, "Edit", None)
    if not edit:
        edit = u32.FindWindowExW(dlg, None, "Edit", None)
    if not edit:
        log("Dateiname-Feld im Dialog nicht gefunden.")
        u32.SendMessageW(dlg, 0x0010, 0, None)           # WM_CLOSE
        return False
    u32.SendMessageW(edit, 0x000C, 0, ctypes.c_wchar_p(rom))    # WM_SETTEXT
    time.sleep(0.2)
    ok_btn = u32.GetDlgItem(dlg, 1)
    if ok_btn:
        u32.SendMessageW(ok_btn, 0x00F5, 0, None)        # BM_CLICK
    else:
        u32.SendMessageW(dlg, 0x0111, 1, None)           # WM_COMMAND IDOK
    for _ in range(30):
        time.sleep(0.2)
        if not u32.IsWindow(dlg) or not u32.IsWindowVisible(dlg):
            break
    else:
        log("Dialog ging nach dem Bestätigen nicht zu.")
        u32.SendMessageW(dlg, 0x0010, 0, None)
        return False
    # Manche Emulatoren fragen „Laufendes Spiel beenden?“ – dann mit Enter bestätigen
    time.sleep(1.0)
    fg = u32.GetForegroundWindow()
    p = wintypes.DWORD()
    u32.GetWindowThreadProcessId(fg, ctypes.byref(p))
    if p.value == pid and fg != main:
        u32.keybd_event(0x0D, 0, 0, 0)
        u32.keybd_event(0x0D, 0, 2, 0)
    return True


def _win_stop(pid, log):
    """Azahar: laufendes Spiel anhalten (Emulation → Stopp, Taste F5), Fenster bleibt offen.
    Nötig, bevor der 3DS-Spielstand verschoben wird – sonst stürzt das laufende Spiel ab."""
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    WNDENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    wins = []

    def cb(h, _):
        p = wintypes.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and u32.IsWindowVisible(h):
            r = wintypes.RECT()
            u32.GetWindowRect(h, ctypes.byref(r))
            wins.append((h, (r.right - r.left) * (r.bottom - r.top)))
        return True
    u32.EnumWindows(WNDENUM(cb), 0)
    if not wins:
        return False
    main = max(wins, key=lambda w: w[1])[0]
    u32.keybd_event(0x12, 0, 0, 0)
    u32.keybd_event(0x12, 0, 2, 0)
    u32.SetForegroundWindow(main)
    time.sleep(0.4)
    u32.keybd_event(0x74, 0, 0, 0)                       # F5 = Emulation stoppen
    u32.keybd_event(0x74, 0, 2, 0)
    time.sleep(0.8)
    fg = u32.GetForegroundWindow()                       # Rückfrage „Emulation wirklich stoppen?“ -> Enter
    p = wintypes.DWORD()
    u32.GetWindowThreadProcessId(fg, ctypes.byref(p))
    if p.value == pid and fg != main:
        u32.keybd_event(0x0D, 0, 0, 0)
        u32.keybd_event(0x0D, 0, 2, 0)
    time.sleep(1.2)
    return True


def _kill(pid):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.kill(pid, 9)
    except Exception:
        pass


TITLE_IDS = {"x": 0x0004000000055D00, "y": 0x0004000000055E00, "or": 0x000400000011C400,
             "as": 0x000400000011C500, "us": 0x00040000001B5000, "um": 0x00040000001B5100}


def azahar_save_dir(game, exe=None):
    """Ordner des Azahar-Spielstands für dieses Spiel (Spielstände hängen an der Spiel-ID, nicht an der ROM)."""
    tid = TITLE_IDS.get(game)
    exe = exe or exe_for("3ds")
    if not tid or not exe:
        return ""
    ini = azahar_ini(exe)                                  # …\user\config\qt-config.ini bzw. %APPDATA%\Azahar\config\…
    user = os.path.dirname(os.path.dirname(ini))
    zero = "0" * 32
    return os.path.join(user, "sdmc", "Nintendo 3DS", zero, zero, "title", f"{tid >> 32:08x}", f"{tid & 0xFFFFFFFF:08x}",
                        "data")


def _title(game):
    return sl.GAMEDATAS[game]["title"] if game in sl.GAMEDATAS else game


def active_run(game):
    """Zu welchem Run gehört der Spielstand, der gerade in Azahar liegt? (None = unbekannt)"""
    return (load().get("aktiver_run") or {}).get(game)


def set_active_run(game, nr):
    with _LOCK:
        c = load()
        c.setdefault("aktiver_run", {})[game] = nr
        save(c)


def save_slot(game, nr):
    return os.path.join(sl.DATA_DIR, "3ds_spielstaende", _title(game), f"Run {nr}")


def _newest(d):
    t = 0
    for root, _dirs, files in os.walk(d):
        for f in files:
            try:
                t = max(t, os.path.getmtime(os.path.join(root, f)))
            except OSError:
                pass
    return t


def archive_3ds_save(game, nr=None):
    """Spielstand beiseitelegen – mit Run-Nummer in dessen eigenen Ordner, sonst mit Datum.
    (True, Ziel) / (True, "") wenn keiner da / (False, Fehler) wenn gesperrt."""
    src = azahar_save_dir(game)
    if not src or not os.path.isdir(src) or not os.listdir(src):
        return True, ""
    ts = time.strftime('%Y-%m-%d_%H%M%S')
    if nr:
        dst = save_slot(game, nr)
    else:
        dst = os.path.join(sl.DATA_DIR, "3ds_spielstaende", f"{_title(game)}_{ts}")
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst) and nr and _newest(dst) > _newest(src):
            # die vorhandene Sicherung dieses Runs ist NEUER als der Spielstand in Azahar – die bleibt die
            # Hauptsicherung, der ältere Stand aus Azahar kommt nach „_vorher“
            if os.path.exists(f"{dst}_vorher"):
                shutil.rmtree(f"{dst}_vorher", ignore_errors=True)
            shutil.move(src, f"{dst}_vorher")
            _log(f"3DS-Spielstand von Run {nr}: die neuere Sicherung bleibt, der ältere Stand liegt in „Run {nr}_vorher“.")
            return True, dst
        if os.path.exists(dst):                            # vorige Sicherung dieses Runs als „_vorher“ behalten
            if os.path.exists(f"{dst}_vorher"):
                shutil.rmtree(f"{dst}_vorher", ignore_errors=True)
            shutil.move(dst, f"{dst}_vorher")
        shutil.move(src, dst)
    except OSError as ex:
        return False, str(ex)
    _log(f"3DS-Spielstand gesichert: {dst}")
    return True, dst


def restore_3ds_save(game, nr):
    """Gesicherten Spielstand von Run nr nach Azahar zurückkopieren (die Sicherung bleibt liegen)."""
    slot, dst = save_slot(game, nr), azahar_save_dir(game)
    if not dst or not os.path.isdir(slot) or not os.listdir(slot):
        return False
    if os.path.isdir(dst) and os.listdir(dst):
        return False                                       # da liegt noch etwas – lieber nichts überschreiben
    if os.path.isdir(dst):
        os.rmdir(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copytree(slot, dst)
    _log(f"3DS-Spielstand von Run {nr} zurückgeholt.")
    return True


def save_needs_change(game, nr, fresh=False):
    return CON_OF.get(game) == "3ds" and nr is not None and (fresh or active_run(game) != nr)


def prepare_3ds_save(game, nr, fresh=False):
    """Vor dem Laden der ROM von Run nr (Azahar muss angehalten sein): Spielstand des bisherigen Runs in
    dessen Ordner sichern und den von Run nr zurückholen. fresh = neue ROM für diesen Run → leer starten."""
    if not save_needs_change(game, nr, fresh):
        return True, ""
    act = active_run(game)
    if not fresh and not os.path.isdir(save_slot(game, nr)):
        # Für Run nr gibt es keinen gesicherten Spielstand – dann den Spielstand in Azahar NIE durch „nichts“
        # ersetzen: er bleibt liegen und gilt ab jetzt als der von Run nr. Eine Kopie bekommt der bisherige Run.
        if act and act != nr:
            try:
                import shutil
                src = azahar_save_dir(game)
                if src and os.path.isdir(src) and os.listdir(src):
                    dst = save_slot(game, act) + "_kopie"
                    shutil.rmtree(dst, ignore_errors=True)
                    shutil.copytree(src, dst)
            except Exception:
                pass
        set_active_run(game, nr)
        if act and act != nr:
            _log(f"Für Run {nr} gab es keinen gesicherten Spielstand – der Spielstand in Azahar bleibt liegen "
                 f"und gehört jetzt zu Run {nr} (Kopie als „Run {act}_kopie“).")
        return True, ""
    if act is None and not fresh:
        # erstes Mal mit Run-Verwaltung (z. B. nach einem Update): der Spielstand in Azahar gehört zu diesem
        # Run – nicht wegräumen, nur merken
        set_active_run(game, nr)
        return True, ""
    ok, info = archive_3ds_save(game, act if act and act != nr else None)
    if not ok:
        return False, info
    restored = (not fresh) and nr and restore_3ds_save(game, nr)
    set_active_run(game, nr)
    return True, ("Spielstand von Run %s geladen." % nr) if restored else ""


def swap_rom(game, rom, new_run=False, run_nr=None):
    """Neue ROM laden – im laufenden Fenster, sonst Emulator neu starten. Gibt (ok, Meldung) zurück.
    3DS: run_nr = zu welchem Run die ROM gehört – der Spielstand wird passend getauscht (alter Run → eigener
    Ordner, Spielstand des Ziel-Runs zurück). new_run = neue ROM, also ohne alten Spielstand starten."""
    con = CON_OF.get(game)
    if not con:
        return False, "Unbekanntes Spiel."
    if not rom or not os.path.isfile(rom):
        return False, f"ROM nicht gefunden: {rom}"
    LAST_ROM[game] = rom
    pids = _emu_pids(con)
    name = EMUS[con]["name"]
    if con == "3ds" and (save_needs_change(game, run_nr, new_run) or (new_run and run_nr is None)):
        if pids and os.name == "nt":
            try:
                _win_stop(pids[0], _log)                   # erst das laufende Spiel anhalten (sonst Absturz)
            except Exception as ex:
                _log(f"Azahar anhalten ging nicht ({ex}).")
        prep = (lambda: prepare_3ds_save(game, run_nr, new_run)) if run_nr is not None else (lambda: archive_3ds_save(game))
        ok, info = prep()
        if not ok:                                         # Datei noch von Azahar geöffnet: schließen, nochmal
            for p in pids:
                _kill(p)
            time.sleep(1.5)
            ok, info = prep()
            if not ok:
                return False, f"Spielstand ließ sich nicht tauschen: {info}"
            return launch(game, rom, force=True)
        pids = _emu_pids(con)                              # Fenster noch offen? dann ROM darin laden
    if not pids:
        return launch(game, rom)
    if os.name == "nt":
        try:
            if _win_swap(pids[0], rom, _log):
                _log(f"{name}: neue ROM im selben Fenster geladen ({os.path.basename(rom)}).")
                return True, ""
        except Exception as ex:
            _log(f"{name}: ROM im Fenster laden ging nicht ({ex}).")
    _log(f"{name} wird mit der neuen ROM neu gestartet.")
    for p in pids:
        _kill(p)
    time.sleep(1.0)
    return launch(game, rom, force=True)
