#ifndef Version
  #error Version is required
#endif

[Setup]
AppId={{8023CA49-20D5-4966-BBA4-54B4A04AAAA1}
AppName=Universal Video Downloader
AppVersion={#Version}
AppPublisher=vemodalen-x
DefaultDirName={localappdata}\Programs\Universal Video Downloader
DefaultGroupName=Universal Video Downloader
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
SetupIconFile=..\assets\app_icon_v2.ico
UninstallDisplayIcon={app}\UniversalVideoDownloader.exe
LicenseFile=..\LICENSE
OutputDir=..\dist
OutputBaseFilename=UniversalVideoDownloader-v{#Version}-windows-x64-setup
Compression=lzma2
SolidCompression=yes

[Files]
Source: "..\dist\UniversalVideoDownloader\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Universal Video Downloader"; Filename: "{app}\UniversalVideoDownloader.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Universal Video Downloader"; Filename: "{app}\UniversalVideoDownloader.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"; Flags: unchecked
