"""Freundesliste über Hamachi (oder jedes andere gemeinsame Netz).

Jede offene App ruft alle paar Sekunden per UDP ins Netz: „Ich bin Semo, gerade frei / spiele Run 5 …“.
Wer dieselbe App im selben Hamachi-Netzwerk offen hat, taucht so in der Liste auf – ohne Konto, ohne Server.
Gesehene Freunde bleiben in daten/freunde.json gespeichert (Name, letzte IP, zuletzt gesehen) und werden
zusätzlich direkt angefunkt, falls das Netz Rundrufe schluckt.

Nachrichten (JSON, ein UDP-Paket):
  p    Anwesenheit: Name, Status, Spiel, Run, eigene Runs (mit Spielernamen)
  ask  „Ich will mit dir spielen“
  inv  Einladung vom Host: Spiel, Run, Raum-Code, Port – geht nur direkt an den Eingeladenen
  ans  Antwort auf ask/inv (ja/nein)
"""
import json
import os
import socket
import threading
import time
import uuid

PORT = 8780
EVERY = 3            # Sekunden zwischen zwei Rundrufen
ONLINE = 10          # so lange gilt jemand nach dem letzten Lebenszeichen als online
KEEP = 300           # Einladungen/Anfragen verfallen nach 5 Minuten (Zeit für ROM/Randomizer)


def _broadcasts(ips):
    out = {"255.255.255.255"}
    for ip in ips:
        p = ip.split(".")
        if len(p) != 4:
            continue
        if p[0] in ("25", "26"):                   # Hamachi 25.x, Radmin 26.x – jeweils ein /8-Netz
            out.add(f"{p[0]}.255.255.255")
        out.add(f"{p[0]}.{p[1]}.{p[2]}.255")
    return sorted(out)


class Freunde:
    def __init__(self, data_dir, info, local_ips, log=print):
        """info() -> dict mit name, status, game, title, nr, players, open, runs – was die anderen sehen."""
        self.dir = data_dir
        self.info = info
        self.local_ips = local_ips
        self.log = log
        self.lock = threading.Lock()
        self.peers = {}            # id -> letzte Anwesenheit + ip + t
        self.incoming = {}         # id -> {"kind": ask|inv, ...}
        self.answers = {}          # id -> {"yes": bool, "kind": ..., "t": ...}
        self.asked = {}            # id -> Zeit, an wen wir eine Anfrage geschickt haben
        self.invite_to = {}        # id -> Zeit seit wann wir ihn einladen (Host läuft)
        self.on_ask = None         # Rückruf: Anfrage kam, Host kann automatisch einladen
        self.sock = None
        self.error = ""
        d = self._load()
        self.me = d.get("id") or uuid.uuid4().hex[:12]
        self.friends = d.get("friends") or {}
        if not d.get("id"):
            self._save()

    # ---------------------------------------------------------------- Speichern
    def _path(self):
        return os.path.join(self.dir, "freunde.json")

    def _load(self):
        try:
            with open(self._path(), encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _save(self):
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = self._path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"id": self.me, "friends": self.friends}, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self._path())
        except Exception:
            pass

    # ---------------------------------------------------------------- Netz
    def start(self, bind="0.0.0.0"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.bind((bind, PORT))
            self.sock = s
        except OSError as e:
            self.error = f"Freundesliste aus: UDP-Port {PORT} belegt ({e})."
            self.log(self.error)
            return self
        threading.Thread(target=self._recv, daemon=True).start()
        threading.Thread(target=self._send_loop, daemon=True).start()
        return self

    def _send(self, msg, addr):
        if not self.sock:
            return
        try:
            self.sock.sendto(json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), (addr, PORT))
        except OSError:
            pass

    def _presence(self):
        try:
            i = dict(self.info() or {})
        except Exception:
            i = {}
        i.update(t="p", id=self.me, v=1)
        return i

    def _send_loop(self):
        while True:
            p = self._presence()
            if (p.get("name") or "").strip():
                mine = set(self.local_ips())
                # an alle im Netz nur: Name + frei/beschäftigt. Spiel, Run und Mitspieler nur an Run-Partner.
                pub = {"t": "p", "id": self.me, "v": 1, "min": True, "name": p.get("name"),
                       "status": "idle" if p.get("status") in (None, "idle") else "busy"}
                for b in _broadcasts(mine):
                    self._send(pub, b)
                partners = {n.strip().lower() for r in (p.get("runs") or []) for n in r.get("players") or []}
                partners |= {n.strip().lower() for n in p.get("players") or []}
                with self.lock:
                    known = [(f.get("ip"), (f.get("name") or "").strip().lower()) for f in self.friends.values()
                             if f.get("ip")]
                for ip, nm in known:
                    if ip not in mine:
                        self._send(p if nm in partners else pub, ip)
                self._send_invites(p)
            time.sleep(EVERY)

    def _send_invites(self, p):
        """Solange der Host läuft: eingeladene Freunde immer wieder direkt anfunken, bis sie antworten."""
        now = time.time()
        with self.lock:
            todo = [(fid, self.friends.get(fid, {}).get("ip")) for fid, t in self.invite_to.items() if now - t < KEEP]
            self.invite_to = {k: v for k, v in self.invite_to.items() if now - v < KEEP}
        inv = p.get("invite")
        if not inv:
            return
        for fid, ip in todo:
            if ip:
                self._send(dict(inv, t="inv", id=self.me, name=p.get("name"), to=fid), ip)

    def _recv(self):
        while True:
            try:
                data, (ip, _port) = self.sock.recvfrom(8192)
                m = json.loads(data.decode("utf-8"))
            except Exception:
                continue
            fid = str(m.get("id") or "")
            if not fid or fid == self.me or not isinstance(m, dict):
                continue
            if m.get("to") and m["to"] != self.me:
                continue
            now = time.time()
            kind = m.get("t")
            with self.lock:
                if kind == "p":
                    old = self.peers.get(fid) or {}
                    if m.get("min") and not old.get("min") and now - old.get("full_t", 0) < 15:
                        self.peers[fid] = dict(old, name=m.get("name"), ip=ip, seen=now)   # Details behalten
                    else:
                        self.peers[fid] = dict(m, ip=ip, seen=now, full_t=now if not m.get("min") else 0)
                    f = self.friends.get(fid)
                    name = str(m.get("name") or "")[:24]
                    if not f or f.get("ip") != ip or f.get("name") != name or now - f.get("seen", 0) > 60:
                        self.friends[fid] = {"name": name, "ip": ip, "seen": now}
                        self._save()
                    continue
                name = str(m.get("name") or (self.friends.get(fid) or {}).get("name") or "?")[:24]
                if kind in ("ask", "inv"):
                    if kind == "inv" and fid in self.invite_to:
                        continue                         # beide laden sich gegenseitig ein – egal
                    old = self.incoming.get(fid)
                    if not old or old.get("kind") != kind or now - old.get("t", 0) > 5:
                        self.incoming[fid] = dict(m, kind=kind, ip=ip, name=name, t=now)
                    else:
                        old["t"] = now
                    cb = self.on_ask if kind == "ask" else None
                elif kind == "ans":
                    self.answers[fid] = {"yes": bool(m.get("yes")), "kind": m.get("re"), "name": name, "t": now}
                    if m.get("re") == "inv":
                        self.invite_to.pop(fid, None)
                    if m.get("re") == "ask" and not m.get("yes"):
                        self.asked.pop(fid, None)
                    cb = None
                else:
                    cb = None
            if cb:
                try:
                    cb(fid, name)
                except Exception:
                    pass

    # ---------------------------------------------------------------- Aktionen der Oberfläche
    def ask(self, fid, run=None):
        with self.lock:
            f = self.friends.get(fid) or {}
            self.asked[fid] = time.time()
            self.answers.pop(fid, None)
        p = self._presence()
        for _ in range(3):
            m = {"t": "ask", "id": self.me, "name": p.get("name"), "to": fid}
            if run:
                m["run"] = {k: run.get(k) for k in ("nr", "game", "file")}
            self._send(m, f.get("ip") or "255.255.255.255")
        return bool(f.get("ip"))

    def invite(self, fid):
        with self.lock:
            self.invite_to[fid] = time.time()
            self.answers.pop(fid, None)

    def answer(self, fid, yes):
        with self.lock:
            q = self.incoming.pop(fid, None)
            ip = (q or {}).get("ip") or (self.friends.get(fid) or {}).get("ip")
        if q and ip:
            self._send({"t": "ans", "id": self.me, "name": self._presence().get("name"), "to": fid,
                        "yes": bool(yes), "re": q.get("kind")}, ip)
        return q

    def forget(self, fid):
        with self.lock:
            self.friends.pop(fid, None)
            self.peers.pop(fid, None)
            self._save()

    def view(self):
        now = time.time()
        with self.lock:
            self.incoming = {k: v for k, v in self.incoming.items() if now - v["t"] < KEEP}
            self.answers = {k: v for k, v in self.answers.items() if now - v["t"] < KEEP}
            self.asked = {k: v for k, v in self.asked.items() if now - v < KEEP}
            out = []
            for fid, f in self.friends.items():
                p = self.peers.get(fid) or {}
                on = now - p.get("seen", 0) < ONLINE
                out.append({"id": fid, "name": p.get("name") or f.get("name") or "?", "ip": f.get("ip", ""),
                            "online": on, "seen": f.get("seen", 0),
                            **({k: p.get(k) for k in ("status", "game", "title", "nr", "players", "open", "runs")}
                               if on else {}),
                            "asked": fid in self.asked, "inviting": fid in self.invite_to})
            out.sort(key=lambda x: (not x["online"], -x["seen"], x["name"].lower()))
            inc = [{"id": k, "kind": v["kind"], "name": v["name"], "game": v.get("game"), "title": v.get("title"),
                    "nr": v.get("nr"), "code": v.get("code", ""), "port": v.get("port"), "ip": v.get("ip"),
                    "players": v.get("players"), "run": v.get("run"), "t": v["t"]} for k, v in self.incoming.items()]
            ans = [{"id": k, **v} for k, v in self.answers.items()]
        return {"me": self.me, "friends": out, "incoming": inc, "answers": ans, "error": self.error, "port": PORT}
