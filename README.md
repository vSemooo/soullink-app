# SoulLink (Test)

Eigene App für den SoulLink-Tracker: Installer, Updates über GitHub-Releases, später Emulator-Verwaltung,
ROM-Bibliothek und Randomizer. **Testphase** – der bisherige Tracker liegt weiter in `soullink-tracker`.

## Aufbau
| Ordner | Inhalt |
|---|---|
| `app/` | der Tracker (Startfenster, Oberfläche, Regeln, Spielerkennung, Overlay) + `updater.py` |
| `starter/` | `start_app.py` → wird zur `SoulLink.exe`; `STARTER_VERSION` |
| `bauen/` | `Bauen.bat` (EXE + Installer), `SoulLink.iss` (Inno Setup) |
| `VERSION` | aktuelle Versionsnummer, z. B. `0.1.0` |

Installiert wird nach `%LOCALAPPDATA%\SoulLink` (ohne Admin-Rechte):
`SoulLink.exe`, `app\` (aus dem neuesten Release) und `daten\` (Runs, Einstellungen, `protokoll.txt` –
wird von Updates nie angefasst).

## Bauen
Passiert automatisch: Sobald ein Release veröffentlicht wird, baut GitHub (Actions → „Bauen“) auf einem
Windows-Rechner `SoulLink.exe` und `SoulLink-Setup.exe` und hängt beide an das Release.
Ohne Release testen: **Actions → Bauen → Run workflow** → Download unter „Artifacts“.
Von Hand geht es weiterhin mit `bauen\Bauen.bat` (braucht Python und Inno Setup 6).

## Ein Update veröffentlichen
1. Änderungen committen und pushen – **noch kommt nichts bei den Spielern an**.
2. `VERSION` hochzählen (z. B. `0.1.1`), committen, pushen.
3. GitHub → **Releases → Draft a new release** → Tag `v0.1.1` (neu anlegen) → Titel + kurz, was neu ist.
   In der Testphase **„Set as a pre-release“** anhaken → **Publish release**.
4. Nach ein paar Minuten hängen `SoulLink.exe` und `SoulLink-Setup.exe` automatisch am Release.
   Wurde `starter/STARTER_VERSION` erhöht, ersetzt sich die installierte EXE beim nächsten Start selbst.

Laufende Apps zeigen nach spätestens ein paar Minuten „⬆ Update v0.1.1 – jetzt neu starten“; beim nächsten
Start wird es ohnehin installiert. Ohne Release bleibt alles beim Alten.
