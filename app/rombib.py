"""ROM-Bibliothek (Stufe 3): ROM-Ordner durchsuchen, Spiel am Spielcode erkennen, ROMs den Runs zuordnen.

Gespeichert in daten/emulatoren.json (zusammen mit den Emulator-Pfaden):
  rom_ordner: [Ordner, …]       – werden durchsucht (bis 3 Ebenen tief)
  original:   {Spiel: Pfad}      – die Original-ROM pro Spiel (alle anderen gelten als randomisiert)
  roms:       {Run-Schlüssel: Pfad} – welche ROM zu welchem Run gehört (siehe emulatoren.rom_key)
Jeder Spieler hat seine eigene Bibliothek – nichts davon wird mit dem Partner geteilt.
"""
import glob
import os
import struct
import threading
import time

import emulatoren as em
import soullink as sl

EXTS = (".nds", ".gba", ".3ds", ".cci", ".cxi")
TITLE_IDS = {0x0004000000055D00: "x", 0x0004000000055E00: "y",
             0x000400000011C400: "or", 0x000400000011C500: "as",
             0x00040000001B5000: "us", 0x00040000001B5100: "um"}
GAME_ORDER = ["e", "fr", "lg", "platin", "hg", "ss", "b2", "x", "y", "or", "as", "us", "um"]

_CACHE = {"t": 0, "files": [], "busy": False}
_SIG = {}         # Pfad -> (Größe, Änderungszeit, Spiel) – erkannte Dateien nicht jedes Mal neu öffnen


def detect_game(path):
    """Spiel einer ROM-Datei am Spielcode bzw. an der Title-ID erkennen (None = kein unterstütztes Spiel)."""
    ext = os.path.splitext(path)[1].lower()
    try:
        with open(path, "rb") as f:
            if ext == ".nds":
                f.seek(0x0C)
                return sl.GAME_OF_CODE.get(f.read(4)[:3].decode("ascii", "replace"))
            if ext == ".gba":
                f.seek(0xAC)
                return sl.GBA_CODES.get(f.read(4)[:3].decode("ascii", "replace"))
            ncch = 0
            if ext in (".3ds", ".cci"):
                f.seek(0x100)
                if f.read(4) != b"NCSD":
                    return None
                f.seek(0x120)
                ncch = struct.unpack("<I", f.read(4))[0] * 0x200
            f.seek(ncch + 0x100)
            if f.read(4) != b"NCCH":
                return None                 # z. B. verschlüsselter Kopf – kommt praktisch nicht vor
            f.seek(ncch + 0x118)
            return TITLE_IDS.get(struct.unpack("<Q", f.read(8))[0])
    except (OSError, struct.error):
        return None


def folders():
    return [d for d in (em.load().get("rom_ordner") or []) if isinstance(d, str)]


def set_folders(lst):
    with em._LOCK:
        c = em.load()
        seen, out = set(), []
        for d in lst:
            k = os.path.normcase(os.path.abspath(d))
            if d and k not in seen:
                seen.add(k)
                out.append(d)
        c["rom_ordner"] = out
        em.save(c)
    _CACHE["t"] = 0


def add_folder(d):
    if d and os.path.isdir(d):
        set_folders(folders() + [d])
        return True
    return False


def remove_folder(d):
    set_folders([x for x in folders() if os.path.normcase(x) != os.path.normcase(d)])


def set_original(game, path):
    with em._LOCK:
        c = em.load()
        c.setdefault("original", {})
        if path:
            c["original"][game] = path
        else:
            c["original"].pop(game, None)
        em.save(c)


def _walk(base, depth=3):
    base_depth = base.rstrip("\\/").count(os.sep)
    for root, dirs, files in os.walk(base):
        if root.count(os.sep) - base_depth >= depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if not d.startswith((".", "$"))]
        for f in files:
            if f.lower().endswith(EXTS):
                yield os.path.join(root, f)


def _scan():
    files = []
    paths = set()
    for d in folders():
        if os.path.isdir(d):
            paths.update(_walk(d))
    # gemerkte ROMs (z. B. per „Andere Datei“ gewählt) gehören auch dazu
    c = em.load()
    for p in list((c.get("roms") or {}).values()) + list((c.get("original") or {}).values()):
        if p and os.path.isfile(p):
            paths.add(p)
    for p in sorted(paths, key=lambda x: os.path.basename(x).lower()):
        try:
            st = os.stat(p)
        except OSError:
            continue
        sig = _SIG.get(p)
        if sig and sig[:2] == (st.st_size, st.st_mtime):
            game = sig[2]
        else:
            game = detect_game(p)
            _SIG[p] = (st.st_size, st.st_mtime, game)
        if game:
            files.append({"path": p, "name": os.path.basename(p), "game": game})
    _CACHE.update(t=time.time(), files=files, busy=False)


def scan(force=False):
    """Dateiliste (höchstens alle 5 min neu, „Neu einlesen“ sofort)."""
    if (force or time.time() - _CACHE["t"] > 300) and not _CACHE["busy"]:
        _CACHE["busy"] = True
        if force or not _CACHE["t"]:
            _scan()
        else:
            threading.Thread(target=_scan, daemon=True).start()
    return _CACHE["files"]


def _same(a, b):
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _run_info():
    """Pfad -> Liste der Runs, denen die ROM zugeordnet ist (Spiel, Art, Nummer)."""
    out = {}
    for key, p in (em.load().get("roms") or {}).items():
        try:
            game, kind, nr = key.split("|")
            nr = int(nr)
        except ValueError:
            continue
        out.setdefault(os.path.normcase(os.path.abspath(p)), []).append({"game": game, "kind": kind, "nr": nr})
    return out


def library(current=None):
    """Alles für die Anzeige: Ordner und pro Spiel die ROMs mit Zustand.
    current: {Spiel: Nummer des aktuellen Runs} – damit „läuft“ von älteren Runs unterschieden wird."""
    current = current or {}
    orig = em.load().get("original") or {}
    used = _run_info()
    games = {}
    for f in scan():
        g = f["game"]
        e = dict(f)
        e["original"] = _same(orig.get(g), f["path"])
        e["runs"] = []
        for r in used.get(os.path.normcase(os.path.abspath(f["path"])), []):
            if r["game"] != g:
                continue
            if r["kind"] == "join":
                e["runs"].append("Beitreten")
            else:
                e["runs"].append(f"Run {r['nr']}" + (" · aktuell" if current.get(g) == r["nr"] else ""))
        e["free"] = not e["original"] and not e["runs"]
        games.setdefault(g, []).append(e)
    out = []
    for g in sorted(games, key=lambda x: GAME_ORDER.index(x) if x in GAME_ORDER else 99):
        lst = games[g]
        out.append({"game": g, "title": sl.GAMEDATAS[g]["title"] if g in sl.GAMEDATAS else g,
                    "files": lst, "n_orig": sum(1 for x in lst if x["original"]),
                    "n_rand": sum(1 for x in lst if not x["original"]),
                    "n_free": sum(1 for x in lst if x["free"])})
    return {"folders": folders(), "games": out, "scanning": _CACHE["busy"]}


def choices(game, key):
    """ROM-Auswahl für einen Run: die gemerkte, die nächste freie aus dem Vorrat und das Original."""
    lib = scan()
    orig = (em.load().get("original") or {}).get(game, "")
    used = _run_info()
    mine = em.get_rom(key)
    free = [f["path"] for f in lib if f["game"] == game and not _same(f["path"], orig)
            and not used.get(os.path.normcase(os.path.abspath(f["path"])))]
    return {"current": mine if mine and os.path.isfile(mine) else "",
            "next_free": free[0] if free else "", "n_free": len(free),
            "original": orig if orig and os.path.isfile(orig) else "",
            "has_folders": bool(folders())}


def pick_folder():
    start = em.load().get("letzter_ordner") or os.path.expanduser("~")
    try:
        import webview
        if webview.windows:
            res = webview.windows[0].create_file_dialog(webview.FOLDER_DIALOG, directory=start)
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
            result["p"] = filedialog.askdirectory(parent=root, initialdir=start) or ""
            root.destroy()
        except Exception as ex:
            em._log(f"Ordner-Dialog ging nicht: {ex}")
    t = threading.Thread(target=tk_dialog)
    t.start()
    t.join()
    return os.path.normpath(result["p"]) if result["p"] else ""


SAVE_EXTS = (".sav", ".dsv", ".srm", ".ss0", ".ss1", ".ss2", ".ss3", ".ss4", ".ss5", ".ss6", ".ss7", ".ss8", ".ss9",
             ".ml1", ".ml2", ".ml3", ".ml4", ".ml5", ".ml6", ".ml7", ".ml8", ".ml9", ".mln")


def related_files(path):
    """Die ROM und Dateien gleichen Namens daneben (Spielstände, Savestates, Logs)."""
    stem = os.path.splitext(path)[0]
    out = [path]
    for f in glob.glob(glob.escape(stem) + ".*"):
        if f != path and (f.lower().endswith(SAVE_EXTS) or f.lower().endswith(".log")):
            out.append(f)
    return out


def _to_trash(paths):
    """In den Papierkorb verschieben (Windows), sonst löschen."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                        ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
        op = SHFILEOPSTRUCTW()
        op.wFunc = 3                                    # FO_DELETE
        op.pFrom = "\0".join(os.path.abspath(p) for p in paths) + "\0\0"
        op.fFlags = 0x40 | 0x10 | 0x400 | 0x4           # ALLOWUNDO | NOCONFIRMATION | NOERRORUI | SILENT
        r = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if r != 0:
            raise OSError(f"Papierkorb-Fehler {r}")
        return
    import shutil
    for p in paths:
        if os.path.isdir(p):
            shutil.rmtree(p)
        else:
            os.remove(p)


def delete_rom(path, current_key=None):
    """ROM (mit gleichnamigen Spielständen) in den Papierkorb. Nicht: Original, ROM des laufenden Runs."""
    if not path or not os.path.isfile(path):
        return "Datei nicht gefunden."
    c = em.load()
    if any(_same(p, path) for p in (c.get("original") or {}).values()):
        return "Das ist eine Original-ROM – erst „Kein Original“ wählen."
    if current_key and _same((c.get("roms") or {}).get(current_key), path):
        return "Mit dieser ROM läuft gerade dein Run – die bleibt."
    files = related_files(path)
    try:
        _to_trash(files)
    except OSError as ex:
        return f"Löschen ging nicht (ist die ROM noch im Emulator offen?): {ex}"
    with em._LOCK:
        c = em.load()
        c["roms"] = {k: v for k, v in (c.get("roms") or {}).items() if not _same(v, path)}
        em.save(c)
    em._log(f"In den Papierkorb: {', '.join(os.path.basename(f) for f in files)}")
    scan(force=True)
    return ""
