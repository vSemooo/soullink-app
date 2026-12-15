"""Speicher-Auswertung für Pokémon HeartGold / SoulSilver (DE, IPKD / IPGD) über melonDS.

Gleiche Schnittstelle wie PlatinReader. Adressen aus Abzügen der deutschen SoulSilver-Version ermittelt
(Dez. 2026), Strukturen laut pokeheartgold (pret):
  Zeiger auf den Spielstand 0x02111860; Team = Spielstand + 0xA0, Trainerpass davor
  (Name +0x74, ID +0x84, Geld +0x88, Johto-Orden +0x8E, Spiel durch +0x91 Bit 0, Kanto-Orden +0x93),
  Ball-Tasche +0xD14 (24 Plätze), aktuelle Karte +0x1244, Boxen ab +0xF710 (18 × 0x1000, je 30 × 136 Byte).
  Geladene Code-Module ab 0x021D0D98, Kampf-Modul = 12.
  Kampf-Übergabe (BattleSetup): Typ 0x00, Teams 0x04…, Ergebnis 0x14, Kartenabschnitt 0x154, Karte 0x158,
  Sonderkennzeichen 0x18C.
"""
import struct

from pkm4 import decode
from platin_mem import PlatinReader, RAM_LO, RAM_HI, u32

SAVE_PTR = 0x02111860
OFF_PARTY = 0xA0
OFF_NAME, OFF_TID, OFF_MONEY = 0x74, 0x84, 0x88
OFF_JOHTO, OFF_CLEAR, OFF_KANTO = 0x8E, 0x91, 0x93
OFF_BALLS, N_BALLS = 0xD14, 24
OFF_MAP = 0x1244
OFF_BOXES, BOX_STRIDE, NUM_BOXES, BOX_SLOTS, BOX_MON = 0xF710, 0x1000, 18, 30, 136
OVERLAY_TABLE, OVERLAY_BATTLE = 0x021D0D90, 12

# Feste Begegnungen ohne Legendären-Kennzeichen: (Kartenabschnitt, Level)
STATICS_HGSS = {
    (184, 20),   # Mogelbaum, Route 36
    (135, 30),   # rotes Garados, See des Zorns
    (159, 50),   # Relaxo vor DIGDAs Höhle (Route 11)
    (197, 50),   # … falls der Kampf schon zur Höhle zählt
    (210, 20),   # Lapras, Einheitstunnel (freitags)
    (213, 23),   # Lektrobal, Rocket-Versteck
}


class HGSSReader(PlatinReader):
    game = "hg"

    def __init__(self, read, game="hg"):
        super().__init__(read)
        self.game = game
        self.STATICS = STATICS_HGSS

    # ---------- Grunddaten ----------
    def valid(self):
        return self.read(0x023FFE00, 16)[12:15] in (b"IPK", b"IPG")

    def save_base(self):
        p = u32(self.read(SAVE_PTR, 4))
        if not RAM_LO <= p < RAM_HI - 0x30000:
            return None
        return p if self._party_ok(p) else None

    def _party_ok(self, base, need_trainer=False):
        try:
            raw = self.read(base + OFF_PARTY, 8 + 236)
            t = self.read(base + OFF_NAME, 0x20)
        except Exception:
            return False
        mx, cnt = struct.unpack_from("<II", raw, 0)
        if mx != 6 or cnt > 6:
            return False
        if cnt and decode(raw[8:8 + 236]) is None:
            return False
        name = struct.unpack_from("<8H", t, 0)
        if cnt == 0 and (0xFFFF not in name or name[0] in (0, 0xFFFF) or u32(t, 0x14) > 999999):
            return False
        return True

    def party(self):
        b = self.save_base()
        return self.read_party_at(b + OFF_PARTY) if b else None

    def boxes(self):
        b = self.save_base()
        if not b:
            return None
        raw = self.read(b + OFF_BOXES, NUM_BOXES * BOX_STRIDE)
        out = []
        for bx in range(NUM_BOXES):
            for s in range(BOX_SLOTS):
                o = bx * BOX_STRIDE + s * BOX_MON
                chunk = raw[o:o + BOX_MON]
                if chunk[:4] == b"\0\0\0\0" and chunk[6:8] == b"\0\0":
                    continue
                m = decode(chunk, party=False)
                if m:
                    m["box"], m["slot"] = bx, s
                    out.append(m)
        return out

    def trainer_id(self):
        b = self.save_base()
        if not b:
            return None
        return u32(self.read(b + OFF_TID, 4)) or None

    def has_balls(self):
        b = self.save_base()
        if not b:
            return None
        raw = self.read(b + OFF_BALLS, N_BALLS * 4)
        return any(struct.unpack_from("<HH", raw, i * 4)[1] for i in range(N_BALLS)
                   if 1 <= struct.unpack_from("<H", raw, i * 4)[0] <= 600)

    def tutorial_done(self):
        """Hausregel HGSS: die Challenge beginnt mit den ersten Pokébällen."""
        return self.has_balls()

    def badges(self):
        """Johto- + Kanto-Orden zusammen (0–16)."""
        b = self.save_base()
        if not b:
            return None
        j, k = self.read(b + OFF_JOHTO, 1)[0], self.read(b + OFF_KANTO, 1)[0]
        return bin(j).count("1") + bin(k).count("1")

    def badge_mask(self):
        """Welche Orden genau: Bit 0–7 Johto (Falk … Sandra), Bit 8–15 Kanto (Rocko … Blau)."""
        b = self.save_base()
        if not b:
            return None
        return self.read(b + OFF_JOHTO, 1)[0] | (self.read(b + OFF_KANTO, 1)[0] << 8)

    def champion(self):
        """Top Vier / Siegfried besiegt (Ruhmeshalle)?"""
        b = self.save_base()
        return bool(self.read(b + OFF_CLEAR, 1)[0] & 1) if b else None

    def location(self):
        b = self.save_base()
        if not b:
            return None
        m = struct.unpack("<i", self.read(b + OFF_MAP, 4))[0]
        return {"map": m} if 0 <= m < 600 else None

    def in_battle(self):
        t = self.read(OVERLAY_TABLE, 12 * 8)
        return any(struct.unpack_from("<II", t, i * 8) == (OVERLAY_BATTLE, 1) for i in range(12))

    # ---------- Kampf ----------
    def read_dto(self, addr):
        d = self.read(addr, 0x190)
        btype, p0, p1, p2, p3, result = struct.unpack_from("<IIIIII", d, 0)
        return {
            "type": btype,
            "player": self.read_party_at(p0),
            "enemy": self.read_party_at(p1),
            "enemy2": self.read_party_at(p3) if btype & 2 else None,
            "result": result,
            "map": u32(d, 0x158),
            "label": u32(d, 0x154),
            "status": u32(d, 0x18C),
        }
