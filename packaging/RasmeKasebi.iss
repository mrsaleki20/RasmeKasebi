#ifndef BuildArchitectures
  #define BuildArchitectures "x64"
#endif
#define ProductName "رسم کاسبی"
#define PublisherName "گروه تجاری الماس"
#define ProductVersion "0.17.322"
#define ProductExe "RasmeKasebi.exe"

[Setup]
AppId={{8F9D0AE4-8EB4-4B86-AE74-22BD4F930A0C}
AppName={#ProductName}
AppVersion={#ProductVersion}
AppPublisher={#PublisherName}
DefaultDirName={localappdata}\Programs\ALMAS GROUP\Rasme Kasebi
DefaultGroupName={#PublisherName}\{#ProductName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed={#BuildArchitectures}
MinVersion=6.1sp1
OutputDir=..\installer_output
OutputBaseFilename=RasmeKasebi_Setup_{#ProductVersion}
SetupIconFile=rasme_kasebi.ico
UninstallDisplayIcon={app}\{#ProductExe}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
Uninstallable=yes

[Languages]
Name: "fa"; MessagesFile: "Farsi.isl"

[Tasks]
Name: "desktopicon"; Description: "ایجاد میانبر روی میزکار"; GroupDescription: "میانبرها:"; Flags: unchecked

[Dirs]
Name: "{app}"; Permissions: users-modify

[Files]
Source: "..\dist\RasmeKasebi\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\RasmeKasebi_Bale_Background.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\VERSION.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\INSTALL_BALE_BACKGROUND.vbs"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\REMOVE_BALE_BACKGROUND.vbs"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\packaging\INSTALL_README_FA.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#PublisherName}\{#ProductName}"; Filename: "{app}\{#ProductExe}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#ProductName}"; Filename: "{app}\{#ProductExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#ProductExe}"; Description: "اجرای رسم کاسبی"; WorkingDir: "{app}"; Flags: postinstall nowait skipifsilent

; Deliberately no UninstallDelete entry: customer databases, licenses, tokens,
; preferences and backups under %LOCALAPPDATA% must survive application removal.

[UninstallRun]
Filename: "{sys}\wscript.exe"; Parameters: """{app}\REMOVE_BALE_BACKGROUND.vbs"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveRasmeKasebiBaleWorker"
