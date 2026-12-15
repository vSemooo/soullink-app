; Installer für SoulLink (Inno Setup 6) – wird von "Bauen.bat" benutzt.
; Installiert in den Benutzerordner, ohne Admin-Rechte. Runs (Ordner "daten") bleiben beim Deinstallieren erhalten.
#define AppVer GetEnv("SOULLINK_VERSION")
#if AppVer == ""
  #define AppVer "0.0.0"
#endif

[Setup]
AppId={{6C1E2B57-5A0B-4E5F-9D1F-50E11A5C0A11}
AppName=SoulLink
AppVersion={#AppVer}
AppPublisher=Semo & Almir
DefaultDirName={localappdata}\SoulLink
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputBaseFilename=SoulLink-Setup
OutputDir=ausgabe
SetupIconFile=..\starter\SoulLink.ico
UninstallDisplayIcon={app}\SoulLink.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "de"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
Name: "desktop"; Description: "Verknüpfung auf dem Desktop"; GroupDescription: "Zusätzlich:"

[Files]
Source: "ausgabe\SoulLink.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\SoulLink"; Filename: "{app}\SoulLink.exe"
Name: "{userdesktop}\SoulLink"; Filename: "{app}\SoulLink.exe"; Tasks: desktop

[Run]
Filename: "{app}\SoulLink.exe"; Description: "SoulLink jetzt starten"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\app"
Type: files; Name: "{app}\SoulLink.old.exe"
