"""Verbindung zum mGBA-Skript mgba/soullink_mgba.lua (liest den GBA-Speicher über einen lokalen TCP-Port)."""
import socket
import struct

PORTS = range(45990, 46000)
CHUNK = 0x40000


class MGBAClient:
    def __init__(self, host="127.0.0.1", timeout=1.0):
        self.host, self.timeout = host, timeout
        self.sock, self.port, self.code = None, None, None

    def connect(self):
        """Ersten antwortenden Port nehmen; gibt den Spielcode zurück (z. B. „BPED“ = Smaragd DE)."""
        last = None
        for p in PORTS:
            try:
                s = socket.create_connection((self.host, p), timeout=self.timeout)
            except OSError as e:
                last = e
                continue
            s.settimeout(max(self.timeout, 2.0))
            self.sock, self.port = s, p
            try:
                self.code = self.read(0xFFFFFFFF, 8)[:4].decode("ascii", "replace")
            except OSError as e:
                self.close()
                last = e
                continue
            return self.code
        raise OSError(f"mGBA-Skript nicht erreichbar ({last})")

    def _recv(self, n):
        buf = bytearray()
        while len(buf) < n:
            d = self.sock.recv(n - len(buf))
            if not d:
                raise OSError("mGBA hat die Verbindung beendet")
            buf += d
        return bytes(buf)

    def read(self, addr, n):
        if not self.sock:
            raise OSError("nicht verbunden")
        if addr == 0xFFFFFFFF:
            chunks = [(addr, n)]
        else:
            chunks = [(addr + o, min(CHUNK, n - o)) for o in range(0, n, CHUNK)]
        out = []
        try:
            for a, l in chunks:
                self.sock.sendall(struct.pack("<II", a & 0xFFFFFFFF, l))
                out.append(self._recv(l))
        except OSError:
            self.close()
            raise
        return b"".join(out)

    def can_write(self):
        """Neuere Skripte (ab SLv2) können schreiben; ältere antworten hier mit Nullen."""
        try:
            return self.read(0xFFFFFFFD, 8)[:4] == b"SLv2"
        except OSError:
            return False

    def write(self, addr, data):
        if not self.sock:
            raise OSError("nicht verbunden")
        if not self.can_write():
            raise OSError("Das mGBA-Skript ist noch die alte Version – mGBA einmal über die App neu starten.")
        data = bytes(data)
        try:
            self.sock.sendall(struct.pack("<III", 0xFFFFFFFE, len(data), addr & 0xFFFFFFFF) + data)
            ok = self._recv(1)
        except OSError:
            self.close()
            raise
        if ok != b"\1":
            raise OSError("mGBA hat das Schreiben abgelehnt.")

    def still_same(self):
        try:
            return self.read(0xFFFFFFFF, 8)[:4].decode("ascii", "replace") == self.code
        except OSError:
            return False

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
