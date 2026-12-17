"""SoulLink – Starter (wird zur SoulLink.exe gebaut).

Liegt nach der Installation im Benutzerordner (z. B. %LOCALAPPDATA%\\SoulLink) und
  1. holt beim Start das neueste Release von GitHub in den Ordner „app“ (die eigentliche Logik steckt in
     app/updater.py und lässt sich darum ohne neue EXE ändern),
  2. ersetzt sich selbst, wenn ein Release eine neue SoulLink.exe mitbringt,
  3. startet den Tracker. Ohne Internet: zuletzt geladene Version, sonst die in der EXE mitgelieferte.
Runs und Einstellungen liegen in „daten“ und werden von Updates nie angefasst.
"""
import importlib.machinery
import os
import subprocess
import sys
import time

STARTER_VERSION = 3          # hochzählen, wenn sich diese Datei ändert (und starter/STARTER_VERSION mit)

FROZEN = getattr(sys, "frozen", False)
HERE = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
INSTALL = HERE if FROZEN else os.path.dirname(HERE)      # ohne EXE: Repo-Ordner (starter/..)
CODE = os.path.join(INSTALL, "app")


class _CodeFirst:
    """Module aus dem Ordner „app“ haben Vorrang vor den in der EXE mitgelieferten."""

    @classmethod
    def find_spec(cls, name, path=None, target=None):
        if "." in name:
            return None
        return importlib.machinery.PathFinder.find_spec(name, [CODE])


def _arg(name, has_value=False):
    if name not in sys.argv:
        return None
    i = sys.argv.index(name)
    val = sys.argv[i + 1] if has_value and i + 1 < len(sys.argv) else True
    del sys.argv[i:i + (2 if has_value else 1)]
    return val


def _log_to_file():
    """Die EXE hat kein Konsolenfenster: Meldungen landen in daten/protokoll.txt (die letzten ~2 MB)."""
    try:
        d = os.path.join(INSTALL, "daten")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "protokoll.txt")
        if os.path.exists(p) and os.path.getsize(p) > 2_000_000:
            os.replace(p, p + ".alt")
        f = open(p, "a", encoding="utf-8", buffering=1)
        f.write(f"\n===== Start {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
        sys.stdout = sys.stderr = f
    except OSError:
        pass


def main():
    if FROZEN and (sys.stdout is None or "--konsole" not in sys.argv):
        _log_to_file()
    _arg("--konsole")
    wait = _arg("--warte", True)
    if wait:
        try:
            time.sleep(float(wait))       # nach einem Neustart: alten Prozess die Ports freigeben lassen
        except ValueError:
            pass
    offline = bool(_arg("--offline"))
    os.environ["SOULLINK_APP_DIR"] = INSTALL
    os.environ["SOULLINK_STARTER"] = str(STARTER_VERSION)
    if os.path.isfile(os.path.join(CODE, "soullink.py")):
        sys.meta_path.insert(0, _CodeFirst)
        sys.path.insert(0, CODE)
    import updater
    if updater.startup(INSTALL, CODE, STARTER_VERSION, FROZEN, offline=offline) == "restart":
        subprocess.Popen([sys.executable] + sys.argv[1:] + ["--warte", "1"],
                         creationflags=0x00000008 | 0x00000200 if os.name == "nt" else 0, close_fds=True)
        return
    if os.path.isfile(os.path.join(CODE, "soullink.py")) and _CodeFirst not in sys.meta_path:
        sys.meta_path.insert(0, _CodeFirst)            # erstes Update gerade erst geladen
        sys.path.insert(0, CODE)
        for m in ("updater",):
            sys.modules.pop(m, None)
    import soullink
    soullink.main()


if __name__ == "__main__":
    main()


# Nur für PyInstaller: alles Nötige mit in die EXE (Notfall-Version, falls nie ein Download geklappt hat).
if False:  # noqa
    import soullink, launcher, updater, memreader, romdata, runs, rules, b2_mem, platin_mem, hgss_mem, gba_mem, mgba_client, pkm3, pkm4, pkm5, pkm6, xy_mem, azahar, diagnose, diagnose_citra, emulatoren, rombib, randomizer, bonbons, starter3ds, online, freunde  # noqa
    import py7zr, tkinter, tkinter.filedialog  # noqa
    import encodings.idna, encodings.punycode, stringprep, unicodedata  # noqa
    import webview  # noqa
    import ndspy.rom, ndspy.narc, ndspy.code, ndspy.lz10  # noqa
    import json, ctypes, ctypes.wintypes, http.server, socketserver, email, argparse, uuid, queue, webbrowser, hashlib, zipfile, socket, re, glob, datetime, random, math, itertools, functools, collections, base64, csv, html, ipaddress, subprocess, tempfile, traceback, io, shutil, threading, urllib.request, struct, zlib  # noqa
