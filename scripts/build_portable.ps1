<#
.SYNOPSIS
  Windows portable packager for Pojun-Genshin-Assistant.

.DESCRIPTION
  Builds a ZIP containing application source, static assets and ASCII-named .bat
  launchers. With -WithEmbed it also downloads the official Python embeddable
  runtime, installs Pillow, and copies tkinter from the local Python so the
  overlay runs on a machine without Python installed.

  Launcher names stay ASCII on purpose: Windows PowerShell 5.1 reads BOM-less
  UTF-8 scripts as ANSI, which previously produced mojibake file names.
#>
param(
    [string]$Version = "v0.6.0",
    [string]$OutDir = "dist",
    [switch]$WithEmbed,
    [switch]$WithOcr,
    [switch]$WithIrminsul,
    [switch]$AlsoCopyToRoot,
    [string]$EmbedZip = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$StageDir = Join-Path $RepoRoot "$OutDir\Pojun-Genshin-Assistant-$Version-portable"
$ZipPath  = Join-Path $RepoRoot "$OutDir\Pojun-Genshin-Assistant-$Version-portable.zip"

if (Test-Path $StageDir) { Remove-Item -Recurse -Force $StageDir }
if (Test-Path $ZipPath)  { Remove-Item -Force $ZipPath }
New-Item -ItemType Directory -Path $StageDir -Force | Out-Null

$RuntimeScripts = @(
    "run_launcher.py",
    "run_overlay_v2.py",
    "configure_gateway.py",
    "sync_theater_season.py",
    "sync_bettergi_assets.py",
    "self_check_live.py",
    "launch_live_overlay.cmd",
    "launch_pojun.cmd"
)

$StageScriptsDir = Join-Path $StageDir "scripts"
New-Item -ItemType Directory -Path $StageScriptsDir -Force | Out-Null
foreach ($sName in $RuntimeScripts) {
    if ($sName -like "eval_*" -or $sName -like "simulate_*" -or $sName -like "train_*") {
        continue
    }
    $sSrc = Join-Path $RepoRoot "scripts\$sName"
    if (Test-Path $sSrc) {
        Copy-Item -Path $sSrc -Destination (Join-Path $StageScriptsDir $sName) -Force
    }
}

$WebView2Map = @(
    @{
        Target = "Microsoft.Web.WebView2.Core.dll"
        Candidates = @(
            (Join-Path $RepoRoot "lib\Microsoft.Web.WebView2.Core.dll"),
            (Join-Path $RepoRoot "Microsoft.Web.WebView2.Core.dll")
        )
    },
    @{
        Target = "Microsoft.Web.WebView2.WinForms.dll"
        Candidates = @(
            (Join-Path $RepoRoot "lib\Microsoft.Web.WebView2.WinForms.dll"),
            (Join-Path $RepoRoot "Microsoft.Web.WebView2.WinForms.dll")
        )
    },
    @{
        Target = "runtimes\win-x64\native\WebView2Loader.dll"
        Candidates = @(
            (Join-Path $RepoRoot "runtimes\win-x64\native\WebView2Loader.dll"),
            (Join-Path $RepoRoot "lib\runtimes\win-x64\native\WebView2Loader.dll"),
            (Join-Path $RepoRoot "lib\WebView2Loader.dll"),
            (Join-Path $RepoRoot "WebView2Loader.dll")
        )
    }
)
foreach ($entry in $WebView2Map) {
    $wvRel = $entry.Target
    $wvSrc = $entry.Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($wvSrc) {
        $wvDst = Join-Path $StageDir $wvRel
        New-Item -ItemType Directory -Path (Split-Path $wvDst -Parent) -Force | Out-Null
        Copy-Item -Path $wvSrc -Destination $wvDst -Force
    } else {
        Write-Warning "WebView2 file not found (skipped): $wvRel"
    }
}

foreach ($rel in @("pojun", "assets\combat_avatar.json", "assets\seasons", "assets\recognition", "assets\theater_recognition.json", "assets\app.ico", "assets\app_icon.png", "models", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md")) {
    $src = Join-Path $RepoRoot $rel
    if (Test-Path $src) {
        $dst = Join-Path $StageDir $rel
        if ((Get-Item $src).PSIsContainer) {
            Copy-Item -Path $src -Destination $dst -Recurse -Force
        } else {
            New-Item -ItemType Directory -Path (Split-Path $dst -Parent) -Force | Out-Null
            Copy-Item -Path $src -Destination $dst -Force
        }
    }
}

Get-ChildItem -Path $StageDir -Recurse -Include "__pycache__","*.pyc" -Force | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# Anti-leakage guard: strip/block sensitive runtime configs, DBs, keys, logs, and PID files from portable package
$IsSensitiveFile = {
    param([System.IO.FileInfo]$f)
    $n = $f.Name.ToLowerInvariant()
    return (
        $f.FullName -like "*\data\config.json" -or
        $n -eq ".env" -or
        $n -like ".env.*" -or
        $n -like "*.db" -or
        $n -like "*.sqlite*" -or
        $n -like "*.jsonl" -or
        $n -like "*.key" -or
        $n -like "*.pem" -or
        $n -like "*.log" -or
        $n -like "*.pid"
    )
}
$MatchedSensitive = Get-ChildItem -Path $StageDir -Recurse -File -Force -ErrorAction SilentlyContinue |
    Where-Object { & $IsSensitiveFile $_ }
if ($MatchedSensitive) {
    foreach ($h in $MatchedSensitive) {
        Remove-Item -Path $h.FullName -Force -ErrorAction SilentlyContinue
    }
}
$RemainingSensitive = Get-ChildItem -Path $StageDir -Recurse -File -Force -ErrorAction SilentlyContinue |
    Where-Object { & $IsSensitiveFile $_ }
if ($RemainingSensitive) {
    $names = ($RemainingSensitive | ForEach-Object { $_.FullName }) -join "; "
    throw "Refusing to package sensitive/runtime files in stage directory: $names"
}

# Content-based secret scan across staged text files (never prints matched secret text)
$TextExtensions = @(
    ".py", ".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".sh",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".txt", ".md", ".cs", ".js", ".ts", ".mjs", ".cjs", ".html", ".xml"
)
$SecretRules = @(
    @{ Name = "sk-key";       Pattern = 'sk-[A-Za-z0-9_-]{16,}' },
    @{ Name = "bearer-token"; Pattern = '(?i)Bearer\s+[A-Za-z0-9._-]{16,}' },
    @{ Name = "api-key-assign"; Pattern = '(?i)API_KEY\s*=\s*["''][^"'']+' }
)
$SelfScriptPath = [System.IO.Path]::GetFullPath($PSCommandPath)
$SecretHits = New-Object System.Collections.Generic.List[string]
$CandidateTextFiles = Get-ChildItem -Path $StageDir -Recurse -File -Force -ErrorAction SilentlyContinue |
    Where-Object {
        $ext = $_.Extension.ToLowerInvariant()
        ($TextExtensions -contains $ext) -and ($_.Length -le 5MB) -and
        ([System.IO.Path]::GetFullPath($_.FullName) -ne $SelfScriptPath) -and
        ($_.Name.ToLowerInvariant() -ne "build_portable.ps1")
    }
foreach ($tf in $CandidateTextFiles) {
    try {
        $lines = [System.IO.File]::ReadAllLines($tf.FullName)
    } catch {
        continue
    }
    for ($li = 0; $li -lt $lines.Length; $li++) {
        $line = $lines[$li]
        foreach ($rule in $SecretRules) {
            if ($line -match $rule.Pattern) {
                $relPath = $tf.FullName.Substring($StageDir.Length).TrimStart('\', '/')
                $SecretHits.Add("$relPath`:$($li + 1) [$($rule.Name)]")
            }
        }
    }
}
if ($SecretHits.Count -gt 0) {
    $hitList = $SecretHits -join "; "
    throw "Refusing to package files containing potential plaintext secrets: $hitList"
}

if ($WithEmbed) {
    $embedDir = Join-Path $StageDir "python-embed"
    New-Item -ItemType Directory -Path $embedDir -Force | Out-Null
    if (-not $EmbedZip) {
        $EmbedZip = Join-Path $env:TEMP "python-3.12.10-embed-amd64.zip"
    }
    if (-not (Test-Path $EmbedZip)) {
        Write-Host "[..] downloading Python embeddable runtime"
        Invoke-WebRequest -UseBasicParsing -Uri "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip" -OutFile $EmbedZip
    }
    Expand-Archive -LiteralPath $EmbedZip -DestinationPath $embedDir -Force

    $pth = Get-ChildItem -Path $embedDir -Filter "python*._pth" | Select-Object -First 1
    if ($pth) {
        $pthLines = @("python312.zip", ".", "Lib", "Lib\site-packages", "import site")
        [System.IO.File]::WriteAllLines($pth.FullName, $pthLines, (New-Object System.Text.UTF8Encoding($false)))
    }

    $sysPython = (Get-Command python).Source
    $sysRoot = (& $sysPython -c "import sys; print(sys.base_prefix)").Trim()
    $siteDst = Join-Path $embedDir "Lib\site-packages"
    New-Item -ItemType Directory -Path $siteDst -Force | Out-Null

    # Copy already-installed Pillow from local Python if available (instant & immune to proxy hash errors)
    $localPilRaw = & $sysPython -c "import PIL, pathlib; print(pathlib.Path(PIL.__file__).resolve().parent)" 2>$null
    $localPil = if ($localPilRaw) { ("$localPilRaw").Trim() } else { "" }
    if ($localPil -and (Test-Path $localPil)) {
        Write-Host "[..] copying local Pillow into python-embed"
        Copy-Item $localPil (Join-Path $siteDst "PIL") -Recurse -Force
        $pilLibs = Join-Path (Split-Path $localPil -Parent) "pillow.libs"
        if (Test-Path $pilLibs) { Copy-Item $pilLibs (Join-Path $siteDst "pillow.libs") -Recurse -Force }
    } else {
        Write-Host "[..] installing Pillow into python-embed"
        & $sysPython -m pip install --quiet --no-cache-dir --disable-pip-version-check --target $siteDst pillow
    }
    if (-not (Test-Path (Join-Path $siteDst "PIL"))) {
        throw "Pillow is missing under $siteDst after -WithEmbed setup. Install manually with: `"$sysPython`" -m pip install --target `"$siteDst`" pillow"
    }

    # Copy already-installed numpy from local Python if available, otherwise install it
    $localNpRaw = & $sysPython -c "import numpy, pathlib; print(pathlib.Path(numpy.__file__).resolve().parent)" 2>$null
    $localNp = if ($localNpRaw) { ("$localNpRaw").Trim() } else { "" }
    if ($localNp -and (Test-Path $localNp)) {
        Write-Host "[..] copying local numpy into python-embed"
        Copy-Item $localNp (Join-Path $siteDst "numpy") -Recurse -Force
        $npParent = Split-Path $localNp -Parent
        $npLibs = Join-Path $npParent "numpy.libs"
        if (Test-Path $npLibs) { Copy-Item $npLibs (Join-Path $siteDst "numpy.libs") -Recurse -Force }
        $npDist = Get-ChildItem -Path $npParent -Directory -Filter "numpy-*.dist-info" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($npDist) { Copy-Item $npDist.FullName (Join-Path $siteDst $npDist.Name) -Recurse -Force }
    } else {
        Write-Host "[..] installing numpy into python-embed"
        & $sysPython -m pip install --quiet --no-cache-dir --disable-pip-version-check --target $siteDst numpy
    }
    if (-not (Test-Path (Join-Path $siteDst "numpy"))) {
        throw "numpy is missing under $siteDst after -WithEmbed setup. Install manually with: `"$sysPython`" -m pip install --target `"$siteDst`" numpy"
    }
    & $sysPython -m pip install --quiet --no-cache-dir --disable-pip-version-check --no-deps --target $siteDst "windows-capture==2.0.1"
    if ($LASTEXITCODE -ne 0) { throw "Failed to install window capture backend" }
    if ($WithOcr) {
        Write-Host "[..] installing rapidocr-onnxruntime into python-embed"
        & $sysPython -m pip install --quiet --no-cache-dir --disable-pip-version-check --target $siteDst rapidocr-onnxruntime
    }

    # tkinter is not part of the embeddable distribution; copy it from local Python base_prefix.
    $tkSrc = Join-Path $sysRoot "Lib\tkinter"
    if (Test-Path $tkSrc) {
        Copy-Item $tkSrc (Join-Path $embedDir "Lib\tkinter") -Recurse -Force
        foreach ($dll in @("_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "zlib1.dll", "libffi-8.dll")) {
            $p = Join-Path $sysRoot "DLLs\$dll"
            if (Test-Path $p) { Copy-Item $p (Join-Path $embedDir $dll) -Force }
        }
        $tclSrc = Join-Path $sysRoot "tcl"
        if (Test-Path $tclSrc) { Copy-Item $tclSrc (Join-Path $embedDir "tcl") -Recurse -Force }
    } else {
        Write-Warning "local tkinter not found under $sysRoot; overlay UI may not start in the portable package"
    }
}

$LaunchBat = @"
@echo off
chcp 65001 >nul
cd /d "%~dp0"
set OPENBLAS_NUM_THREADS=1
set OMP_NUM_THREADS=1
set MKL_NUM_THREADS=1
set PY=python
if exist "python-embed\python.exe" set PY=python-embed\python.exe
if exist "python-embed\tcl\tcl8.6" set TCL_LIBRARY=%~dp0python-embed\tcl\tcl8.6
if exist "python-embed\tcl\tk8.6" set TK_LIBRARY=%~dp0python-embed\tcl\tk8.6
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
echo [Genshin Pojun] Starting two-brain live overlay (1920x1080)...
%PY% scripts\run_overlay_v2.py --mode live
pause
"@
[System.IO.File]::WriteAllText((Join-Path $StageDir "start_overlay.bat"), $LaunchBat, (New-Object System.Text.UTF8Encoding($false)))

# Optional Irminsul bundle (NOT bundled by default; verify upstream license/redistribution notice before enabling -WithIrminsul)
if ($WithIrminsul) {
    $irSrc = Join-Path $RepoRoot "tools\irminsul\irminsul.exe"
    if (Test-Path $irSrc) {
        $irDstDir = Join-Path $StageDir "tools\irminsul"
        New-Item -ItemType Directory -Path $irDstDir -Force | Out-Null
        Copy-Item -Path $irSrc -Destination (Join-Path $irDstDir "irminsul.exe") -Force
        Write-Host "[OK] Bundled tools\irminsul\irminsul.exe (-WithIrminsul)"
    } else {
        Write-Warning "-WithIrminsul requested, but tools\irminsul\irminsul.exe was not found."
    }
}

$UpdateSeasonBat = @"
@echo off
chcp 65001 >nul
cd /d "%~dp0"
set OPENBLAS_NUM_THREADS=1
set OMP_NUM_THREADS=1
set MKL_NUM_THREADS=1
set PY=python
if exist "python-embed\python.exe" set PY=python-embed\python.exe
set PYTHONUTF8=1
%PY% scripts\sync_theater_season.py --sync-snap --list
pause
"@
[System.IO.File]::WriteAllText((Join-Path $StageDir "update_season.bat"), $UpdateSeasonBat, (New-Object System.Text.UTF8Encoding($false)))

# Compile native WinExe launcher (Pojun.exe, ~0.4s, zero console flash)
$cscPath = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$stubCs  = Join-Path $RepoRoot "scripts\launcher_stub.cs"
$exeOut  = Join-Path $StageDir "Pojun.exe"
if ((Test-Path $cscPath) -and (Test-Path $stubCs)) {
    Write-Host "[..] compiling native Pojun.exe launcher"
    $cscArgs = @(
        "/nologo",
        "/target:winexe",
        "/optimize+",
        "/utf8output",
        "/reference:System.Windows.Forms.dll",
        "/reference:System.Drawing.dll",
        "/reference:System.Net.Http.dll"
    )
    $appIcon = Join-Path $RepoRoot "assets\app.ico"
    if (Test-Path $appIcon) {
        $cscArgs += "/win32icon:$appIcon"
    }
    foreach ($wvDll in @("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll")) {
        $wvCandidates = @(
            (Join-Path $RepoRoot "lib\$wvDll"),
            (Join-Path $RepoRoot $wvDll),
            (Join-Path $StageDir $wvDll)
        )
        $foundWv = $wvCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
        if ($foundWv) {
            $cscArgs += "/reference:$foundWv"
        }
    }
    $cscArgs += "/out:$exeOut"
    $cscArgs += $stubCs
    & $cscPath @cscArgs
    if ($LASTEXITCODE -ne 0) {
        throw "csc.exe failed compiling Pojun.exe (exit=$LASTEXITCODE)"
    }
    if ($AlsoCopyToRoot) {
        Copy-Item $exeOut (Join-Path $RepoRoot "Pojun.exe") -Force
        Write-Host "[OK] Copied Pojun.exe to repo root"
    }
} else {
    Write-Warning "csc.exe or launcher_stub.cs not found; skipped Pojun.exe compilation"
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory($StageDir, $ZipPath, [System.IO.Compression.CompressionLevel]::Optimal, $false)
$sizeKB = [math]::Round((Get-Item $ZipPath).Length / 1KB, 1)
Write-Host "[OK] Built portable package: $ZipPath ($sizeKB KB)"
