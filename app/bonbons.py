"""999 Sonderbonbons zu Beginn eines Runs (einmal pro Spielstand).

Auf Knopfdruck im Tracker legt die App einmalig 999 Sonderbonbons in die Medizin-Tasche (direkt im
Arbeitsspeicher – beim nächsten Speichern im Spiel stehen sie im Spielstand). Gemerkt wird pro Spiel +
Trainer-ID in daten/bonbons.json: ein neuer Spielstand (neuer Run, neue ROM) kann sie wieder bekommen,
derselbe nur einmal.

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
        return b + GENERAL_PT + 0xB4C        # allgemeiner Block + Medizin-Tasche (Bälle liegen bei +0xCEC)
    if game in ("hg", "ss"):
        return b + 0xB74
    return None


SUPPORTED = ("platin", "hg", "ss")
GENERAL_PT = 0xD5D8          # Platin: Beginn des allgemeinen Blocks relativ zu save_base (Team-Struktur bei +0x98)
OLD_WRONG_PT = 0xD5D0 + 0xB4C   # bis 0.6.3 hier falsch geschrieben (Post-Tasche) – wird aufgeräumt
KEY_VER = ":2"               # Einträge aus der fehlerhaften Version zählen nicht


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


def given(game, tid):
    return bool(tid) and f"{game}:{tid:08X}{KEY_VER}" in _given()


def give(reader, game, tid, again=False):
    """Im Spiel-Thread aufrufen. Gibt (ok, Meldung) zurück. again=True: auch wenn es schon welche gab
    (nach Rückfrage im Tracker) – füllt wieder auf 999 auf."""
    if game not in SUPPORTED or not hasattr(reader, "write"):
        return False, "Geht bisher nur in Platin, HeartGold und SoulSilver."
    if not tid:
        return False, "Noch kein Spielstand im Spiel."
    if given(game, tid) and not again:
        return False, "Für diesen Spielstand gab es die Sonderbonbons schon."
    if reader.in_battle():
        return False, "Bitte erst nach dem Kampf."
    if not reader.party():
        return False, "Erst wenn du ein Pokémon im Team hast."
    addr = _pocket(reader, game)
    if not addr:
        return False, "Spielstand nicht gefunden."
    raw = reader.read(addr, SLOTS * 4)
    items = [struct.unpack_from("<HH", raw, i * 4) for i in range(SLOTS)]
    if not all(0 <= it < 1000 and q <= 999 for it, q in items):
        return False, "Die Medizin-Tasche sieht unerwartet aus – lieber nichts geändert."
    slot = next((i for i, (it, _) in enumerate(items) if it == RARE_CANDY), None)
    if slot is None:
        slot = next((i for i, (it, _) in enumerate(items) if it == 0), None)
    if slot is None:
        return False, "Die Medizin-Tasche ist voll."
    reader.write(addr + slot * 4, struct.pack("<HH", RARE_CANDY, AMOUNT))
    if reader.read(addr + slot * 4, 4) != struct.pack("<HH", RARE_CANDY, AMOUNT):
        return False, "Schreiben hat nicht geklappt."
    was = given(game, tid)
    _mark(f"{game}:{tid:08X}{KEY_VER}")
    if game == "platin":                      # Rest aus der fehlerhaften Version entfernen
        b = reader.save_base()
        wrong = b + OLD_WRONG_PT
        if b and reader.read(wrong, 4) == struct.pack("<HH", RARE_CANDY, AMOUNT):
            reader.write(wrong, b"\0\0\0\0")
    return True, (f"Wieder auf {AMOUNT} Sonderbonbons aufgefüllt." if was else
                  f"{AMOUNT} Sonderbonbons liegen in der Medizin-Tasche.")
