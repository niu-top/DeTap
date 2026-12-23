param(
    [Parameter(Mandatory)] [string]$SourcePython,
    [string]$CpuWheelDirectory,
    [switch]$ReuseCpuPackages
)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$output = Join-Path $project 'dist\DeTap-Portable'
$runtime = Join-Path $output 'runtime'
$packages = Join-Path $runtime 'Lib\site-packages'
$base = & $SourcePython -c 'import sys; print(sys.base_prefix)'
$sourcePackages = (& $SourcePython -c 'import json, sysconfig; print(json.dumps(sysconfig.get_path("purelib")))') | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $base)) { throw '找不到用于构建的 Python。' }

function Copy-Tree($from, $to, $options) {
    & robocopy $from $to /E /R:1 /W:1 /NFL /NDL /NJH /NJS /NP @options
    if ($LASTEXITCODE -ge 8) { throw "复制失败：$from" }
}

New-Item -ItemType Directory -Force -Path $packages,(Join-Path $output 'tools'),(Join-Path $output 'app'),(Join-Path $output 'poc') | Out-Null
Get-ChildItem -LiteralPath $base -File | Where-Object Name -Match '^(python.*\.(exe|dll)|vcruntime.*\.dll|LICENSE\.txt)$' | Copy-Item -Destination $runtime
Copy-Tree (Join-Path $base 'DLLs') (Join-Path $runtime 'DLLs') @()
Copy-Tree (Join-Path $base 'tcl') (Join-Path $runtime 'tcl') @()
Copy-Tree (Join-Path $base 'Lib') (Join-Path $runtime 'Lib') @('/XD','site-packages','__pycache__','test','tests','idlelib','ensurepip')
Copy-Tree $sourcePackages $packages @('/XD','__pycache__','torch','torchaudio','torchgen','functorch','torch-*','torchaudio-*','bin','tests')
if (!$ReuseCpuPackages -or !(Test-Path (Join-Path $packages 'torch\__init__.py'))) {
    $wheelOptions = @('--index-url','https://download-r2.pytorch.org/whl/cpu','torch==2.9.1+cpu','torchaudio==2.9.1+cpu')
    if ($CpuWheelDirectory) {
        $wheelOptions = @(
            (Join-Path $CpuWheelDirectory 'torch-2.9.1+cpu-cp312-cp312-win_amd64.whl'),
            (Join-Path $CpuWheelDirectory 'torchaudio-2.9.1+cpu-cp312-cp312-win_amd64.whl')
        )
    }
    & $SourcePython -m pip install --disable-pip-version-check --no-deps --upgrade --target $packages @wheelOptions
    if ($LASTEXITCODE -ne 0) { throw 'CPU 版 PyTorch 安装失败。' }
}
Copy-Tree (Join-Path $project 'app\static') (Join-Path $output 'app\static') @()
Copy-Tree (Join-Path $project 'poc\models') (Join-Path $output 'poc\models') @()
Get-ChildItem (Join-Path $project 'app') -File | Where-Object Extension -In '.py','.onnx' | Copy-Item -Destination (Join-Path $output 'app')
foreach ($name in @('analyze.py','chord_ext.py')) {
    Copy-Item -LiteralPath (Join-Path $project "poc\$name") -Destination (Join-Path $output 'poc')
}
$checkpoint = Join-Path $output 'models\torch\hub\checkpoints'
New-Item -ItemType Directory -Force -Path $checkpoint | Out-Null
foreach ($name in @('5c90dfd2-34c22ccb.th','beat_this-final0.ckpt')) {
    Copy-Item -LiteralPath (Join-Path $env:USERPROFILE ".cache\torch\hub\checkpoints\$name") -Destination $checkpoint
}
Copy-Item -LiteralPath (Join-Path $packages 'demucsemotehtdemucs_6s.yaml') -Destination $checkpoint
$ffmpeg = (Get-Command ffmpeg.exe).Source
Copy-Item -LiteralPath $ffmpeg -Destination (Join-Path $output 'tools')
Copy-Item -LiteralPath (Join-Path (Split-Path -Parent $ffmpeg) 'ffprobe.exe') -Destination (Join-Path $output 'tools')
$ffmpegNotice = Join-Path (Split-Path -Parent (Split-Path -Parent $ffmpeg)) 'LICENSE'
if (Test-Path -LiteralPath $ffmpegNotice) { Copy-Item -LiteralPath $ffmpegNotice -Destination (Join-Path $output 'tools\FFmpeg-LICENSE.txt') }
Copy-Item -LiteralPath (Join-Path $PSScriptRoot '便携版说明.txt') -Destination $output

$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
& $compiler /nologo /target:winexe /platform:x64 /reference:System.Windows.Forms.dll "/out:$output\DeTap.exe" (Join-Path $PSScriptRoot 'Launcher.cs')
if ($LASTEXITCODE -ne 0) { throw 'DeTap.exe 编译失败。' }
& (Join-Path $runtime 'python.exe') -E -s -c 'import torch, torchaudio, onnxruntime, librosa, tkinter; assert torch.version.cuda is None; print(torch.__version__)'
if ($LASTEXITCODE -ne 0) { throw '便携运行环境自检失败。' }
Write-Output (Join-Path $output 'DeTap.exe')
