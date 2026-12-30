; Windows installer. Built by .github/workflows/build.yml; needs dist\HEC from PyInstaller.
#ifndef Version
  #define Version "1.0.0"
#endif
[Setup]
AppId={{6B0C1D52-7E0B-4C1E-9D0E-6A9C2F4B7E31}
AppName=Home Entertainment Center
AppVersion={#Version}
AppPublisher=infernalzeus
AppPublisherURL=https://infernalzeus.github.io/Home-Entertainment-Center/
DefaultDirName={autopf}\HEC
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\out
OutputBaseFilename=Home-Entertainment-Center-Setup
SetupIconFile=HEC.ico
UninstallDisplayIcon={app}\HEC.exe
UninstallDisplayName=Home Entertainment Center
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
[Tasks]
Name: desktop; Description: "Put Home Entertainment Center on the desktop"
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
; shortcuts of versions before 1.2.4
Type: files; Name: "{autoprograms}\HEC.lnk"
Type: files; Name: "{autodesktop}\HEC.lnk"
[Files]
Source: "..\dist\HEC\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
[Icons]
Name: "{autoprograms}\Home Entertainment Center"; Filename: "{app}\HEC.exe"; Check: Menu
Name: "{autodesktop}\Home Entertainment Center"; Filename: "{app}\HEC.exe"; Tasks: desktop
[Run]
Filename: "{app}\HEC.exe"; Description: "Open Home Entertainment Center now"; Flags: nowait postinstall skipifsilent
; an update started inside the app: open the new version again; the page that is still open finds it
Filename: "{app}\HEC.exe"; Parameters: "--no-browser"; Flags: nowait; Check: Reopen
; shortcuts made later, in Settings
[UninstallDelete]
Type: files; Name: "{autodesktop}\Home Entertainment Center.lnk"
Type: files; Name: "{autoprograms}\Home Entertainment Center.lnk"
Type: files; Name: "{userstartup}\Home Entertainment Center.lnk"
[Code]
function Reopen: Boolean;
begin
  Result := Pos('/REOPEN', Uppercase(GetCmdTail)) > 0;
end;

// an update from inside the app does not bring back a Start menu entry that was taken away
function Menu: Boolean;
begin
  Result := not Reopen or FileExists(ExpandConstant('{autoprograms}\Home Entertainment Center.lnk'));
end;
