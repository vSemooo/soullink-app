"""Soul-Link-Nuzlocke-Logik: verarbeitet Ereignisse beider Spieler zu einem gemeinsamen Spielstand."""
import time
import uuid

FINAL_FAIL = {"besiegt", "geflohen", "gegner_geflohen", "verloren", "unentschieden", "unbekannt"}
STARTER_LABEL = -1          # eigenes "Gebiet" für die Starter
DEFAULT_SETTINGS = {
    "first_only": True,     # nur die erste Begegnung pro Gebiet zählt
    "dupes": True,          # Dupes-Klausel (Entwicklungslinie bereits gefangen -> zählt nicht)
    "shiny": True,          # Shiny-Klausel (Shinys verbrauchen das Gebiet nicht, dürfen extra gefangen werden)
    "team_sync": True,      # verbundene Partner müssen beide im Team oder beide in der Box sein
    "statics_separate": True,  # Statics/Legendäre/Umherstreifer: eigenes Gebiet, verbrauchen das normale nicht
    "level_cap": True,      # Level-Cap bis zur nächsten Arena
    "late_start": True,     # Challenge beginnt erst mit der ersten wilden Begegnung (Rivalenkampf zählt nicht)
    "dupes_partner": True,  # Dupes-Klausel zählt auch die Fänge des Partners
    "dupes_failed": True,   # Dupes-Klausel zählt auch besiegte/verpasste Begegnungen (Hausregel)
    "faint_safety": True,   # Pokémon mit 0 KP im Team gilt als tot, auch wenn der Live-K.O. verpasst wurde
}
STATIC_BASE, ROAMER_BASE, EGG_BASE = 1000, 2000, 100000
GIFT_BASE = 200000       # Geschenk als eigenes Gebiet: GIFT_BASE + Fangort
SETTINGS_VERSION = 3


def new_state(solo=False):
    return {"version": 1, "created": time.time(), "settings": dict(DEFAULT_SETTINGS), "solo": solo,
            "players": {}, "areas": {}, "log": [], "prompts": [], "gameover": None, "seq": 0}


SLOTS = ("p1", "p2", "p3", "p4")


def area_empty(a):
    return not any(a.get(k) for k in SLOTS) and not a.get("extra")


class Run:
    def __init__(self, state, gamedata):
        self.s = state
        self.g = gamedata
        for k, v in DEFAULT_SETTINGS.items():
            self.s["settings"].setdefault(k, v)
        if self.s.get("settings_v", 1) < SETTINGS_VERSION:
            # v2: Partner-Dupes immer an, Typ-Regel gestrichen
            self.s["settings"]["dupes_partner"] = True
            self.s["settings"].pop("type_clause", None)
            # v3: Dupes zählen auch besiegte/verpasste Begegnungen
            self.s["settings"]["dupes_failed"] = True
            self.s["settings_v"] = SETTINGS_VERSION

    # ------------------------------------------------------------ Hilfen
    def loc_name(self, label):
        if label == STARTER_LABEL:
            return "Starter"
        if label == -2:
            return "Ignoriert"
        if label >= GIFT_BASE:
            lab = label - GIFT_BASE
            locs = self.g["locations"]
            return f"Geschenk ({locs[lab]})" if 0 < lab < len(locs) and locs[lab] else "Geschenk"
        if label >= EGG_BASE:
            return self.egg_name(label - EGG_BASE)
        if label >= ROAMER_BASE:
            n = sum(1 for a in self.s["areas"].values() if ROAMER_BASE <= a["label"] < EGG_BASE) + 1
            return f"Umherstreifer {n}"
        if label >= STATIC_BASE:
            return f"{self.loc_name(label - STATIC_BASE)} (Static)"
        locs = self.g["locations"]
        return locs[label] if 0 <= label < len(locs) else f"Gebiet {label}"

    def label_for_map(self, mapid):
        ml = self.g["map_label"]
        return ml[mapid] if mapid is not None and 0 <= mapid < len(ml) else None

    def species_name(self, sp):
        if not sp:
            return "unbekannt"
        names = self.g["species"]
        return names[sp] if 0 < sp < len(names) else f"#{sp}"

    def log(self, slot, text):
        self.s["log"].append({"t": time.time(), "slot": slot, "text": text})
        del self.s["log"][:-300]

    def pname(self, slot):
        return self.s["players"].get(slot, {}).get("name", "dein Partner")

    def slot_for(self, name):
        for k, p in self.s["players"].items():
            if p["name"].lower() == name.lower():
                return k
        host = (self.s.get("host") or "").lower()
        seat = (self.s.get("seats") or {}).get(name.lower())      # 2 vs 2: vom Host festgelegte Plätze
        if seat in SLOTS and seat not in self.s["players"] and not self.s.get("solo"):
            self.s["players"][seat] = {"name": name, "team": [], "seen": 0, "map": None, "battle": None}
            self.log(seat, f"{name} ist dem Run beigetreten.")
            return seat
        if host and not self.s.get("solo"):
            pl = self.s["players"]
            slots = self.slots()
            if name.lower() == host:
                # Host kommt nach den Partnern: alle eine Stelle nach hinten, solange der Run noch leer ist
                if "p1" in pl and not self.s.get("areas") and not self.s.get("seats"):
                    free = next((k for k in slots if k not in pl), None)
                    if free:
                        order_ = list(slots)
                        for i in range(order_.index(free), 0, -1):
                            if order_[i - 1] in pl:
                                pl[order_[i]] = pl.pop(order_[i - 1])
                        for e in self.s["log"]:
                            if e.get("slot") in order_[:order_.index(free)]:
                                e["slot"] = order_[order_.index(e["slot"]) + 1]
                order = slots
            else:
                order = tuple(k for k in slots if k != "p1") if "p1" not in pl else slots
            taken = set((self.s.get("seats") or {}).values())
            order = tuple(k for k in order if k not in taken) + tuple(k for k in order if k in taken)
            for k in order:
                if k not in pl:
                    pl[k] = {"name": name, "team": [], "seen": 0, "map": None, "battle": None}
                    self.log(k, f"{name} ist dem Run beigetreten.")
                    return k
            return None
        for k in (("p1",) if self.s.get("solo") else self.slots()):
            if k not in self.s["players"]:
                self.s["players"][k] = {"name": name, "team": [], "seen": 0, "map": None, "battle": None}
                self.log(k, f"{name} ist dem Run beigetreten.")
                return k
        return None

    def canon(self, label):
        """Gleich benannte Orte (Schwarz 2 hat viele doppelt) zählen als ein Gebiet."""
        if label is None:
            return None
        cm = getattr(self, "_canon", None)
        if cm is None:
            cm, seen = {}, {}
            for i, n in enumerate(self.g.get("locations", [])):
                cm[i] = seen.setdefault(n, i)
            self._canon = cm
        if 0 <= label < STATIC_BASE:
            return cm.get(label, label)
        if STATIC_BASE <= label < ROAMER_BASE:
            return STATIC_BASE + cm.get(label - STATIC_BASE, label - STATIC_BASE)
        return label

    def area(self, label, create=True):
        label = self.canon(label)
        key = str(label)
        a = self.s["areas"].get(key)
        if a is None and create:
            self.s["seq"] += 1
            a = {"label": label, "name": self.loc_name(label), "order": self.s["seq"],
                 "p1": None, "p2": None, **{k: None for k in self.slots()[2:]}, "extra": [], "override": None}
            self.s["areas"][key] = a
        return a

    @staticmethod
    def other(slot):
        return "p2" if slot == "p1" else "p1"

    def nmax(self):
        """Wie viele Spieler hat dieser Run? Solo 1, Soul Link 2 bis 4 (Einstellung des Hosts)."""
        if self.s.get("solo"):
            return 1
        try:
            n = int(self.s.get("max_players") or 2)
        except (TypeError, ValueError):
            n = 2
        if self.s.get("vs"):
            return 4
        n = max(n, len([k for k in self.s.get("players", {}) if k in SLOTS]))   # nie weniger als schon da sind
        return max(2, min(4, n))

    def slots(self):
        return SLOTS[:self.nmax()]

    def vs(self):
        """2 vs 2: zwei Teams (p1+p2 gegen p3+p4), Seelenband nur innerhalb des Teams."""
        return bool(self.s.get("vs")) and not self.s.get("solo")

    def teams(self):
        return [("p1", "p2"), ("p3", "p4")] if self.vs() else [tuple(self.slots())]

    def team(self, slot):
        return next((t for t in self.teams() if slot in t), (slot,))

    def others(self, slot):
        """Alle Seelenband-Partner dieses Spielers (bei 2 Spielern genau einer, bei 2 vs 2 der Teampartner)."""
        return [k for k in self.team(slot) if k != slot]

    def slot_of(self, name):
        """Platz eines Spielers, ohne ihn neu einzutragen."""
        return next((k for k, p in self.s["players"].items() if p.get("name", "").lower() == (name or "").lower()), None)

    def team_reset(self, i):
        """2 vs 2: ein Team startet neu (neue ROMs, neuer Spielstand) – seine Einträge weg, das andere Team bleibt."""
        t = self.teams()[i]
        for lab in list(self.s["areas"]):
            a = self.s["areas"][lab]
            for k in t:
                a[k] = None
            a["extra"] = [x for x in a.get("extra", []) if x.get("slot") not in t]
            if area_empty(a):
                del self.s["areas"][lab]
        for k in t:
            if k in self.s["players"]:
                self.s["players"][k] = {"name": self.s["players"][k]["name"], "team": [], "seen": 0, "map": None, "battle": None}
        self.s["prompts"] = [x for x in self.s.get("prompts", []) if x.get("slot") not in t]
        go = self.s.get("gameover")
        if go and go.get("slot") in t:
            self.s["gameover"] = None
        if (self.s.get("new_save") or {}).get("slot") in t:
            self.s["new_save"] = None
        rs = self.s.setdefault("restarts", [0, 0])
        rs[i] += 1
        self.log(None, f"🔄 Team {self.team_name(i)} startet neu ({rs[i]}. Neustart) – das andere Team spielt weiter.")

    def team_name(self, i):
        t = self.teams()[i]
        return " & ".join(self.s["players"].get(k, {}).get("name", "?") for k in t)

    def vs_check(self):
        """Wettrennen: das Team, dessen Spieler alle den Champ besiegt haben, gewinnt (das erste zählt).
        Fällt ein Team aus (Game Over), gewinnt das andere."""
        if not self.vs() or self.s.get("vs_win"):
            return
        pl = self.s["players"]
        go = self.s.get("gameover")
        for i, t in enumerate(self.teams()):
            if all(k in pl and pl[k].get("champ") for k in t):
                self.s["vs_win"] = {"team": i, "t": time.time(), "why": "champ"}
                self.log(None, f"🏆 Team {self.team_name(i)} hat zuerst den Champ besiegt und gewinnt das Rennen!")
                return
        # Game Over entscheidet nichts: das Team startet einfach neu (team_reset), das Rennen läuft weiter

    def names_of(self, slots):
        known = [self.pname(k) for k in slots if k in self.s.get("players", {})]
        unk = len(slots) - len(known)
        if unk:
            known.append("dein Partner" if unk == 1 and not known else f"{unk} weitere Mitspieler" if unk > 1
                         else "ein weiterer Mitspieler")
        if len(known) <= 2:
            return " und ".join(known)
        return ", ".join(known[:-1]) + " und " + known[-1]

    def egg_name(self, loc):
        giver = (self.g.get("egg_givers") or {}).get(str(loc))
        if giver:
            return f"Ei von {giver}"
        locs = self.g["locations"]
        return f"Ei ({locs[loc]})" if 0 <= loc < len(locs) else "Ei"

    def add_egg(self, slot, mon, imported=False):
        """Ein geschlüpftes Ei als eigenes Gebiet 'Ei von …' eintragen (ohne Nachfrage)."""
        label = EGG_BASE + int(mon["egg"])
        a = self.area(label)
        e = self.make_enc(mon, "gefangen", gift=True, egg=True, imported=imported)
        if a.get(slot) is None:
            a[slot] = e
        else:
            a["extra"].append({"slot": slot, **e, "note": "weiteres Ei"})
        self.log(slot, f"{a['name']}: {e['name']} eingetragen.")

    def resolve_egg_prompts(self, slot, mons):
        """Offene 'ohne Wildkampf'-Meldungen, die eigentlich geschlüpfte Eier sind, automatisch eintragen."""
        if not self.s["prompts"]:
            return
        eggs = {m["pid"]: m for m in mons if m.get("egg") and not m.get("is_egg")}
        for pr in list(self.s["prompts"]):
            if pr.get("slot") == slot and pr.get("pid") in eggs:
                self.s["prompts"].remove(pr)
                self.add_egg(slot, {**pr.get("mon", {}), **eggs[pr["pid"]]})

    def gone(self, slot, e):
        """Eintrag gehört zu keinem Pokémon mehr in Team/Box (z. B. Spielstand neu geladen)."""
        p = self.s["players"].get(slot, {})
        if not e or e.get("dead") or e.get("manual") or not p.get("box"):
            return False
        pids = {m["pid"] for m in (p.get("team") or []) + (p.get("box") or [])}
        return e.get("pid") not in pids

    def fix_regifts(self, slot):
        """Bestehende Runs reparieren: Geschenk-Gebiet zeigt ein verschwundenes Pokémon, das echte steht als Zusatz."""
        for a in self.s["areas"].values():
            if a["label"] < GIFT_BASE or not self.gone(slot, a.get(slot)):
                continue
            for x in list(a["extra"]):
                if x.get("slot") == slot and x.get("note") == "weiteres Geschenk" and not self.gone(slot, x) \
                        and self.fam_of(x) == self.fam_of(a[slot]):
                    a["extra"].remove(x)
                    a[slot] = {k: v for k, v in x.items() if k not in ("slot", "note")}
                    self.log(slot, f"{a['name']}: {a[slot]['name']} neu zugeordnet (vorheriges Geschenk gibt es "
                                   f"im Spielstand nicht mehr).")
                    break

    def extra_of(self, pid, slot):
        """(Gebiet, Eintrag), wenn das Pokémon nur als Zusatz („weitere Begegnung“ o. ä.) gefangen eingetragen ist."""
        for a in self.s["areas"].values():
            for x in a.get("extra", []):
                if x.get("pid") == pid and x.get("slot") == slot and x.get("result") == "gefangen":
                    return a, x
        return None, None

    def free_mon(self, slot, m):
        """Gehört das Pokémon noch keinem Gebiet richtig (gar nicht oder nur als Zusatz-Eintrag)?"""
        a, sl = self.find_pid(m["pid"])
        return a is None or (sl is None and self.extra_of(m["pid"], slot)[0] is not None)

    def take_extra(self, slot, pid):
        """Zusatz-Eintrag entfernen und als echten Eintrag zurückgeben (für das von Hand gewählte Gebiet)."""
        a, x = self.extra_of(pid, slot)
        if not a:
            return None
        a["extra"].remove(x)
        return {k: v for k, v in x.items() if k not in ("slot", "note")}

    def unassigned_match(self, slot, mon):
        """Ein Pokémon derselben Entwicklungslinie aus Team/Box, das noch keinem Gebiet (richtig) gehört."""
        p = self.s["players"].get(slot, {})
        fam = self.fam_of(mon)
        for m in (p.get("team") or []) + (p.get("box") or []):
            if m.get("is_egg") or not m.get("species"):
                continue
            if self.free_mon(slot, m) and self.fam_of(m) == fam:
                return m
        return None

    def link_manual(self, slot, mons):
        """Nachgetragene Begegnungen mit dem echten Pokémon verbinden (sonst: 'keinem Gebiet zugeordnet'
        bzw. der echte Fang landet als 'weitere Begegnung')."""
        for a in self.s["areas"].values():
            e = a.get(slot)
            if not e or not e.get("manual") or e.get("linked") or e.get("result") != "gefangen":
                continue
            fam = self.fam_of(e)
            # a) der echte Fang steht schon als 'weitere Begegnung' im selben Gebiet -> der zählt
            for x in list(a["extra"]):
                if x.get("slot") == slot and x.get("note") == "weitere Begegnung" and x.get("result") == "gefangen" \
                        and self.fam_of(x) == fam:
                    a["extra"].remove(x)
                    real = {k: v for k, v in x.items() if k not in ("slot", "note")}
                    real.update(dead=e["dead"], dead_cause=e["dead_cause"])
                    a[slot] = real
                    self.log(slot, f"{a['name']}: nachgetragener Eintrag mit dem echten Fang {real['name']} verbunden.")
                    break
            else:
                # b) passendes Pokémon im Team/in der Box, das noch keinem Gebiet gehört
                for m in mons:
                    if m.get("is_egg") or not self.free_mon(slot, m) or self.fam_of(m) != fam:
                        continue
                    real = self.take_extra(slot, m["pid"])
                    if real:            # echter Fang stand woanders als „weitere Begegnung“ -> hierher
                        real.update(dead=e["dead"], dead_cause=e["dead_cause"])
                        a[slot] = real
                        self.log(slot, f"{a['name']}: nachgetragener Eintrag mit dem echten Fang {real['name']} "
                                       f"verbunden.")
                        break
                    e["pid"], e["linked"] = m["pid"], True
                    self.log(slot, f"{a['name']}: nachgetragenes {e['name']} mit {self.species_name(m['species'])} "
                                   f"aus Team/Box verbunden.")
                    break

    def is_enc_loc(self, label):
        locs = self.g.get("enc_locations") or []
        return label is not None and (self.canon(label) in {self.canon(x) for x in locs})

    def auto_assign(self, slot, mons, gift=False):
        """Pokémon ohne Gebiet selbst eintragen: Ei -> „Ei von …“, gefangen -> Fangort, sonst Geschenk-Gebiet.
        Außerdem: Fang mit von Hand gewähltem Gebiet, der laut Fangort woanders war -> ins richtige Gebiet."""
        n = 0
        for m in mons:
            if not m or m.get("is_egg") or not m.get("species"):
                continue
            met = m.get("met")
            a, sl = self.find_pid(m["pid"])
            if a is not None:
                e = a.get(sl) if sl else None
                if (e and e.get("from_here") and e.get("result") == "gefangen" and met and self.is_enc_loc(met)
                        and self.canon(met) != a["label"]):
                    b = self.area(met)
                    if b.get(sl) is None:
                        a[sl] = None
                        e.pop("from_here", None)
                        b[sl] = e
                        self.log(sl, f"{e['name']}: laut Fangort in {b['name']} gefangen, nicht in {a['name']} – "
                                     f"verschoben.")
                        if area_empty(a):
                            self.s["areas"].pop(str(a["label"]), None)
                continue
            if any(pr.get("pid") == m["pid"] for pr in self.s["prompts"]):
                self.s["prompts"] = [pr for pr in self.s["prompts"] if pr.get("pid") != m["pid"]]
            if m["pid"] in (self.s["players"].get(slot, {}).get("horde_pids") or []):
                # Aus einer Horde gefangen: zählt nach euren Regeln nie
                b = self.area(met if met and self.is_enc_loc(met) else GIFT_BASE + (met or 0))
                e = self.make_enc(m, "gefangen", imported=True)
                b["extra"].append({"slot": slot, **e, "note": "Horde – zählt nicht"})
                self.log(slot, f"{e['name']} stammt aus einer Horde ({b['name']}) – zählt nicht.")
                n += 1
                continue
            if m.get("egg"):
                self.add_egg(slot, m, imported=True)
                n += 1
                continue
            if not gift and met and self.is_enc_loc(met) and m.get("enc_type") not in self.ENC_GIFT:
                b = self.area(met)
                e = self.make_enc(m, "gefangen", imported=True)
                if b.get(slot) is None:
                    b[slot] = e
                    self.log(slot, f"{e['name']} nach Fangort eingetragen: {b['name']}.")
                else:
                    b["extra"].append({"slot": slot, **e, "note": "Fangort – bitte prüfen"})
                    self.log(slot, f"{e['name']} (Fangort {b['name']}): Gebiet war schon belegt – bitte prüfen.")
            else:
                b = self.area(GIFT_BASE + (met or 0))
                e = self.make_enc(m, "gefangen", gift=True, imported=True)
                if b.get(slot) is None:
                    b[slot] = e
                elif self.gone(slot, b[slot]) and self.fam_of(b[slot]) == self.fam_of(e):
                    b[slot] = e        # Spielstand neu geladen und Geschenk nochmal bekommen
                else:
                    b["extra"].append({"slot": slot, **e, "note": "weiteres Geschenk"})
                self.log(slot, f"{e['name']} als Geschenk eingetragen: {b['name']}.")
            n += 1
        if n:
            self._partner_effects_all()
        return n

    def live_pairs(self, slot):
        """Gebiete, deren Seelenband-Paar gerade lebt (beide gefangen, keiner tot) – Kandidaten für den Shiny-Tausch."""
        out = []
        for a in self.s["areas"].values():
            e = a.get(slot)
            if not e or e.get("dead") or e.get("result") != "gefangen":
                continue
            if not self.s.get("solo") and any(not o or o.get("dead") or o.get("result") != "gefangen"
                                              for o in (a.get(k) for k in self.others(slot))):
                continue
            out.append(a["label"])
        return out

    def ask_shiny_swap(self, slot, a, x):
        """Shiny-Regel: ein Shiny darf jedes Paar ersetzen, das es beim Fang gibt -> Spieler entscheidet."""
        cands = self.live_pairs(slot)
        self.log(slot, f"✨ {x['name']} (Shiny) gefangen! Es darf ein bestehendes Paar ersetzen.")
        if not cands:
            return
        self.s["prompts"].append({"id": f"shiny{x['pid']}", "kind": "shiny", "slot": slot, "pid": x["pid"],
                                  "label": a["label"], "mon": {"species": x["species"], "nick": x.get("nick")},
                                  "cands": cands, "t": time.time()})

    def shiny_swap(self, pr, target):
        slot = pr["slot"]
        src = self.s["areas"].get(str(pr["label"]))
        dst = self.s["areas"].get(str(target))
        if not src or not dst or target not in pr.get("cands", []):
            return {"error": "Dieses Paar gab es beim Fang nicht"}
        x = next((y for y in src["extra"] if y.get("pid") == pr["pid"] and y.get("slot") == slot), None)
        old = dst.get(slot)
        if not x or not old or old.get("dead"):
            return {"error": "Tausch nicht mehr möglich"}
        src["extra"].remove(x)
        dst["extra"].append({"slot": slot, **old, "note": "durch Shiny ersetzt"})
        dst[slot] = {k: v for k, v in x.items() if k not in ("slot", "note")}
        self.log(slot, f"✨ Shiny-Tausch: {dst[slot]['name']} ersetzt {old['name']} in {dst['name']} – "
                       f"{old['name']} zählt nicht mehr.")
        return {}

    def _partner_effects_all(self):
        for a in self.s["areas"].values():
            try:
                self._partner_effects(a)
            except Exception:
                pass

    def fix_caught(self, slot, mons):
        """Als Flucht/besiegt eingetragen, ist aber im Team/in der Box -> war ein Fang."""
        for m in mons:
            a, sl = self.find_pid(m.get("pid"))
            if a is None or sl != slot:
                continue
            e = a[sl]
            if e.get("result") in FINAL_FAIL and e.get("result") != "verloren":
                old = e["result"]
                e["result"] = "gefangen"
                self.log(slot, f"{e['name']} ({a['name']}) war als „{old}“ eingetragen, ist aber im Team/in der Box "
                               f"– automatisch auf gefangen korrigiert.")

    def find_pid(self, pid):
        for a in self.s["areas"].values():
            for slot in SLOTS:
                e = a.get(slot)
                if e and e.get("pid") == pid:
                    return a, slot
        for a in self.s["areas"].values():
            if any(x.get("pid") == pid for x in a.get("extra", [])):
                return a, None
        return None, None

    def fam_of(self, e):
        if e.get("fam") is not None:
            return e["fam"]
        fam = self.g["family"]
        return fam[e["species"]] if 0 <= e["species"] < len(fam) else e["species"]

    def owned_families(self, slot):
        st = self.s["settings"]
        slots = self.team(slot) if st.get("dupes_partner") else (slot,)
        out = set()
        for a in self.s["areas"].values():
            for sl in slots:
                e = a.get(sl)
                if not e or e.get("species", 0) <= 0:
                    continue
                if e.get("result") == "gefangen" or (st.get("dupes_failed") and e.get("result") != "laufend"):
                    out.add(self.fam_of(e))
        return out

    def tut_done(self, slot):
        """Fang-Tutorial (X/Y) schon erledigt? Einmal Bälle gesehen oder schon echte Gebiets-Begegnungen."""
        if self.s["players"].get(slot, {}).get("tut_done"):
            return True
        return any(a.get(slot) and a.get("label") != STARTER_LABEL and not a[slot].get("gift")
                   for a in self.s["areas"].values())

    def started(self, slot):
        """Hat die Nuzlocke-Challenge für diesen Spieler schon begonnen?"""
        if not self.s["settings"].get("late_start", True):
            return True
        if self.s["players"].get(slot, {}).get("started"):
            return True
        # ältere Runs: schon Gebiets-Begegnungen (außer Starter) -> Challenge läuft
        return any(a.get(slot) and a.get("label") != STARTER_LABEL and not a[slot].get("gift")
                   for a in self.s["areas"].values())

    def make_enc(self, mon, result, **kw):
        e = {"species": mon["species"], "name": self.species_name(mon["species"]), "level": mon.get("level"),
             "fam": mon.get("fam"),
             "pid": mon["pid"], "nick": mon.get("nick") or "", "types": mon.get("types"),
             "shiny": bool(mon.get("shiny")), "result": result, "dead": False, "dead_cause": "", "t": time.time()}
        e.update(kw)
        return e

    # ------------------------------------------------------------ Ereignisse
    def apply(self, name, ev):
        slot = self.slot_for(name)
        if slot is None:
            return {"error": "Dieser Nuzlocke ist für einen Spieler" if self.s.get("solo") else "Run ist voll"}
        p = self.s["players"][slot]
        p["seen"] = time.time()
        k = ev.get("kind")
        st = self.s["settings"]

        # ---- neuer Spielstand? (andere Trainer-ID als bisher in diesem Run)
        tid = ev.get("tid")
        pend = self.s.get("new_save")
        if tid:
            if not p.get("tid"):
                p["tid"] = tid
            elif tid == p["tid"]:
                if pend and pend.get("slot") == slot:
                    self.s["new_save"] = None
                    pend = None
                    self.log(slot, f"{p['name']} spielt wieder den Spielstand dieses Runs.")
            elif not self.started(slot) and not (pend and pend.get("slot") == slot):
                # Challenge hat für diesen Spieler noch nicht begonnen (z. B. direkt nach „Neuer Run“, als noch
                # kurz der alte Spielstand lief): neue Trainer-ID einfach übernehmen, nicht nachfragen
                p["tid"] = tid
                self.log(slot, f"Spielstand von {p['name']} für diesen Run übernommen.")
            elif not (pend and pend.get("slot") == slot and pend.get("new") == tid):
                pend = self.s["new_save"] = {"slot": slot, "name": p["name"], "old": p["tid"], "new": tid,
                                             "t": time.time()}
                self.log(slot, f"Neuer Spielstand bei {p['name']} erkannt (andere Trainer-ID) – bis zur "
                               f"Entscheidung trägt der Tracker für {p['name']} nichts ein.")
        if pend and pend.get("slot") == slot:
            if k == "status":
                p["battle"] = ev.get("battle")
                p["connected"] = ev.get("connected", True)
            return {}

        if k == "status":
            if "battle" in ev and not ev.get("battle"):
                pe = p.get("pending_enc")
                if pe:                       # Kampf vorbei, ohne dass ein Gebiet gewählt wurde: Gegner merken,
                    p["unplaced"] = {"pids": [m.get("pid") for m in pe.get("mons") or []], "t": time.time()}
                p["pending_enc"] = None      # damit ein Fang daraus nicht als Geschenk zählt
            if "battle" in ev and not ev.get("battle") and p.get("enc_now") and time.time() - p["enc_now"]["t"] > 15:
                p["enc_now"] = None      # Kampf längst vorbei (z. B. Tracker neu gestartet)
            if ev.get("badges") is not None:
                if p.get("badges") != ev["badges"] and p.get("badges_auto"):
                    self.log(slot, f"{ev['badges']} Orden erkannt.")
                p["badges"] = ev["badges"]
                p["badges_auto"] = True
            if ev.get("caps"):
                p["caps"] = ev["caps"]
            if ev.get("champ") is not None:
                p["champ"] = bool(ev["champ"])
            if ev.get("badge_mask") is not None:
                p["badge_mask"] = int(ev["badge_mask"])
            p["battle"] = ev.get("battle")
            if ev.get("map") is not None:
                p["map"] = ev["map"]
                p["label"] = self.label_for_map(ev["map"])
            p["connected"] = ev.get("connected", True)
            p["info"] = "" if p["connected"] else (ev.get("info") or "")
            return {}

        if k == "ort":
            p["map"] = ev["map"]
            p["label"] = self.label_for_map(ev["map"])
            return {}

        if k == "team":
            p["team"] = ev["mons"]
            if ev.get("otid") is not None:
                p["otid"] = ev["otid"]
            self.fix_caught(slot, [m for m in ev["mons"] if not m.get("is_egg")])
            self.link_manual(slot, ev["mons"] + (p.get("box") or []))
            self.fix_regifts(slot)
            self.resolve_egg_prompts(slot, ev["mons"])
            self._check_starter(slot, ev["mons"])
            if self.started(slot) or self.s["areas"]:
                self.auto_assign(slot, ev["mons"])
            self._sync_levels(slot, ev["mons"])
            if st.get("faint_safety", True) and not p.get("battle") and self.started(slot):
                for m in ev["mons"]:
                    if m.get("hp") == 0 and not m.get("is_egg"):
                        a, s2 = self.find_pid(m["pid"])
                        if a is not None and s2 is not None and not a[s2]["dead"]:
                            self.apply(name, {"kind": "ko", "mon": m})
            return {}

        if k == "begegnung_start" and ev.get("balls") is not None:
            p["tut_known"] = True
        if k == "begegnung_start" and ev.get("balls") is True:
            p["tut_done"] = True
        if k == "tutorial":
            p["tut_known"] = True
            if ev.get("done") and not p.get("tut_done"):
                p["tut_done"] = True
                if self.g.get("game") in ("e", "hg", "ss"):
                    self.log(slot, f"{p['name']}: erste Pokébälle erhalten – ab jetzt zählen wilde Begegnungen.")
                else:
                    self.log(slot, f"{p['name']}: Fang-Tutorial erkannt – ab jetzt zählen wilde Begegnungen.")
            if ev.get("done") and self.g.get("game") in ("e", "hg", "ss") and not self.started(slot) and st.get("late_start", True):
                p["started"] = True       # Smaragd (Hausregel): Start mit den ersten Pokébällen
                self.log(slot, f"Ab jetzt läuft die Nuzlocke-Challenge für {p['name']}.")
            return {}
        if k == "trainerkampf_start":
            p["fight"] = time.time()
            return {}
        if k == "trainerkampf_ende":
            p["fight"] = None
            p["fight_end"] = time.time()

            have_starter = (self.area(STARTER_LABEL, create=False) or {}).get(slot) or p.get("team")
            if not self.started(slot) and have_starter and st.get("late_start", True) and self.g.get("game") not in ("e", "hg", "ss"):
                p["started"] = True
                self.log(slot, f"Erster Trainerkampf vorbei – ab jetzt läuft die Nuzlocke-Challenge für {p['name']}.")
            return {}

        if k == "begegnung_start" and ev.get("partner") and ev.get("mons"):
            # Doppelkampf mit Begleiter (Silvana im Ewigwald usw.) zählt nicht (Hausregel)
            p["battle"] = {"label": ev.get("label"), "mons": ev.get("mons"), "t": time.time()}
            names = " und ".join(self.species_name(m["species"]) for m in ev["mons"])
            self.log(slot, f"{p['name']}: Doppelkampf mit Begleiter gegen {names} – zählt nicht.")
            return {}

        if k == "begegnung_start" and ev.get("mons") and not self.tut_done(slot) and \
                (ev.get("balls") is False or (p.get("tut_known") and ev.get("balls") is None)):
            # X/Y: noch keine Pokébälle = Fang-Tutorial noch nicht gemacht -> Kampf zählt nicht
            p["battle"] = {"label": ev.get("label"), "mons": ev.get("mons"), "t": time.time()}
            if not p.get("pre_tut_logged"):
                p["pre_tut_logged"] = True
                if self.g.get("game") in ("e", "fr", "lg", "hg", "ss"):
                    self.log(slot, f"{p['name']}: wilder Kampf ohne Pokébälle – zählt nicht. Begegnungen "
                                   f"zählen erst ab den ersten Pokébällen.")
                else:
                    self.log(slot, f"{p['name']}: wilder Kampf vor dem Fang-Tutorial – zählt nicht. Begegnungen "
                                   f"zählen erst nach dem Tutorial.")
            return {}

        if k in ("begegnung_start", "begegnung_ende"):
            ev = dict(ev)
            if ev.get("label") is None and ev.get("map") is None:
                # Spiel ohne Gebietserkennung (X/Y): das von Hand eingestellte Gebiet nehmen
                if p.get("here") is None:
                    if k == "begegnung_start":
                        names = ", ".join(self.species_name(m["species"]) for m in ev.get("mons") or [])
                        p["pending_enc"] = {**ev, "kind": "begegnung_start"}
                        self.log(slot, f"{p['name']}: Begegnung mit {names} – bitte euer aktuelles Gebiet einstellen.")
                    else:
                        p["pending_enc"] = None
                    return {}
                ev["label"] = p["here"]
                ev["from_here"] = True
            elif k == "begegnung_start":
                p["pending_enc"] = None       # Gebiet doch noch erkannt (nachgereicht) – nicht mehr fragen
            ev["label"] = self.enc_label(ev)

        if k == "begegnung_start":
            label = ev.get("label")
            mons = ev.get("mons") or []
            p["battle"] = {"label": label, "mons": mons, "t": time.time()}
            if not mons:
                return {}
            mon = mons[0]
            if not p.get("started"):
                p["started"] = True
                if st.get("late_start", True):
                    self.log(slot, f"Erste wilde Begegnung – ab jetzt läuft die Nuzlocke-Challenge für {p['name']}.")
            a = self.area(label)
            names = ", ".join(f"{self.species_name(m['species'])} Lv. {m.get('level')}" for m in mons)
            cur = a.get(slot)
            if cur and cur.get("pid") == mon["pid"]:
                return {}       # Fortsetzung derselben Begegnung
            nm1 = self.species_name(mon["species"])

            def verdict(kind, text, tip=""):
                p["enc_now"] = {"kind": kind, "area": a["name"], "species": mon["species"], "name": nm1,
                                "level": mon.get("level"), "text": text, "tip": tip, "t": time.time()}
            if st["shiny"] and mon.get("shiny"):
                a["extra"].append({"slot": slot, **self.make_enc(mon, "laufend", note="Shiny")})
                self.log(slot, f"✨ Shiny! {names} in {a['name']} – zählt nicht als Gebiets-Begegnung.")
                verdict("shiny", "Shiny – darf gefangen werden", "Zählt nicht als Begegnung in diesem Gebiet.")
                return {}
            if cur and st["first_only"]:
                a["extra"].append({"slot": slot, **self.make_enc(mon, "laufend", note="weitere Begegnung")})
                self.log(slot, f"{names} in {a['name']} – Gebiet schon verbraucht, zählt nicht.")
                verdict("nein", "Nicht fangen – Gebiet schon verbraucht",
                        f"Hier zählte schon {cur['name']}. Fliehen oder besiegen.")
                return {}
            fam = self.g["family"]
            special = ev.get("static") or ev.get("roamer")
            if st["dupes"] and not special and self.fam_of(mon) in self.owned_families(slot):
                a["extra"].append({"slot": slot, **self.make_enc(mon, "laufend", note="Dupe")})
                self.log(slot, f"{names} in {a['name']} ist ein Dupe (Linie schon gefangen) – nächste Begegnung zählt.")
                verdict("dupe", "Dupe – nicht fangen", "Dieser Entwicklungslinie seid ihr schon begegnet. Fliehen – die nächste "
                                                       "Begegnung in diesem Gebiet zählt.")
                return {}
            a[slot] = self.make_enc(mon, "laufend")
            if ev.get("from_here"):
                a[slot]["from_here"] = True
            self.log(slot, f"Erste Begegnung in {a['name']}: {names}.")
            oth = [] if self.s.get("solo") else self.others(slot)
            os_ = [(k, a.get(k)) for k in oth]
            failed = [(k, o) for k, o in os_ if o and o.get("result") in FINAL_FAIL and o.get("result") != "verloren"]
            dead = [(k, o) for k, o in os_ if o and o.get("dead")]
            caught = [(k, o) for k, o in os_ if o and o.get("result") == "gefangen" and not o.get("dead")]
            missing = [k for k, o in os_ if not o or o.get("result") != "gefangen"]
            if failed:
                k, o = failed[0]
                verdict("sinnlos", "Erste Begegnung – aber das Gebiet ist schon gesperrt",
                        f"{self.pname(k)} hat hier verpasst ({o['name']}, {o['result'].replace('_', ' ')}). Fangen geht, "
                        f"benutzen nicht.")
            elif dead:
                k, o = dead[0]
                verdict("sinnlos", "Erste Begegnung – aber ein Partner ist schon tot",
                        f"{self.pname(k)}s {o['name']} aus diesem Gebiet ist gestorben. Fangen geht, benutzen nicht.")
            elif oth and not missing:
                verdict("ja", "Fangen! Erste Begegnung",
                        "Wird verbunden mit " + " und ".join(f"{self.pname(k)}s {o['name']}" for k, o in caught) + ".")
            else:
                verdict("ja", "Fangen! Erste Begegnung",
                        "" if not oth else f"{self.names_of(missing)} {'braucht' if len(missing) == 1 else 'brauchen'} "
                                           f"hier auch noch {'seine' if len(missing) == 1 else 'ihre'} Begegnung.")
            return {}

        if k == "begegnung_ende":
            p["battle"] = None
            p["enc_now"] = None
            res = ev.get("result")
            mons = ev.get("mons") or []
            if not mons:
                return {}
            a = self.area(ev.get("label"))
            pids = {m["pid"] for m in mons}
            e = a.get(slot)
            if ev.get("roamer") and res in ("geflohen", "gegner_geflohen"):
                res = "unterwegs"      # Umherstreifer kann erneut getroffen werden
            if e and e["pid"] in pids and e["result"] in ("laufend", "unterwegs"):
                e["result"] = res
                if res == "unterwegs":
                    self.log(slot, f"{e['name']} ist entkommen und streift weiter umher.")
                    return {}
                if res == "gefangen":
                    self.log(slot, f"{e['name']} in {a['name']} gefangen! 🎉")
                    met = ev.get("met")
                    if met and self.is_enc_loc(met) and self.canon(met) != a["label"]:
                        b = self.area(met)
                        if b.get(slot) is None:
                            a[slot] = None
                            b[slot] = e
                            self.log(slot, f"{e['name']}: laut Fangort in {b['name']} gefangen, nicht in {a['name']} – "
                                           f"verschoben.")
                            if area_empty(a):
                                self.s["areas"].pop(str(a["label"]), None)
                            a = b
                else:
                    self.log(slot, f"{e['name']} in {a['name']}: {res.replace('_', ' ')} – Gebiet verloren.")
                self._partner_effects(a)
            for x in a["extra"]:
                if x["slot"] == slot and x["pid"] in pids and x["result"] == "laufend":
                    x["result"] = res
                    if res == "gefangen" and x.get("note") == "Shiny":
                        self.ask_shiny_swap(slot, a, x)
            if res == "verloren":
                self.s["gameover"] = {"slot": slot, "t": time.time()}
                self.log(slot, f"{p['name']} hat einen Kampf verloren (alle Pokémon besiegt) – Game Over nach Nuzlocke-Regeln!")
            return {}

        if k == "ko":
            mon = ev.get("mon") or {}
            if not self.started(slot):
                self.log(slot, f"{mon.get('nick') or self.species_name(mon.get('species', 0))} wurde besiegt – zählt noch "
                               f"nicht, die Challenge beginnt erst nach dem ersten Rivalenkampf.")
                return {}
            a, s2 = self.find_pid(mon.get("pid"))
            if a is None or s2 is None:
                self.log(slot, f"{self.species_name(mon.get('species', 0))} wurde besiegt (nicht im Tracker verknüpft).")
                return {}
            e = a[s2]
            if not e["dead"]:
                e["dead"], e["dead_cause"] = True, "K.O."
                self.log(slot, f"💀 {e['nick'] or e['name']} ({a['name']}) ist gefallen.")
                for k in ([] if self.s.get("solo") else self.others(s2)):
                    partner = a.get(k)
                    if partner and not partner["dead"]:
                        partner["dead"], partner["dead_cause"] = True, "Seelenband"
                        self.log(k, f"💀 {partner['nick'] or partner['name']} ({a['name']}) stirbt mit – Seelenband.")
            return {}

        if k == "horde":
            hp = p.setdefault("horde_pids", [])
            hp.extend(x for x in ev.get("pids") or [] if x not in hp)
            del hp[:-60]
            return {}

        if k == "hinweis":
            if ev.get("text") and not any(l.get("text") == ev["text"] for l in self.s["log"][-20:]):
                self.log(slot, f"{p['name']}: {ev['text']}")
            return {}

        if k == "niederlage":
            if not self.started(slot):
                self.log(slot, f"{p['name']} hat verloren – zählt noch nicht, die Challenge beginnt erst nach dem "
                               f"ersten Rivalenkampf.")
                return {}
            if not self.s.get("gameover"):
                self.s["gameover"] = {"slot": slot, "t": time.time()}
                art = "einen Trainerkampf" if ev.get("trainer") else "einen Kampf"
                self.log(slot, f"{p['name']} hat {art} verloren (alle Pokémon besiegt) – Game Over nach Nuzlocke-Regeln!")
            return {}

        if k == "box":
            self.fix_caught(slot, ev["mons"])
            self.link_manual(slot, ev["mons"] + (p.get("team") or []))
            self.fix_regifts(slot)
            self.resolve_egg_prompts(slot, ev["mons"])
            if self.s["areas"]:
                self.auto_assign(slot, ev["mons"])
            p["box"] = ev["mons"]
            self._sync_levels(slot, ev["mons"])
            return {}

        if k == "import":
            self._import(slot, ev.get("mons") or [])
            return {}

        if k == "neu":
            mon = ev["mon"]
            a, _ = self.find_pid(mon["pid"])
            if a is not None or any(pr.get("pid") == mon["pid"] for pr in self.s["prompts"]):
                return {}
            sa = self.area(STARTER_LABEL, create=False)
            if sa is None or not sa.get(slot):
                sa = self.area(STARTER_LABEL)
                sa[slot] = self.make_enc(mon, "gefangen", gift=True)
                self.log(slot, f"Starter erkannt: {sa[slot]['name']}.")
                return {}
            if mon.get("egg"):
                self.add_egg(slot, mon)
                return {}
            if not mon.get("met"):
                lab = self.label_for_map(ev.get("map"))
                mon = dict(mon, met=lab if lab is not None and lab < STATIC_BASE else 0)
            up = p.get("unplaced") or {}
            if mon["pid"] in (up.get("pids") or []) and time.time() - up.get("t", 0) < 300:
                p["unplaced"] = None         # aus einem wilden Kampf ohne erkanntes Gebiet: Fangort zählt
                self.auto_assign(slot, [mon])
                return {}
            self.auto_assign(slot, [mon], gift=True)     # ohne Wildkampf bekommen = Geschenk (eigenes Gebiet)
            return {}
        return {}

    def enc_label(self, ev):
        label = ev.get("label")
        if not self.s["settings"].get("statics_separate", True):
            return label
        if ev.get("roamer") and ev.get("mons"):
            if ev.get("roamer_slot") is not None:
                return ROAMER_BASE + 1000 + ev["roamer_slot"]     # fester Platz im Spielstand
            return ROAMER_BASE + ev["mons"][0]["species"]         # Notlösung: nach Art
        if ev.get("static"):
            return STATIC_BASE + label
        return label

    def _check_starter(self, slot, mons):
        a = self.area(STARTER_LABEL, create=False)
        if a and a.get(slot):
            return
        for m in mons:
            if self.find_pid(m["pid"])[0] is None:
                a = self.area(STARTER_LABEL)
                a[slot] = self.make_enc(m, "gefangen", gift=True)
                self.log(slot, f"Starter erkannt: {a[slot]['name']}.")
                return

    ENC_GIFT = (12, 24)    # Begegnungsart „Starter/Fossil/Geschenk“ (DP bzw. Platin)
    STARTER_PLACES = (1, 16)   # Zweiblattdorf, Route 201

    def _import(self, slot, mons):
        """Pokémon aus einem schon laufenden Spielstand nach Fangort nachtragen (nur unbekannte)."""
        seen, new = set(), []
        for m in mons:
            if m["pid"] in seen or self.find_pid(m["pid"])[0] is not None or \
                    any(pr.get("pid") == m["pid"] for pr in self.s["prompts"]):
                continue
            seen.add(m["pid"])
            new.append(m)
        if not new:
            return
        n = 0
        sa = self.area(STARTER_LABEL, create=False)
        if sa is None or not sa.get(slot):
            places = self.g.get("starter_places", self.STARTER_PLACES)
            st = next((m for m in new if m.get("met_level") == 5 and m.get("met") in places
                       and not m.get("egg")), None)
            if st:
                sa = self.area(STARTER_LABEL)
                sa[slot] = self.make_enc(st, "gefangen", gift=True, imported=True)
                self.log(slot, f"Import: Starter {sa[slot]['name']}.")
                new.remove(st)
                n += 1
        for m in new:
            label = m.get("met")
            if m.get("egg"):
                self.add_egg(slot, m, imported=True)
                n += 1
                continue
            if m.get("enc_type") in self.ENC_GIFT or label is None or \
                    (self.g.get("game") in ("x", "y", "or", "as", "us", "um", "e", "fr", "lg") and not self.is_enc_loc(label)):
                # Geschenk: eigenes Gebiet „Geschenk (Ort)“, ohne Nachfrage
                b = self.area(GIFT_BASE + (label or 0))
                e = self.make_enc(m, "gefangen", gift=True, imported=True)
                if b.get(slot) is None:
                    b[slot] = e
                else:
                    b["extra"].append({"slot": slot, **e, "note": "weiteres Geschenk"})
                n += 1
                continue
            a = self.area(label)
            if a.get(slot) is None:
                a[slot] = self.make_enc(m, "gefangen", imported=True)
            else:
                a["extra"].append({"slot": slot, **self.make_enc(m, "gefangen", imported=True,
                                                                  note="Import – bitte prüfen")})
            n += 1
        if any(m.get("met_level") != 5 or m.get("met") not in self.g.get("starter_places", self.STARTER_PLACES)
               for m in mons):
            self.s["players"][slot]["started"] = True
        if n:
            self.log(slot, f"Import aus dem Spielstand: {n} Pokémon nach Fangort eingetragen. "
                           f"Nicht gefangene Begegnungen und Tote in der Box bitte per Hand nachtragen.")

    def _sync_levels(self, slot, mons):
        bypid = {m["pid"]: m for m in mons}
        for a in self.s["areas"].values():
            e = a.get(slot)
            if e and e["pid"] in bypid:
                m = bypid[e["pid"]]
                e["level"] = m.get("level", e["level"])
                if m.get("nick"):
                    e["nick"] = m["nick"]
                if m["species"] != e["species"]:      # Entwicklung
                    e["species"], e["name"] = m["species"], self.species_name(m["species"])
                    e["types"] = m.get("types", e.get("types"))

    def _partner_effects(self, a):
        pass  # Status wird beim Anzeigen berechnet

    # ------------------------------------------------------------ manuelle Aktionen
    def action(self, act, me=""):
        t = act.get("type")
        a = self.s["areas"].get(str(act.get("area"))) if act.get("area") is not None else None
        slot = act.get("slot")
        if t == "team_reset":
            if not self.vs() or act.get("team") not in (0, 1):
                return {"error": "Nur bei 2 vs 2."}
            self.team_reset(act["team"])
            return {}
        if t == "vs_setup":
            if act.get("off"):
                self.s["vs"] = False
                self.s.pop("seats", None)
                return {}
            if self.s.get("solo"):
                return {"error": "Ein Solo-Run kann kein 2 vs 2 sein."}
            seats = {str(n).lower(): sl for n, sl in (act.get("seats") or {}).items() if sl in SLOTS}
            self.s["vs"], self.s["max_players"], self.s["seats"] = True, 4, seats
            self.log(None, "2 vs 2: zwei Soul-Link-Teams im Wettrennen – wer zuerst den Champ besiegt, gewinnt.")
            return {}
        if t == "max_players":
            try:
                n = int(act.get("n"))
            except (TypeError, ValueError):
                return {"error": "Ungültige Spielerzahl"}
            have = len([k for k in self.s.get("players", {}) if k in SLOTS])
            if self.s.get("solo") or not 2 <= n <= 4:
                return {"error": "2 bis 4 Spieler"}
            if n < have:
                return {"error": f"Im Run sind schon {have} Spieler."}
            self.s["max_players"] = n
            self.log(None, f"Soul Link mit {n} Spielern.")
            return {}
        if t == "settings":
            for k, v in act.get("values", {}).items():
                if k in DEFAULT_SETTINGS:
                    self.s["settings"][k] = bool(v)
        elif t == "set_result" and a and a.get(slot):
            a[slot]["result"] = act["result"]
            self.log(slot, f"Manuell: {a[slot]['name']} in {a['name']} → {act['result']}.")
        elif t == "set_dead" and a and a.get(slot):
            a[slot]["dead"] = bool(act["dead"])
            a[slot]["dead_cause"] = "manuell" if act["dead"] else ""
            self.log(slot, f"Manuell: {a[slot]['name']} in {a['name']} {'als tot markiert' if act['dead'] else 'wiederbelebt'}.")
        elif t == "reroll" and a and a.get(slot):
            e = a[slot]
            a["extra"].append({"slot": slot, **e, "note": "Reroll"})
            a[slot] = None
            self.log(slot, f"Reroll: {e['name']} in {a['name']} zählt nicht – nächste Begegnung zählt.")
        elif t == "promote" and a:
            i = int(act.get("index", -1))
            if 0 <= i < len(a["extra"]):
                x = a["extra"].pop(i)
                sl = x.pop("slot")
                x.pop("note", None)
                if a.get(sl):
                    a["extra"].append({"slot": sl, **a[sl], "note": "ersetzt"})
                if x.get("result") == "laufend":
                    x["result"] = "gefangen"
                a[sl] = x
                self.log(sl, f"Manuell: {x['name']} zählt jetzt als Begegnung in {a['name']}.")
        elif t == "set_species" and a and a.get(slot):
            sp = int(act["species"])
            e = a[slot]
            e.update(species=sp, name=self.species_name(sp), fam=None)
            fam = self.g["family"]
            if 0 < sp < len(self.g["types"]):
                e["types"] = self.g["types"][sp]
            self.log(slot, f"Manuell: Pokémon in {a['name']} → {e['name']}.")
        elif t == "tut_done" and slot in self.s["players"]:
            self.s["players"][slot]["tut_done"] = True
            self.log(slot, f"Fang-Tutorial für {self.s['players'][slot]['name']} von Hand als erledigt markiert.")
        elif t == "start_challenge" and slot in self.s["players"]:
            self.s["players"][slot]["started"] = True
            self.log(slot, f"Challenge für {self.s['players'][slot]['name']} manuell gestartet.")
        elif t == "clear_slot" and a:
            a[slot] = None
            self.log(slot, f"Manuell: Eintrag in {a['name']} gelöscht.")
        elif t == "override" and a:
            a["override"] = act.get("status") or None
        elif t == "prompt":
            pr = next((x for x in self.s["prompts"] if x["id"] == act.get("id")), None)
            if pr and pr.get("kind") == "shiny":
                owner = self.s["players"].get(pr["slot"], {}).get("name", "")
                if not self.s.get("solo") and me.lower() != owner.lower():
                    return {"error": f"Nur {owner} entscheidet über sein Shiny."}
                if act.get("decision") == "swap":
                    res = self.shiny_swap(pr, int(act.get("label")))
                    if res.get("error"):
                        return res
                else:
                    self.log(pr["slot"], f"✨ Shiny behalten ohne Tausch – es zählt als Extra.")
                self.s["prompts"].remove(pr)
            elif pr:
                self.s["prompts"].remove(pr)
                if act.get("decision") == "count":
                    label = pr["label"] if act.get("label") is None else int(act["label"])
                    ar = self.area(label)
                    if ar.get(pr["slot"]) is None:
                        ar[pr["slot"]] = self.make_enc(pr["mon"], "gefangen", gift=True)
                        self.log(pr["slot"], f"{ar[pr['slot']]['name']} als Begegnung in {ar['name']} gezählt.")
                    else:
                        ar["extra"].append({"slot": pr["slot"], **self.make_enc(pr["mon"], "gefangen", note="Geschenk")})
                elif act.get("decision") == "known":
                    # z. B. aus der Box zurückgeholt – merken, damit es nicht erneut gefragt wird
                    self.area(-2)["extra"].append({"slot": pr["slot"], **self.make_enc(pr["mon"], "gefangen", note="ignoriert")})
        elif t == "same_save":
            pend = self.s.get("new_save")
            if pend:
                pl = self.s["players"].get(pend["slot"])
                if pl:
                    pl["tid"] = pend["new"]
                    self.log(pend["slot"], f"Neuer Spielstand von {pl['name']} gehört zu diesem Run – Tracking läuft weiter.")
                self.s["new_save"] = None
        elif t == "gameover_clear":
            self.s["gameover"] = None
        elif t == "manual_enc" and act.get("pid") not in (None, "", 0):
            # echtes Pokémon aus Team/Box nachtragen (auch wenn es woanders nur als Zusatz steht)
            if slot not in SLOTS:
                return {"error": "Spieler fehlt"}
            pid = int(act["pid"])
            p = self.s["players"].get(slot, {})
            mon = next((m for m in (p.get("team") or []) + (p.get("box") or []) if m.get("pid") == pid), None)
            if not mon:
                return {"error": "Pokémon nicht mehr in Team/Box"}
            fa, fsl = self.find_pid(pid)
            if fa is not None and fsl is not None:
                return {"error": f"{self.species_name(mon['species'])} zählt schon in {fa['name']} – dort verschieben"}
            ar = self.area(int(act["label"]))
            if ar.get(slot):
                return {"error": f"In {ar['name']} hat {p.get('name')} schon einen Eintrag"}
            ar[slot] = self.take_extra(slot, pid) or self.make_enc(mon, "gefangen")
            ar[slot].pop("from_here", None)
            self.log(slot, f"Manuell eingetragen: {ar[slot]['name']} in {ar['name']}.")
        elif t == "move" and a:
            # Eintrag oder Zusatz-Eintrag in ein anderes Gebiet verschieben
            dst = self.area(int(act["label"]))
            if act.get("index") is not None:
                i = int(act["index"])
                if not 0 <= i < len(a["extra"]):
                    return {"error": "Eintrag nicht gefunden"}
                x = a["extra"][i]
                sl = x["slot"]
                if dst.get(sl):
                    return {"error": f"In {dst['name']} gibt es schon einen Eintrag"}
                a["extra"].pop(i)
                e = {k: v for k, v in x.items() if k not in ("slot", "note")}
                if e.get("result") == "laufend":
                    e["result"] = "gefangen"
            else:
                sl = slot
                e = a.get(sl)
                if not e:
                    return {"error": "Eintrag nicht gefunden"}
                if dst.get(sl):
                    return {"error": f"In {dst['name']} gibt es schon einen Eintrag"}
                a[sl] = None
            dst[sl] = e
            self.log(sl, f"Manuell: {e['name']} von {a['name']} nach {dst['name']} verschoben.")
            if area_empty(a) and a["label"] != STARTER_LABEL:
                self.s["areas"].pop(str(a["label"]), None)
            self._partner_effects(dst)
        elif t == "manual_enc":
            ar = self.area(int(act["label"]))
            mon = {"species": int(act["species"]), "level": act.get("level"), "pid": -int(time.time() * 1000) % 10**9}
            if slot not in SLOTS:
                return {"error": "Spieler fehlt"}
            res = act.get("result", "gefangen")
            real = self.unassigned_match(slot, mon) if res == "gefangen" else None
            moved = self.take_extra(slot, real["pid"]) if real else None
            if moved:      # echter Fang stand anderswo nur als „weitere Begegnung“ -> zählt jetzt hier
                ar[slot] = moved
            else:
                if real:
                    mon = dict(real, species=mon["species"])
                ar[slot] = self.make_enc(mon, res, manual=True, linked=bool(real))
            self.log(slot, f"Manuell eingetragen: {ar[slot]['name']} in {ar['name']}.")
        elif t == "badges" and (slot in self.s["players"] or slot == "all"):
            n = max(0, min(len((self.g.get("caps") or {}).get("gyms") or [0] * 8), int(act.get("n", 0))))
            for k in (list(self.s["players"]) if slot == "all" else [slot]):
                self.s["players"][k]["badges"] = n
            self.log(None if slot == "all" else slot, f"{n} {'Prüfungen' if self.g.get('game') in ('us', 'um') else 'Orden'} eingetragen.")
        elif t == "here" and slot in self.s["players"]:
            lab = act.get("label")
            pl = self.s["players"][slot]
            pl["here"] = int(lab) if lab not in (None, "") else None
            pend = pl.get("pending_enc")
            if pl["here"] is not None and pend and pl.get("battle") is not False:
                pl["pending_enc"] = None     # laufende Begegnung jetzt mit dem gewählten Gebiet auswerten
                self.apply(pl["name"], pend)
        elif t == "rename" and slot in self.s["players"]:
            self.s["players"][slot]["name"] = act["name"][:24]
        return {}


# ------------------------------------------------------------ Auswertung für die Anzeige
def pair_status(a, solo=False, slots=("p1", "p2")):
    if a.get("override"):
        return a["override"]
    e1, e2 = a.get("p1"), a.get("p2")
    es = [a.get(k) for k in slots]
    if solo:
        if not e1:
            return "wartet"
        if e1["dead"]:
            return "tot"
        if e1["result"] in FINAL_FAIL:
            return "verpasst"
        if e1["result"] == "gefangen":
            return "verbunden"
        return "laufend" if e1["result"] == "laufend" else "wartet"
    if any(e and e["dead"] for e in es):
        return "tot"
    if any(e and e["result"] in FINAL_FAIL for e in es):
        return "verpasst"
    if all(e and e["result"] == "gefangen" for e in es):
        return "verbunden"
    if any(e and e["result"] == "laufend" for e in es):
        return "laufend"
    return "wartet"


def view(run):
    """Spielstand + berechnete Status und Regel-Warnungen für die Oberfläche."""
    s = run.s
    st = s["settings"]
    team_pids = {k: {m["pid"] for m in p.get("team", [])} for k, p in s["players"].items()}
    areas = []
    warnings = []
    pairs_in_team = []
    mismatch = []                       # (Gebiet, Seite im Team, Seite in der Box)
    SL = run.slots()
    pw = {k: [] for k in SL}            # Regelverstöße je Spieler (kurz, für die Anzeige am Namen)
    illegal = {k: [] for k in SL}       # Team-Pokémon, die raus müssen
    for a in sorted(s["areas"].values(), key=lambda x: x["order"]):
        if a["label"] == -2:
            continue
        TEAMS = run.teams()
        st_t = [pair_status(a, s.get("solo"), T) for T in TEAMS]
        status = st_t[0] if len(TEAMS) == 1 else ("verbunden" if all(x == "verbunden" for x in st_t)
                                                  else "tot" if all(x == "tot" for x in st_t) else
                                                  next((x for x in ("laufend", "wartet", "verpasst", "tot") if x in st_t), st_t[0]))
        row = dict(a)
        row["status"] = status
        if len(TEAMS) > 1:
            row["status_t"] = st_t
        for slot in SL:
            e = a.get(slot)
            row[slot + "_team"] = bool(e and e["pid"] in team_pids.get(slot, set()))
        areas.append(row)
        for T, status in zip(TEAMS, st_t):
          ins = [k for k in T if row[k + "_team"]]
          outs = [k for k in T if not row[k + "_team"]]
          if ins:
              if status in ("tot", "verpasst"):
                  for slot in ins:
                      if True:
                          e = a[slot]
                          illegal[slot].append(e)
                          pw[slot].append({"t": f"{e['nick'] or e['name']} ist {'tot' if status == 'tot' else 'gesperrt (Partner fehlt)'} und im Team",
                                           "tip": f"{e['nick'] or e['name']} in die Box legen."})
                          warnings.append(f"{run.pname(slot)}: {e['nick'] or e['name']} ({a['name']}) ist "
                                          f"{'tot' if status == 'tot' else 'nicht verbunden (Gebiet verloren)'} und darf nicht im Team sein.")
              elif status == "verbunden":
                  pairs_in_team.append(a)
                  if st["team_sync"] and outs and not s.get("solo"):
                      for so in outs:
                          mismatch.append((a, ins[0], so))
              elif status in ("wartet", "laufend"):
                  for slot in ins:
                      e = a[slot]
                      miss = [k for k in run.others(slot) if not (a.get(k) and a[k].get("result") == "gefangen")]
                      if a["label"] >= EGG_BASE and all(
                              any(m.get("is_egg") and m.get("egg") == a["label"] - EGG_BASE
                                  for m in s["players"].get(k, {}).get("team", []) + s["players"].get(k, {}).get("box", []))
                              for k in miss):
                          continue        # Partner haben das gleiche Ei, es ist nur noch nicht geschlüpft
                      who = run.names_of(miss)
                      illegal[slot].append(e)
                      pw[slot].append({"t": f"{e['nick'] or e['name']} hat noch nicht alle Partner",
                                       "tip": f"Erst benutzen, wenn {who} in {a['name']} auch gefangen {'hat' if len(miss) == 1 else 'haben'}."})
                      warnings.append(f"{run.pname(slot)}: {e['nick'] or e['name']} ({a['name']}) hat noch nicht alle Partner – "
                                      f"erst benutzen, wenn {who} dort auch gefangen {'hat' if len(miss) == 1 else 'haben'}.")
    nm = lambda e: e.get("nick") or e.get("name") or run.species_name(e.get("species", 0))
    # ---- Seelenband: konkrete Tausch-Vorschläge ----
    team_size = {k: len(p.get("team", [])) for k, p in s["players"].items()}
    box_pids = {k: {m["pid"] for m in p.get("box", [])} for k, p in s["players"].items()}
    reverse = {k: [] for k in SL}       # eigene Team-Mitglieder, deren Partner in der Box liegt
    for a, sin, sout in mismatch:
        reverse[sin].append(a)
    used = set()
    for a, sin, sout in mismatch:
        if a["name"] in used:
            continue
        x, y = a[sin], a[sout]
        where = "" if y["pid"] in box_pids.get(sout, set()) or not box_pids.get(sout) else " (nicht in der Box gefunden)"
        bring = None
        if team_size.get(sout, 0) < 6:
            bring = f"{run.pname(sout)} nimmt {nm(y)}{where} ins Team"
            team_size[sout] = team_size.get(sout, 0) + 1
        else:
            swap = next((b for b in reverse[sout] if b["name"] not in used and b is not a), None)
            if swap is not None:
                used.add(swap["name"])
                bring = (f"{run.pname(sout)} tauscht {nm(swap[sout])} gegen {nm(y)}{where} "
                         f"(löst auch {swap['name']})")
            elif illegal.get(sout):
                c = illegal[sout].pop(0)
                bring = f"{run.pname(sout)} tauscht {nm(c)} gegen {nm(y)}{where}"
            else:
                bring = (f"{run.pname(sout)} tauscht ein Teammitglied gegen {nm(y)}{where} "
                         f"(dessen Partner muss dann auch raus)")
        used.add(a["name"])
        tip = f"{bring} – oder {run.pname(sin)} legt {nm(x)} in die Box."
        pw[sin].append({"t": f"{nm(x)} im Team, Partner {nm(y)} nicht", "tip": tip})
        pw[sout].append({"t": f"{nm(y)} fehlt im Team (Partner {nm(x)} ist drin)", "tip": tip})
        warnings.append(f"Seelenband {a['name']}: {bring} – oder {run.pname(sin)} legt {nm(x)} in die Box.")
    # ---- Level-Cap ----
    caps_view = {}
    for slot, p in s["players"].items():
        caps = p.get("caps") or run.g.get("caps")
        b = p.get("badges")
        if b is None and run.g.get("game") in ("x", "y", "or", "as", "us", "um"):
            b = 0              # X/Y: Orden werden von Hand eingetragen, bis dahin 0
        if not caps or b is None:
            continue
        gyms = caps["gyms"]
        bylead = caps.get("leaders")
        if bylead and p.get("badge_mask") is not None:
            # HGSS: Cap = niedrigstes Ass-Level aller noch nicht besiegten Leiter der aktuellen Region
            mask = p["badge_mask"]
            jo = [(lv, nmx) for i, (nmx, lv) in enumerate(bylead["johto"]) if not mask >> i & 1]
            ka = [(lv, nmx) for i, (nmx, lv) in enumerate(bylead["kanto"]) if not mask >> (8 + i) & 1]
            if jo:
                cap, who = min(jo)
                nxt = f"Arena ({' / '.join(n for l, n in sorted(jo) if l == cap)})"
            elif not p.get("champ"):
                cap, nxt = caps.get("league_champ", 50), f"Top Vier (Siegfried Lv. {caps.get('league_champ')})"
            elif ka:
                cap, who = min(ka)
                nxt = f"Arena ({' / '.join(n for l, n in sorted(ka) if l == cap)})"
            else:
                cap, nxt = caps["champ"], f"Kampf gegen Rot (Lv. {caps['champ']})"
        elif caps.get("league_at") is not None and b >= caps["league_at"] and not p.get("champ") and \
                b == caps["league_at"]:
            # HGSS: nach 8 Johto-Orden kommt erst die Liga, danach Kanto
            cap, nxt = caps.get("league_champ", max(caps.get("league") or [0])), \
                f"Top Vier (Siegfried Lv. {caps.get('league_champ')})"
        elif b < len(gyms):
            cap, nxt = gyms[b], (f"{b + 1}. Prüfung" if run.g.get("game") in ("us", "um") else f"{b + 1}. Arena")
        else:
            cap, nxt = max(caps["e4"] + [0]), f"Top Vier (Champ Lv. {caps['champ']})"
            if caps.get("league_at") is not None:
                nxt = f"Kampf gegen Rot (Lv. {caps['champ']})"
        caps_view[slot] = {"badges": b, "cap": cap, "rest": cap - 2, "next": nxt, "auto": bool(p.get("badges_auto")),
                           "n": len(gyms), "mask": p.get("badge_mask"), "champ": bool(p.get("champ"))}
        league = None                      # nach dem 8. Orden: Caps der Top Vier + Champ als Liste
        if bylead or caps.get("league_at") is not None:
            if (b >= (caps.get("league_at") or 8)) and not p.get("champ") and caps.get("league"):
                league = (caps["league"], caps.get("league_champ"))
        elif b >= len(gyms) and caps.get("e4"):
            league = (caps["e4"], caps.get("champ"))
        if league:
            e4, ch = league
            if len(set(e4)) == 1:
                lst = [{"t": "Top Vier", "lv": e4[0]}]
            else:
                lst = [{"t": f"Top Vier {i + 1}", "lv": lv} for i, lv in enumerate(e4)]
            if ch:
                lst.append({"t": "Champ", "lv": ch})
            caps_view[slot]["league"] = lst
        in_fight = (p.get("fight") and time.time() - p["fight"] < 1800) or \
            time.time() - (p.get("fight_end") or 0) < 20      # Level-Ups im Kampf (z. B. Arena) sind erlaubt
        if st.get("level_cap", True) and not in_fight:
            team = [m for m in p.get("team", []) if not m.get("is_egg")]
            for m in team:
                if (m.get("level") or 0) > cap:
                    pw[slot].append({"t": f"{nm(m)} über Level-Cap (Lv. {m['level']} > {cap})", "tip": f"Cap gilt bis zur {nxt}."})
                    warnings.append(f"Level-Cap: {p['name']}s {nm(m)} ist Lv. {m['level']} – Cap für die {nxt}: "
                                    f"Lv. {cap}.")
            rest = cap - 2
            ranked = sorted(team, key=lambda m: m.get("level") or 0, reverse=True)
            over = [m for m in ranked[1:] if rest < (m.get("level") or 0) <= cap]
            if over:
                names = ", ".join(f"{nm(m)} Lv. {m['level']}" for m in over)
                pw[slot].append({"t": f"Nur eines darf über Lv. {rest} ({names})",
                                 "tip": f"Ein Pokémon darf bis Lv. {cap}, alle anderen höchstens Lv. {rest}."})
                warnings.append(f"Level-Cap: {p['name']} – nur ein Pokémon darf über Lv. {rest} sein, "
                                f"zu hoch: {names} (Cap Lv. {cap}, Rest höchstens Lv. {rest}).")
    banned = {}
    counted = {e["pid"] for a in s["areas"].values() for e in (a.get(k) for k in SLOTS) if e}
    for a in s["areas"].values():
        for x in a.get("extra", []):
            if x.get("note") in ("weitere Begegnung", "Dupe", "Fangort – bitte prüfen", "Horde – zählt nicht",
                                 "durch Shiny ersetzt") \
                    and x.get("result") == "gefangen" \
                    and x["pid"] not in counted:
                banned[x["pid"]] = (x, a["name"])
    for slot, p in s["players"].items():
        for m in p.get("team", []):
            if m["pid"] in banned:
                x, where = banned[m["pid"]]
                grund = ("ist ein Dupe" if x["note"] == "Dupe" else "stammt aus einer Horde"
                         if x["note"].startswith("Horde") else "wurde durch ein Shiny ersetzt"
                         if x["note"] == "durch Shiny ersetzt" else "war nicht die erste Begegnung")
                pw[slot].append({"t": f"{m.get('nick') or x['name']} {grund}", "tip": "Zählt nicht – nicht benutzen."})
                warnings.append(f"{p['name']}: {m.get('nick') or x['name']} ({where}) {grund} und zählt nicht – nicht benutzen.")
    known = {e["pid"] for a in s["areas"].values() for e in [a.get(k) for k in SLOTS] + a.get("extra", []) if e}
    for slot, p in s["players"].items():
        for m in p.get("team", []):
            if m["pid"] not in known and not m.get("is_egg"):
                pw[slot].append({"t": f"{run.species_name(m['species'])} keinem Gebiet zugeordnet",
                                 "tip": "Unter „Begegnung nachtragen“ oder in der Meldung zuordnen."})
                warnings.append(f"{p['name']}: {run.species_name(m['species'])} im Team ist keinem Gebiet zugeordnet.")
    counts = {}
    for r in areas:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    race = None
    if run.vs():
        race = []
        for i, T in enumerate(run.teams()):
            ps = [s["players"].get(k, {}) for k in T]
            race.append({"slots": list(T), "name": run.team_name(i),
                         "badges": min(((caps_view.get(k) or {}).get("badges") or 0) for k in T),
                         "links": sum(1 for r in areas if r.get("status_t", [None, None])[i] == "verbunden"),
                         "deaths": sum(1 for a in s["areas"].values() for k in T for e in [a.get(k)] if e and e.get("dead") and e.get("dead_cause") != "Seelenband"),
                         "champ": all(p.get("champ") for p in ps),
                         "restarts": (s.get("restarts") or [0, 0])[i]})
    deaths = {k: sum(1 for a in s["areas"].values() for e in [a.get(k)]
                     if e and e.get("dead") and e.get("dead_cause") != "Seelenband") for k in SL}
    def free_list(k, p):
        """Eigene Pokémon aus Team/Box, die (noch) keinem Gebiet richtig zählen – fürs Nachtragen."""
        out = []
        for m in (p.get("team") or []) + (p.get("box") or []):
            if m.get("is_egg") or not m.get("species"):
                continue
            fa, fsl = run.find_pid(m["pid"])
            if fa is not None and fsl is not None:
                continue
            ex = next((x for x in (fa or {}).get("extra", []) if x.get("pid") == m["pid"]), None) if fa else None
            out.append({"pid": m["pid"], "species": m["species"], "level": m.get("level"),
                        "nick": m.get("nick"), "where": f"{fa['name']}, {ex.get('note') or 'zählt nicht'}" if ex else ""})
        return out
    players = {k: dict(p, cap=caps_view.get(k), challenge=run.started(k),
                       tut=(run.tut_done(k) if p.get("tut_known") else None),
                       tut_fresh=bool(p.get("tut_done")) and not any(
                           a.get(k) and a.get("label") != STARTER_LABEL and not a[k].get("gift")
                           for a in s["areas"].values()), violations=pw.get(k, []),
                       deaths=deaths.get(k, 0), free=free_list(k, p)) for k, p in s["players"].items()}
    return {"players": players, "areas": areas, "warnings": warnings, "prompts": s["prompts"],
            "log": s["log"][-80:], "settings": st, "gameover": s["gameover"], "counts": counts, "now": time.time(),
            "game": s.get("game"), "solo": bool(s.get("solo")), "slots": list(SL), "max_players": run.nmax(),
            "vs": run.vs(), "race": race, "vs_win": s.get("vs_win"),
            "new_save": s.get("new_save")}
