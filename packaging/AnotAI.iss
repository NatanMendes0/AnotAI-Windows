#ifndef AppVersion
  #error AppVersion deve corresponder a anotai.VERSION
#endif

[Setup]
AppId=anotAI.Windows
AppName=anotAI
AppVersion={#AppVersion}
AppPublisher=Natan Mendes
DefaultDirName={localappdata}\Programs\AnotAI
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
SetupIconFile=AnotAI.ico
UninstallDisplayIcon={app}\AnotAI.exe
OutputDir=..
OutputBaseFilename=AnotAI-windows-x64-v{#AppVersion}-Setup
Compression=lzma2/fast
SolidCompression=yes

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Files]
Source: "..\dist\AnotAI\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\anotAI"; Filename: "{app}\AnotAI.exe"; WorkingDir: "{app}"

[Run]
Filename: "{app}\AnotAI.exe"; Description: "Abrir o anotAI"; Flags: postinstall nowait skipifsilent
