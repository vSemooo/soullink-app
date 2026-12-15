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
    if game == "b2":
        return b + B2_MEDICINE                # Gen 5: Spielstand im RAM wie in der Datei aufgebaut
    return None


SUPPORTED = ("platin", "hg", "ss", "b2", "e", "fr", "lg", "x", "y", "or", "as", "us", "um")
GBA = ("e", "fr", "lg")
B2_ITEMS, B2_ITEMS_N = 0x18400, 310      # Schwarz 2: Item-Tasche (hier liegen in Gen 5 auch die Bälle)
B2_MEDICINE, B2_MEDICINE_N = 0x18BD8, 48
USUM_ITEMS, USUM_MEDICINE, USUM_MED_N = 0x33011934, 0x330124A8, 64   # feste Adressen (Abzüge 11.12./15.12.)
G6_MEDICINE = {"x": (0x968, 48), "y": (0x968, 48), "or": (0x970, 51), "as": (0x970, 51)}   # ab Beutel-Anfang
GBA_CANDY = 68               # Gen 3: Sonderbonbon (Item-Tasche, Mengen mit Schlüssel verschlüsselt, max. 99)
GBA_MAX = 99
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


def _give_gba(reader, game, tid, again):
    s1 = reader._save1()
    key = reader.bag_key()
    if not s1 or key is None:
        return False, "Spielstand nicht gefunden."
    addr, n = s1 + reader.ITEMS_OFF, reader.ITEMS_N
    raw = reader.read(addr, n * 4)
    items = [(struct.unpack_from("<H", raw, i * 4)[0], struct.unpack_from("<H", raw, i * 4 + 2)[0] ^ key)
             for i in range(n)]
    if not all(it < 400 and (it == 0 or 1 <= q <= 999) for it, q in items):
        return False, "Die Item-Tasche sieht unerwartet aus – lieber nichts geändert."
    # Gegenprobe: die Ball-Tasche muss mit demselben Schlüssel sinnvolle Mengen ergeben
    braw = reader.read(s1 + reader.BALLS_OFF, reader.BALLS_N * 4)
    for i in range(reader.BALLS_N):
        it, q = struct.unpack_from("<HH", braw, i * 4)
        if it and not (1 <= it <= 12 and 1 <= (q ^ key) <= 999):
            return False, "Spielstand-Position unsicher – lieber nichts geändert."
    slot = next((i for i, (it, _) in enumerate(items) if it == GBA_CANDY), None)
    if slot is None:
        slot = next((i for i, (it, _) in enumerate(items) if it == 0), None)
    if slot is None:
        return False, "Die Item-Tasche ist voll."
    data = struct.pack("<HH", GBA_CANDY, GBA_MAX ^ key)
    try:
        reader.write(addr + slot * 4, data)
    except OSError as ex:
        return False, str(ex)
    if reader.read(addr + slot * 4, 4) != data:
        return False, "Schreiben hat nicht geklappt."
    was = given(game, tid)
    _mark(f"{game}:{tid:08X}{KEY_VER}")
    return True, (f"Wieder auf {GBA_MAX} Sonderbonbons aufgefüllt." if was else
                  f"{GBA_MAX} Sonderbonbons liegen in der Item-Tasche (mehr als 99 geht in Gen 3 nicht).")


def _give_3ds(reader, game, tid, again):
    if not getattr(reader, "BAG_ITEMS", None):
        return False, "Für dieses Spiel ist die Lage des Beutels noch nicht bekannt."
    off, n = G6_MEDICINE[game]
    addr = reader.BAG_ITEMS + off
    raw = reader.read(addr, n * 4)
    items = [struct.unpack_from("<HH", raw, i * 4) for i in range(n)]
    if not all(it < 800 and (it == 0 or 1 <= q <= 999) for it, q in items):
        return False, "Die Medizin-Tasche sieht unerwartet aus – lieber nichts geändert."
    iraw = reader.read(reader.BAG_ITEMS, 310 * 4)           # Gegenprobe: Item-Tasche
    its = [struct.unpack_from("<HH", iraw, i * 4) for i in range(310)]
    if not all(it < 800 and (it == 0 or 1 <= q <= 999) for it, q in its):
        return False, "Spielstand-Position unsicher – lieber nichts geändert."
    slot = next((i for i, (it, _) in enumerate(items) if it == RARE_CANDY), None)
    if slot is None:
        slot = next((i for i, (it, _) in enumerate(items) if it == 0), None)
    if slot is None:
        return False, "Die Medizin-Tasche ist voll."
    data = struct.pack("<HH", RARE_CANDY, AMOUNT)
    try:
        reader.write(addr + slot * 4, data)
    except OSError as ex:
        return False, str(ex)
    was = given(game, tid)
    _mark(f"{game}:{tid:08X}{KEY_VER}")
    return True, (f"Wieder auf {AMOUNT} Sonderbonbons aufgefüllt." if was else
                  f"{AMOUNT} Sonderbonbons liegen in der Medizin-Tasche.")


def _give_usum(reader, game, tid, again):
    """Gen 7: jeder Eintrag ist ein u32 (Bits 0–9 Item, 10–19 Menge, darüber Merker wie „neu“)."""
    def dec(v):
        return v & 0x3FF, (v >> 10) & 0x3FF
    raw = reader.read(USUM_MEDICINE, USUM_MED_N * 4)
    vals = list(struct.unpack("<%dI" % USUM_MED_N, raw))
    if not all(v == 0 or (1 <= dec(v)[0] < 1000 and 1 <= dec(v)[1] <= 999) for v in vals):
        return False, "Die Medizin-Tasche sieht unerwartet aus – lieber nichts geändert."
    iraw = reader.read(USUM_ITEMS, 64 * 4)                      # Gegenprobe: Item-Tasche
    if not all(v == 0 or (1 <= dec(v)[0] < 1000 and 1 <= dec(v)[1] <= 999)
               for v in struct.unpack("<64I", iraw)):
        return False, "Spielstand-Position unsicher – lieber nichts geändert."
    slot = next((i for i, v in enumerate(vals) if v and dec(v)[0] == RARE_CANDY), None)
    if slot is not None:
        new = (vals[slot] & ~(0x3FF << 10)) | (AMOUNT << 10)
    else:
        slot = next((i for i, v in enumerate(vals) if v == 0), None)
        if slot is None:
            return False, "Die Medizin-Tasche ist voll."
        new = RARE_CANDY | (AMOUNT << 10)
    try:
        reader.write(USUM_MEDICINE + slot * 4, struct.pack("<I", new))
    except OSError as ex:
        return False, str(ex)
    was = given(game, tid)
    _mark(f"{game}:{tid:08X}{KEY_VER}")
    return True, (f"Wieder auf {AMOUNT} Sonderbonbons aufgefüllt." if was else
                  f"{AMOUNT} Sonderbonbons liegen in der Medizin-Tasche.")


def give(reader, game, tid, again=False):
    """Im Spiel-Thread aufrufen. Gibt (ok, Meldung) zurück. again=True: auch wenn es schon welche gab
    (nach Rückfrage im Tracker) – füllt wieder auf 999 auf."""
    if game not in SUPPORTED or not hasattr(reader, "write"):
        return False, "Geht in diesem Spiel noch nicht."
    if not tid:
        return False, "Noch kein Spielstand im Spiel."
    if given(game, tid) and not again:
        return False, "Für diesen Spielstand gab es die Sonderbonbons schon."
    if reader.in_battle():
        return False, "Bitte erst nach dem Kampf."
    if not reader.party():
        return False, "Erst wenn du ein Pokémon im Team hast."
    if game in GBA:
        return _give_gba(reader, game, tid, again)
    if game in G6_MEDICINE:
        return _give_3ds(reader, game, tid, again)
    if game in ("us", "um"):
        return _give_usum(reader, game, tid, again)
    addr = _pocket(reader, game)
    if not addr:
        return False, "Spielstand nicht gefunden."
    slots = B2_MEDICINE_N if game == "b2" else SLOTS
    raw = reader.read(addr, slots * 4)
    items = [struct.unpack_from("<HH", raw, i * 4) for i in range(slots)]
    if not all(0 <= it < 1000 and q <= 999 for it, q in items):
        return False, "Die Medizin-Tasche sieht unerwartet aus – lieber nichts geändert."
    if game == "b2":                          # Gegenprobe: Item-Tasche muss auch wie eine Tasche aussehen
        b = reader.save_base()
        iraw = reader.read(b + B2_ITEMS, B2_ITEMS_N * 4)
        its = [struct.unpack_from("<HH", iraw, i * 4) for i in range(B2_ITEMS_N)]
        if not all(it < 700 and (it == 0 or 1 <= q <= 999) for it, q in its):
            return False, "Spielstand-Position unsicher – lieber nichts geändert."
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
