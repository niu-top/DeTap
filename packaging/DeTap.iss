[Setup]
AppId={{A22020C0-B0B2-47AE-9FA7-28308CAD854A}
AppName=DeTap
AppVersion=0.1.3
DefaultDirName={code:DefaultInstallDir}
DisableDirPage=no
DefaultGroupName=DeTap
UninstallDisplayIcon={app}\DeTap.exe
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\dist
OutputBaseFilename=DeTap-Setup-0.1.3
SetupIconFile=DeTap.ico
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
AppMutex=Local\DeTap.Desktop
RestartApplications=no

[Languages]
Name: "zhcn"; MessagesFile: "compiler:Default.isl"

[Messages]
SetupWindowTitle=安装 %1
ButtonBack=< 上一步
ButtonNext=下一步 >
ButtonInstall=安装
ButtonBrowse=浏览…
ButtonWizardBrowse=浏览…
ButtonCancel=取消
ButtonFinish=完成
WizardSelectDir=选择安装位置
SelectDirDesc=选择 [name] 的安装位置
SelectDirLabel3=安装程序会将 [name] 安装到下方目录。
SelectDirBrowseLabel=点击“浏览”更换目录，或者点击“下一步”继续。
WizardReady=准备安装
ReadyLabel1=可以安装 [name] 了。
ReadyLabel2a=点击“安装”继续，或者返回修改目录。
ReadyLabel2b=点击“安装”继续。
WizardInstalling=正在安装
InstallingLabel=正在安装 [name]，请稍候。
WizardPreparing=准备安装
PreparingDesc=正在准备安装 [name]。
ApplicationsFound=下列进程正在使用安装程序需要更新的文件。请先确认 DeTap 的分析任务已完成，再继续关闭进程。
ApplicationsFound2=下列进程正在使用安装程序需要更新的文件。请先确认 DeTap 的分析任务已完成，再继续关闭进程。
CloseApplications=自动关闭占用文件的进程
DontCloseApplications=暂不关闭进程
ErrorCloseApplications=安装程序无法关闭所有占用文件的进程。请关闭 DeTap 后再试。
StatusClosingApplications=正在关闭占用文件的进程…
FinishedHeadingLabel=[name] 安装完成
FinishedLabel=可以通过桌面或开始菜单打开 [name]。
FinishedLabelNoIcons=[name] 已安装完成。

[Files]
Source: "..\dist\DeTap-Desktop-Preview\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "*.pyc,__pycache__,DeTap.exe,DeTap-Next.exe"
Source: "..\dist\DeTap-Desktop-Preview\DeTap-Next.exe"; DestDir: "{app}"; DestName: "DeTap.exe"; Flags: ignoreversion
Source: "..\dist\build-deps\MicrosoftEdgeWebview2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Icons]
Name: "{userdesktop}\DeTap"; Filename: "{app}\DeTap.exe"
Name: "{group}\DeTap"; Filename: "{app}\DeTap.exe"

[Run]
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "正在安装桌面组件…"; Check: NeedsWebView
Filename: "{app}\DeTap.exe"; Description: "打开 DeTap"; Flags: nowait postinstall skipifsilent

[Code]
function DefaultInstallDir(Param: String): String;
begin
  if DirExists('D:\') then
    Result := 'D:\Apps\DeTap'
  else
    Result := ExpandConstant('{localappdata}\Programs\DeTap');
end;

procedure InitializeWizard;
begin
  WizardForm.SelectDirLabel.Caption := '请选择 DeTap 的安装目录。曲库和缓存会存放在旁边的 “DeTap Data” 文件夹。';
end;

function NeedsWebView: Boolean;
var
  Version: String;
  Path: String;
begin
  Path := 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  Result := not (
    (RegQueryStringValue(HKCU, Path, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0')) or
    (RegQueryStringValue(HKLM32, Path, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0')) or
    (RegQueryStringValue(HKLM64, Path, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0')));
end;
