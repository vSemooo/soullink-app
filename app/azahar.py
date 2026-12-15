"""Verbindung zu Azahar / Citra über deren Skript-Schnittstelle (RPC, UDP 127.0.0.1:45987).

Protokoll: Kopf <IIII (Version, Anfrage-ID, Typ, Datenlänge) + Daten.
  Typ 1 = Speicher lesen (Adresse, Länge), 3 = Prozessliste, 4 = Prozess wählen/abfragen.
  Citra und alte Azahar-Versionen: Version 1, max. 32 Bytes pro Anfrage.
  Azahar ab 2127: Version 2, bis 32 KB pro Anfrage, Spiel-Prozess muss gewählt sein.
"""
import random
import socket
import struct
import threading

PORT = 45987


class RPCError(IOError):
    pass


class AzaharRPC:
    def __init__(self, host="127.0.0.1", port=PORT, timeout=0.2):
        self.addr = (host, port)
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.settimeout(timeout)
        self.ver, self.chunk = 1, 32
        self.title = None           # Titel-ID des laufenden Spiels (wenn bekannt)
        self.pid = None
        self.lock = threading.Lock()

    # ---------- Grundlagen ----------
    def _req(self, typ, a1, a2, tries=4):
        """Mit Wiederholung: UDP-Pakete gehen bei Last (Emulator beschäftigt) gelegentlich verloren."""
        for n in range(tries):
            try:
                return self._req1(typ, a1, a2)
            except socket.timeout:
                if n == tries - 1:
                    raise

    def _req1(self, typ, a1, a2):
        rid = random.getrandbits(32)
        with self.lock:
            self.s.sendto(struct.pack("<IIIIII", self.ver, rid, typ, 8, a1, a2), self.addr)
            for _ in range(8):
                data = self.s.recv(65536)
                if len(data) >= 16 and struct.unpack_from("<I", data, 4)[0] == rid:
                    break
            else:
                raise RPCError("keine passende Antwort")
        ver, _rid, typ2, size = struct.unpack_from("<IIII", data, 0)
        if typ2 != typ or size != len(data) - 16:
            return None
        return data[16:]

    def connect(self):
        """Protokollversion herausfinden und das Spiel als Ziel wählen. Wirft OSError, wenn niemand antwortet."""
        last = None
        for v, chunk in ((2, 1024), (1, 32)):
            self.ver, self.chunk = v, chunk
            try:
                r = self._req(4, 0, 0)
                if r is not None and len(r) == 4:
                    self._select_game()
                    if self._probe():
                        return v
                r = self._req(1, 0x00100000, 4)
                if r is not None and len(r) == 4:
                    return v
            except OSError as e:
                last = e
        raise RPCError(f"Azahar antwortet nicht ({last.__class__.__name__ if last else 'leere Antworten'})")

    def _probe(self):
        r = self._req(1, 0x00100000, 4)
        return r is not None and len(r) == 4

    def processes(self):
        lst = self._req(3, 0, 16)
        if not lst or len(lst) < 4:
            return []
        cnt = struct.unpack_from("<I", lst)[0]
        if not cnt:
            return []
        esz = (len(lst) - 4) // cnt
        out = []
        for i in range(cnt):
            e = lst[4 + i * esz:4 + (i + 1) * esz]
            pid = struct.unpack_from("<I", e)[0]
            tid = struct.unpack_from("<Q", e, 4)[0] if esz >= 12 else 0
            out.append((pid, tid))
        return out

    def _select_game(self):
        procs = self.processes()
        if not procs:
            return
        games = [p for p in procs if (p[1] >> 32) == 0x00040000] or [max(procs)]
        pid, self.title = max(games)              # neuester Prozess (nach ROM-Wechsel hat das Spiel eine neue PID)
        self.pid = pid
        self._req(4, 1, pid)

    # ---------- Lesen ----------
    def read(self, addr, n):
        out = bytearray()
        while n > 0:
            k = min(n, self.chunk)
            part = self._req(1, addr, k)
            if part is None or len(part) != k:
                raise RPCError(f"Lesen bei {addr:08X} fehlgeschlagen")
            out += part
            addr += k
            n -= k
        return bytes(out)

    # ---------- Schreiben (nur auf Knopfdruck, z. B. Sonderbonbons) ----------
    def write(self, addr, data):
        data = bytes(data)
        step = min(self.chunk, 32)
        for o in range(0, len(data), step):
            part = data[o:o + step]
            payload = struct.pack("<II", addr + o, len(part)) + part
            for n in range(4):
                rid = random.getrandbits(32)
                try:
                    with self.lock:
                        self.s.sendto(struct.pack("<IIII", self.ver, rid, 2, len(payload)) + payload, self.addr)
                        for _ in range(8):
                            resp = self.s.recv(65536)
                            if len(resp) >= 16 and struct.unpack_from("<I", resp, 4)[0] == rid:
                                break
                        else:
                            raise RPCError("keine passende Antwort")
                    break
                except socket.timeout:
                    if n == 3:
                        raise RPCError("Azahar antwortet nicht aufs Schreiben")
        if self.read(addr, len(data)) != data:
            raise RPCError("Schreiben in Azahar hat nicht geklappt")

    def still_same(self):
        """Läuft noch dasselbe Spiel? (Bei Spielwechsel neu verbinden.)"""
        if self.ver < 2:
            return self._probe()
        try:
            procs = self.processes()
        except OSError:
            return False
        if self.title and procs and not any(t == self.title for _p, t in procs):
            return False
        # Neue ROM im selben Fenster geladen (z. B. „Neuer Run“): gleiches Spiel, aber neuer Prozess ->
        # neu verbinden, sonst liest der Tracker weiter beim alten Prozess
        games = [p for p, t in procs if (t >> 32) == 0x00040000]
        if getattr(self, "pid", None) is not None and games and max(games) != self.pid:
            return False
        return self._probe()


# Titel-IDs (Europa/Nordamerika/Japan haben für X/Y dieselben IDs)
TITLES = {0x0004000000055D00: "x", 0x0004000000055E00: "y",
          0x000400000011C400: "or", 0x000400000011C500: "as",
          0x00040000001B5000: "us", 0x00040000001B5100: "um"}
