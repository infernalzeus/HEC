; Windows installer. Built by .github/workflows/build.yml; needs dist\HEC from PyInstaller.
#ifndef Version
  #define Version "1.0.0"
#endif
[Setup]
AppId={{6B0C1D52-7E0B-4C1E-9D0E-6A9C2F4B7E31}
AppName=Home Entertainment Center
AppVersion={#Version}
AppPublisher=infernalzeus
AppPublisherURL=https://infernalzeus.github.io/HEC/
DefaultDirName={autopf}\HEC
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\out
OutputBaseFilename=HEC-Setup
SetupIconFile=HEC.ico
UninstallDisplayIcon={app}\HEC.exe
UninstallDisplayName=Home Entertainment Center (HEC)
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
[Tasks]
Name: desktop; Description: "Put HEC on the desktop"
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
[Files]
Source: "..\dist\HEC\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
[Icons]
Name: "{autoprograms}\HEC"; Filename: "{app}\HEC.exe"; Comment: "Home Entertainment Center"
Name: "{autodesktop}\HEC"; Filename: "{app}\HEC.exe"; Tasks: desktop
[Run]
Filename: "{app}\HEC.exe"; Description: "Open HEC now"; Flags: nowait postinstall skipifsilent
