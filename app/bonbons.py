"""999 Sonderbonbons zu Beginn eines Runs (einmal pro Spielstand).

Sobald im Spiel ein Spielstand mit Team da ist, legt die App einmalig 999 Sonderbonbons in die Medizin-Tasche
(direkt im Arbeitsspeicher – beim nächsten Speichern im Spiel stehen sie im Spielstand). Gemerkt wird pro
Spiel + Trainer-ID in daten/bonbons.json: ein neuer Spielstand (neuer Run, neue ROM) bekommt sie wieder,
derselbe nie zweimal. Ein- und ausschalten im Startfenster (Einstellung „bonbons“).

Bisher: Platin, HeartGold, SoulSilver (melonDS). Die anderen Spiele brauchen erst Schreibzugriff über das
mGBA-Skript bzw. Azahar und die Lage der Taschen.
"""
import json
import os
import struct
import threading
import time

import soullink as sl

FILE = os.path.join(sl.DATA_DIR, "bonbons.json")
RARE_CANDY = 50              # Gen 4: Sonderbonbon (Medizin-Tasche)
AMOUNT = 999
SLOTS = 40
_LOCK = threading.Lock()


def _pocket(reader, game):
    """Adresse der Medizin-Tasche (40 Plätze à Item-ID u16 + Anzahl u16) oder None."""
    b = reader.save_base()
    if not b:
        return None
    if game == "platin":
        return b + 0xD5D0 + 0xB4C           # allgemeiner Block (Team bei +0xA0) + Medizin-Tasche
    if game in ("hg", "ss"):
        return b + 0xB74
    return None


SUPPORTED = ("platin", "hg", "ss")


def enabled():
    return bool(sl.load_settings().get("bonbons"))


def _given():
    try:
        return json.load(open(FILE, encoding="utf-8"))
    except Exception:
        return {}


def _mark(key):
    with _LOCK:
        d = _given()
        d[key] = time.strftime("%Y-%m-%d %H:%M")
        os.makedirs(os.path.dirname(FILE), exist_ok=True)
        json.dump(d, open(FILE, "w", encoding="utf-8"), indent=1)


def check(reader, game, tid):
    """Im Spiel-Thread aufrufen. Gibt eine Meldung zurück, wenn Bonbons verteilt wurden."""
    if game not in SUPPORTED or not tid or not enabled() or not hasattr(reader, "write"):
        return None
    key = f"{game}:{tid:08X}"
    if key in _given():
        return None
    if reader.in_battle():
        return None
    party = reader.party()
    if not party:
        return None                          # Spielstand noch nicht richtig da (Intro)
    addr = _pocket(reader, game)
    if not addr:
        return None
    raw = reader.read(addr, SLOTS * 4)
    items = [struct.unpack_from("<HH", raw, i * 4) for i in range(SLOTS)]
    if not all(0 <= it < 1000 and q <= 999 for it, q in items):
        return None                          # sieht nicht nach der Tasche aus – lieber nichts schreiben
    slot = next((i for i, (it, _) in enumerate(items) if it == RARE_CANDY), None)
    if slot is None:
        slot = next((i for i, (it, _) in enumerate(items) if it == 0), None)
    if slot is None:
        return None
    reader.write(addr + slot * 4, struct.pack("<HH", RARE_CANDY, AMOUNT))
    if reader.read(addr + slot * 4, 4) != struct.pack("<HH", RARE_CANDY, AMOUNT):
        return None
    _mark(key)
    return f"{AMOUNT} Sonderbonbons in die Medizin-Tasche gelegt (einmalig für diesen Spielstand)."
