"""Diagnose: findet der Tracker melonDS und das Spiel? Ergebnis in diagnose.txt."""
import os, struct, sys, traceback
HERE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
sys.path.insert(0, HERE)
out = []
def log(*a):
    line = " ".join(str(x) for x in a); print(line, flush=True); out.append(line)
try:
    import memreader, pkm4, pkm5
    log("Python", sys.version.split()[0], sys.platform)
    procs = memreader.find_emulator_pids()
    log("Emulator-Prozesse:", procs)
    for pid, name in procs:
        p = memreader.Proc(pid)
        regs = list(p.regions())
        log(f"  {name} ({pid}): {len(regs)} lesbare Bereiche, {sum(s for _, s in regs)//2**20} MB")
        hits = []
        for start, size in regs:
            pos = 0
            while pos < size:
                n = min(memreader.CHUNK + 16, size - pos)
                data = p.read(start + pos, n)
                if data:
                    for sig, game in memreader.SIGNATURES.items():
                        i = data.find(sig)
                        while i != -1:
                            hits.append((start + pos + i, game, start, size)); i = data.find(sig, i + 1)
                pos += memreader.CHUNK
        log(f"  Signatur-Treffer: {len(hits)}")
        seen = set()
        for addr, game, rstart, rsize in hits:
            base = addr - memreader.SIG_OFFSET
            log(f"    Treffer 0x{addr:X} ({game}) in Bereich 0x{rstart:X}+0x{rsize:X}")
            ram = p.read(base, 0x400000)
            if not ram or len(ram) < 0x400000:
                # stückweise lesen
                parts = []
                for o in range(0, 0x400000, 0x1000):
                    d = p.read(base + o, 0x1000)
                    parts.append(d if d and len(d) == 0x1000 else b"\0" * 0x1000)
                ram = b"".join(parts)
                log("      RAM nur stückweise lesbar")
            key = ram[0x0C30C0:0x0C30C4] + ram[0x100000:0x100040]
            if key in seen:
                log("      (gleicher Inhalt wie vorher)"); continue
            seen.add(key)
            sp = struct.unpack_from("<I", ram, 0x0C30C0)[0]
            log(f"      SavePtr=0x{sp:08X}")
            if game == "platin" and not 0x02000000 <= sp < 0x02400000:
                continue
            dec = pkm4.decode if game == "platin" else pkm5.decode
            size = 236 if game == "platin" else 220
            found = []
            for o in range(0, 0x400000 - 8 - size, 4):
                mx, cnt = struct.unpack_from("<II", ram, o)
                if mx == 6 and 1 <= cnt <= 6:
                    m = dec(ram[o + 8:o + 8 + size])
                    if m:
                        found.append((o, cnt, m["species"], m.get("level")))
            for o, cnt, sp_, lv in found[:12]:
                rel = (0x02000000 + o) - sp if game == "platin" else 0
                log(f"      Team-Struktur bei 0x{0x02000000 + o:08X} (Spielstand+0x{rel:X}): {cnt} Pokémon, Art {sp_}, Lv {lv}")
            if not found:
                log("      keine Team-Struktur gefunden")
            hdr = ram[0x3FFE00:0x3FFE10]
            log(f"      Header: {hdr!r}")
        m = memreader.NDSMemory(pid)
        ok = m.locate(log=log)
        log("  locate():", ok, m.game)
        if ok:
            if m.game == "b2":
                from b2_mem import B2Reader as R
            else:
                from platin_mem import PlatinReader as R
            r = R(m.read)
            log(f"  Spielstand 0x{r.save_base():08X} (Verschiebung {getattr(r, '_delta', 0)})")
            log("  Team:", [(x['species'], x.get('level')) for x in (r.party() or [])])
            log("  Ort:", r.location(), " Orden:", r.badges(), " Box:", len(r.boxes() or []))
except Exception:
    log(traceback.format_exc())
open(os.path.join(HERE, "diagnose.txt"), "w", encoding="utf-8").write("\n".join(out))
log("\nGespeichert in diagnose.txt")
input("Enter zum Beenden …")
