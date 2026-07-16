; RosieCut Windows installer (Inno Setup 6).
; Built in CI: pyinstaller onedir -> dist\RosieCut\, then
;   ISCC.exe /DAppVersion=<ver> installer.iss  -> installer\RosieCut-Setup-<ver>-win-x64.exe

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{8F2B6C1D-9E47-4A53-B0D8-3C61F5E7A924}
AppName=RosieCut
AppVersion={#AppVersion}
AppPublisher=FIONN191
AppPublisherURL=https://github.com/FIONN191/rosiecut
DefaultDirName={autopf}\RosieCut
DefaultGroupName=RosieCut
DisableProgramGroupPage=yes
; per-user install: no admin prompt, friendlier for an unsigned app
PrivilegesRequired=lowest
OutputDir=installer
OutputBaseFilename=RosieCut-Setup-{#AppVersion}-win-x64
SetupIconFile=RosieCut.ico
UninstallDisplayIcon={app}\RosieCut.exe
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\RosieCut\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\RosieCut"; Filename: "{app}\RosieCut.exe"
Name: "{autodesktop}\RosieCut"; Filename: "{app}\RosieCut.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\RosieCut.exe"; Description: "{cm:LaunchProgram,RosieCut}"; Flags: nowait postinstall skipifsilent
