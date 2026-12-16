; PrismDock Windows Setup Wizard Script (Inno Setup 6)
; Built via: python scripts/build_exe.py --release
;   or:      ISCC.exe /DAppVersion=1.0.0 installer\PrismDock.iss

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef AppDistDir
  #define AppDistDir "..\dist\PrismDock"
#endif

#define AppName "PrismDock"
#define AppPublisher "PrismDock Open Source"
#define AppURL "https://github.com/silestar/prism-dock"
#define AppExeName "PrismDock.exe"

[Setup]
AppId={{E6F79B2D-8C44-4A6C-9D31-5B8E4A0B1F90}}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
AppUpdatesURL={#AppURL}/releases
; Install per-user into %LOCALAPPDATA%\PrismDock by default so ./data/ beside PrismDock.exe
; is always writable without UAC elevation, while still allowing custom install directory selection.
PrivilegesRequired=lowest
DefaultDirName={localappdata}\{#AppName}
DisableDirPage=no
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\release
OutputBaseFilename=PrismDock-{#AppVersion}-win64-setup
SetupIconFile=..\assets\prismdock.ico
UninstallDisplayIcon={app}\{#AppExeName}
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#AppDistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "data\*,engines\*,profiles\*,logs\*,tmp\*,*.local.*,*.db,*.db-wal,*.db-shm,*.dpapi"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
