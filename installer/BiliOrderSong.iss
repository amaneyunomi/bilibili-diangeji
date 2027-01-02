#define MyAppName "bilibili主播助手"
#define MyAppVersion "1.0.5"
#define MyAppPublisher "amaneyunomi"
#define MyAppURL "https://github.com/amaneyunomi/bilibili-diangeji"
#define MyAppExeName "BiliOrderSong.exe"

#ifndef SourceDir
  #define SourceDir "..\out\publish\folder"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{8F3A1D62-6B4C-4E19-9D2A-7C5E0B1F4A83}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={localappdata}\Programs\BiliOrderSong
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutputDir}
OutputBaseFilename=BiliOrderSong-Setup-{#MyAppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
WizardSizePercent=110
DisableProgramGroupPage=yes
DisableWelcomePage=no
CloseApplications=yes
RestartApplications=no
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesAssociations=no
LicenseFile=..\LICENSE

[Languages]
Name: "chinesesimp"; MessagesFile: "Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
function IsBiliOrderRunning(): Boolean;
var
  ResultCode: Integer;
begin
  Result := False;
  if Exec('cmd.exe', '/c tasklist /FI "IMAGENAME eq BiliOrderSong.exe" | find /I "BiliOrderSong.exe" >nul', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Result := (ResultCode = 0);
end;

procedure CloseRunningApp();
var
  ResultCode: Integer;
  I: Integer;
begin
  for I := 1 to 5 do
  begin
    Exec('taskkill.exe', '/IM BiliOrderSong.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Sleep(800);
    if not IsBiliOrderRunning() then Break;
  end;
  Exec('taskkill.exe', '/IM BiliOrderSong.exe /F', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(800);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  CloseRunningApp();
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  InternalDir: String;
begin
  if CurStep = ssPostInstall then
  begin
    InternalDir := ExpandConstant('{app}\_internal');
    if DirExists(InternalDir) and FileExists(ExpandConstant('{app}\BiliOrderSong.Core.dll')) then
    begin
      if FileExists(InternalDir + '\python312.dll') or FileExists(InternalDir + '\python311.dll') or
         FileExists(InternalDir + '\python310.dll') or FileExists(InternalDir + '\python313.dll') or
         DirExists(InternalDir + '\PySide6') then
        DelTree(InternalDir, True, True, True);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
  Code: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    Exec('taskkill.exe', '/IM BiliOrderSong.exe /F', '', SW_HIDE, ewWaitUntilTerminated, Code);
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{userappdata}\BiliOrderSong');
    if DirExists(DataDir) and not UninstallSilent() then
    begin
      if MsgBox('是否同时删除用户配置、历史记录和登录状态？' + #13#10 + DataDir, mbConfirmation, MB_YESNO) = IDYES then
        DelTree(DataDir, True, True, True);
    end;
  end;
end;
