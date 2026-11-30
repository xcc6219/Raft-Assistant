param([string]$PythonPath)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
if (-not $PythonPath) {
    if (Test-Path -LiteralPath 'D:\Anaconda\python.exe') {
        $PythonPath = 'D:\Anaconda\python.exe'
    } else {
        $PythonPath = (Get-Command python.exe -ErrorAction Stop).Source
    }
}
& $PythonPath -B -X utf8 -m unittest discover -s main/tests -v
if ($LASTEXITCODE -ne 0) { throw '回归检查未通过，停止构建。' }
$buildRoot = Join-Path ([IO.Path]::GetTempPath()) ('raft-build-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $buildRoot | Out-Null
$previousCache = $env:PYINSTALLER_CONFIG_DIR
try {
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $buildRoot 'cache'
    $isolatedRoot = Join-Path $buildRoot 'venv'
    & $PythonPath -B scripts/prepare_build_env.py $isolatedRoot
    if ($LASTEXITCODE -ne 0) { throw '临时构建环境准备失败，原环境和 exe 保留。' }
    $buildPython = Join-Path $isolatedRoot 'Scripts\python.exe'
    $staging = Join-Path $buildRoot 'dist'
    $defaultData = (Join-Path $projectRoot 'main\configs\config.json') + ';configs'
    & $buildPython -B -X utf8 -m PyInstaller --noconfirm --clean --onefile --console --name 'RAFT助手' --distpath $staging --workpath (Join-Path $buildRoot 'work') --specpath $buildRoot --hidden-import tools --hidden-import bobber_memory --hidden-import memory_calibration --add-data $defaultData (Join-Path $projectRoot 'main\code\main.py')
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller 构建失败，原 exe 保留。' }
    $artifact = Join-Path $staging 'RAFT助手.exe'
    & $artifact --selftest
    if ($LASTEXITCODE -ne 0) { throw '新 exe 自检失败，原 exe 保留。' }
    & $artifact --check-startup
    if ($LASTEXITCODE -ne 0) { throw '新 exe 实际窗口启动检查失败，原 exe 保留。' }
    $existing = Join-Path $projectRoot 'RAFT助手.exe'
    Copy-Item -LiteralPath $artifact -Destination $existing -Force
    Write-Output ('已更新：' + $existing)
} finally {
    $env:PYINSTALLER_CONFIG_DIR = $previousCache
    $resolvedBuild = [IO.Path]::GetFullPath($buildRoot)
    $resolvedTemp = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
    if ($resolvedBuild.StartsWith($resolvedTemp, [StringComparison]::OrdinalIgnoreCase) -and (Split-Path -Leaf $resolvedBuild).StartsWith('raft-build-')) {
        Remove-Item -LiteralPath $resolvedBuild -Recurse -Force
    }
}
