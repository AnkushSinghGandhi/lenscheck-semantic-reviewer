; The Windows installer for the desktop app: a per-user install (no admin prompt), a Start menu entry and an
; uninstaller. publish.yml builds it from PyInstaller's dist\Lenscheck folder with
;   ISCC /DAppVersion=X.Y.Z packaging\windows\lenscheck.iss
; The AppId stays the same forever, so a newer installer upgrades the installed app in place.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{CD9B8E6F-9243-4ECA-A55D-8D0265F620A5}
AppName=Lenscheck
AppVersion={#AppVersion}
AppPublisher=Ankush Singh Gandhi
AppPublisherURL=https://lenscheck.dev
AppSupportURL=https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues
DefaultDirName={autopf}\Lenscheck
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist
OutputBaseFilename=Lenscheck-{#AppVersion}-windows-x64-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\Lenscheck.exe
SetupIconFile=..\lenscheck.ico

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\..\dist\Lenscheck\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Lenscheck"; Filename: "{app}\Lenscheck.exe"
Name: "{autodesktop}\Lenscheck"; Filename: "{app}\Lenscheck.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Lenscheck.exe"; Description: "{cm:LaunchProgram,Lenscheck}"; Flags: nowait postinstall skipifsilent
