param(
    [Parameter(Mandatory)] [string]$WebViewSdk,
    [Parameter(Mandatory)] [string]$WebViewInstaller,
    [Parameter(Mandatory)] [string]$InnoCompiler
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$payload = Join-Path $root 'dist\DeTap-Portable'
$target = Join-Path $root 'dist\DeTap-Desktop-Preview'
$deps = Join-Path $root 'dist\build-deps'
$sdk = (Resolve-Path -LiteralPath $WebViewSdk).Path
$core = Join-Path $sdk 'lib\net462\Microsoft.Web.WebView2.Core.dll'
$forms = Join-Path $sdk 'lib\net462\Microsoft.Web.WebView2.WinForms.dll'
if (!(Test-Path -LiteralPath (Join-Path $payload 'runtime\python.exe'))) {
    throw '请先用 build-portable.ps1 生成运行环境。'
}
& robocopy $payload $target /E /R:1 /W:1 /NFL /NDL /NJH /NJS /NP /XD __pycache__ /XF DeTap.exe '便携版说明.txt'
if ($LASTEXITCODE -ge 8) { throw '复制运行环境失败。' }
Get-ChildItem (Join-Path $root 'app') -Filter '*.py' -File | Copy-Item -Destination (Join-Path $target 'app')
Copy-Item -Recurse -Force (Join-Path $root 'app\static') (Join-Path $target 'app')
Copy-Item -LiteralPath $core,$forms,(Join-Path $sdk 'runtimes\win-x64\native\WebView2Loader.dll') -Destination $target
Copy-Item -LiteralPath (Join-Path $sdk 'LICENSE.txt') -Destination (Join-Path $target 'WebView2-LICENSE.txt')
Copy-Item -LiteralPath (Join-Path $sdk 'NOTICE.txt') -Destination (Join-Path $target 'WebView2-NOTICE.txt')
New-Item -ItemType Directory -Force -Path $deps | Out-Null
$bootstrapper = Join-Path $deps 'MicrosoftEdgeWebview2Setup.exe'
if ((Resolve-Path -LiteralPath $WebViewInstaller).Path -ne $bootstrapper) {
    Copy-Item -LiteralPath $WebViewInstaller -Destination $bootstrapper
}
$checkpoints = Join-Path $target 'models\torch\hub\checkpoints'
Copy-Item -LiteralPath (Join-Path $target 'runtime\Lib\site-packages\demucs\remote\htdemucs_6s.yaml') -Destination $checkpoints
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
& $compiler /nologo /target:winexe /platform:x64 /reference:System.Windows.Forms.dll /reference:System.Drawing.dll "/reference:$core" "/reference:$forms" "/win32icon:$PSScriptRoot\DeTap.ico" "/win32manifest:$PSScriptRoot\DeTap.manifest" "/out:$target\DeTap-Next.exe" (Join-Path $PSScriptRoot 'DesktopWindow.cs')
if ($LASTEXITCODE -ne 0) { throw '编译 DeTap 桌面窗口失败。' }
& $InnoCompiler /Qp (Join-Path $PSScriptRoot 'DeTap.iss')
if ($LASTEXITCODE -ne 0) { throw '生成 DeTap-Setup.exe 失败。' }
