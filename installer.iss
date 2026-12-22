; 万象下载器 安装包（Inno Setup 6）
; 由 打包.bat 调用：ISCC /DAppVersion=x.y.z installer.iss
; 先运行 PyInstaller 生成 dist\万象下载器，再打成安装包 dist\installer\WanxiangDownloader-x.y.z-windows-setup.exe
;
; 装在当前用户的 %LOCALAPPDATA%\Programs 下，不需要管理员权限。
; 设置、历史记录、登录信息、头像、日志在 %APPDATA%\WanxiangDownloader，卸载时保留（重装后还在）。

#ifndef AppVersion
  #error AppVersion must be supplied by the build script
#endif
#define AppName "万象下载器"
; exe 用英文名：exe 文件名是中文时，部分电脑一启动约 5 秒就闪退（GitHub #5、#21），改成英文就好。
; 快捷方式、开始菜单、卸载列表里显示的名字照旧是 AppName（中文）
#define AppExe "WanxiangDownloader.exe"
#define SrcDir "dist\万象下载器"
; 和软件里的 APP_ID（app\__init__.py）一致：系统通知最上面显示软件名、任务栏把固定的图标和打开的窗口认成同一个，都靠它
#define AppUserModelID "WanxiangDownloader.App"

[Setup]
; AppId 不要改：升级安装靠它认出是同一个软件
AppId={{6BC09C5E-0DFA-4F35-9919-082FA0D1FF9A}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=ynrlabsjwmsioakehdka-sketch
AppPublisherURL=https://github.com/ynrlabsjwmsioakehdka-sketch/link-downloader
AppSupportURL=https://github.com/ynrlabsjwmsioakehdka-sketch/link-downloader/issues
AppUpdatesURL=https://github.com/ynrlabsjwmsioakehdka-sketch/link-downloader/releases
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=dist\installer
OutputBaseFilename=WanxiangDownloader-{#AppVersion}-windows-setup
SetupIconFile=app\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; 升级时如果软件开着，先关掉它（托盘里的也算）
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}

[Languages]
Name: "chs"; MessagesFile: "installer\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "在桌面创建快捷方式"; GroupDescription: "快捷方式："

[Files]
; 只装程序本身；就算 dist 文件夹里有旧版留下的个人数据，也不会打进安装包
Source: "{#SrcDir}\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; 升级时清掉上一版的程序文件，避免新旧文件混在一起
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
; 带上 AppUserModelID：系统通知最上面才显示「万象下载器」和图标（没有的话显示 WanxiangDownloader.App）
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "{#AppUserModelID}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon; AppUserModelID: "{#AppUserModelID}"

[Run]
Filename: "{app}\{#AppExe}"; Description: "现在打开{#AppName}"; Flags: nowait postinstall skipifsilent
; 软件内更新是静默安装（/SILENT，只显示进度）：装完直接打开新版
Filename: "{app}\{#AppExe}"; Flags: nowait; Check: WizardSilent

[Messages]
chs.WelcomeLabel2=将在你的电脑上安装 [name/ver]。%n%n一个输入框，解析视频和网盘分享链接。%n%n设置、历史记录和登录信息保存在你的用户数据文件夹里，以后升级或重装都不会丢。

[Code]
// Only remove the startup entry owned by the copy being uninstalled.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Command: String;
  Key: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    Key := 'Software\Microsoft\Windows\CurrentVersion\Run';
    if RegQueryStringValue(HKCU, Key, 'WanxiangDownloader', Command) and
       (CompareText(Command, ExpandConstant('"{app}\{#AppExe}" --autostart')) = 0) then
      RegDeleteValue(HKCU, Key, 'WanxiangDownloader');
  end;
end;

// 更新请求仅等待发起进程，不强制结束同目录的其他程序。
function OpenProcess(Access: Cardinal; Inherit: Boolean; PID: Cardinal): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(Handle: THandle; Milliseconds: Cardinal): Cardinal;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode, PID: Integer;
  Parent: THandle;
begin
  Result := '';
  PID := StrToIntDef(ExpandConstant('{param:WANXIANGPID|0}'), 0);
  if PID > 0 then
  begin
    Parent := OpenProcess($00100000, False, PID);
    if Parent <> 0 then
    begin
      try
        if WaitForSingleObject(Parent, 60000) <> 0 then
        begin
          Result := '旧版尚未退出，请在关闭程序后重试。';
          Exit;
        end;
      finally
        CloseHandle(Parent);
      end;
    end;
  end;
  if not FileExists(ExpandConstant('{app}\{#AppExe}')) then
  begin
    if DirExists(ExpandConstant('{app}\_internal')) then
      Result := '这个目录包含其他程序的文件，请选择一个空目录。';
    Exit;
  end;
  Exec(ExpandConstant('{sys}\attrib.exe'), '-R "' + ExpandConstant('{app}\_internal') + '\*" /S /D', '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
end;
