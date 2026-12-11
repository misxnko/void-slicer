<#
.SYNOPSIS
    One-command build of Void Slicer: configure, build Release, build the native tests, stage a runnable folder.

.DESCRIPTION
    Reads platecycler\VERSION, then
      1. sets up the toolchain environment (MSVC, CMake, Perl) inside this process only,
      2. builds the dependencies into <Dev>\deps-remaster if they are not there yet,
      3. configures (when needed) and builds Release into <Dev>\build-remaster,
         targets OrcaSlicer_app_gui and slic3rutils_tests,
      4. stages <Dev>\out\Application-<version>\ (cmake --install, VoidSplitter, VoidCare),
         <Dev>\out\symbols\<version>\ (PDBs), <Dev>\out\Data\ (PlateCycler plugin and templates)
         and <Dev>\out\Void Slicer <version>.exe (launcher, run-in-place mode).

    Nothing is written outside <Dev>. It never touches Documents\PlateCycler.

.PARAMETER Clean       Wipe the build folder first (the dependency folder is never wiped by this).
.PARAMETER SkipTests   Do not build slic3rutils_tests.
.PARAMETER Jobs        Parallel compiler processes (default: min(logical CPUs, 16)).
.PARAMETER Force       Replace an existing out\Application-<version> and launcher instead of refusing.
.PARAMETER NoStage     Build only; do not stage.
.PARAMETER BuildDeps   Run the dependency build even if the dependency folder already exists (incremental).
.PARAMETER DepsOnly    Build the dependencies and stop.
.PARAMETER DevRoot     Folder that holds the worktree, build, deps and out folders (default: parent of the repository).
#>
[CmdletBinding()]
param(
    [switch]$Clean,
    [switch]$SkipTests,
    [int]$Jobs = 0,
    [switch]$Force,
    [switch]$NoStage,
    [switch]$BuildDeps,
    [switch]$DepsOnly,
    [string]$DevRoot = ''
)

# --------------------------------------------------------------------------
# Settings. Everything else in this script is derived from these.
# --------------------------------------------------------------------------
$RepoRoot      = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
if (-not $DevRoot) { $DevRoot = Split-Path -Parent $RepoRoot }
$DepsDir       = Join-Path $DevRoot 'deps-remaster'
$BuildDir      = Join-Path $DevRoot 'build-remaster'
$OutDir        = Join-Path $DevRoot 'out'
$BuildTools    = 'C:\BuildTools'                                   # Visual Studio 2022 Build Tools
$CMakeBin      = Join-Path $DevRoot 'tools\python\cmake\data\bin'
$PerlBin       = Join-Path $DevRoot 'tools\strawberry\perl\bin'
$Csc           = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$Generator     = 'Visual Studio 17 2022'
$Config        = 'Release'
$Documents     = [Environment]::GetFolderPath('MyDocuments')
# Read only: VoidSplitter\ and VoidCare\ come from the newest installed version that has both.
$BinaryInputs  = Get-ChildItem -LiteralPath (Join-Path $Documents 'PlateCycler') -Directory -Filter 'Application-*' -ErrorAction SilentlyContinue |
    Where-Object { (Test-Path -LiteralPath (Join-Path $_.FullName 'VoidSplitter')) -and (Test-Path -LiteralPath (Join-Path $_.FullName 'VoidCare')) } |
    Sort-Object { try { [version]($_.Name -replace '^Application-', '') } catch { [version]'0.0' } } -Descending |
    Select-Object -First 1 -ExpandProperty FullName
if (-not $BinaryInputs) { throw 'No installed Application-* folder with VoidSplitter and VoidCare was found in Documents\PlateCycler.' }
$BinaryFolders = @('VoidSplitter', 'VoidCare')
$BuildTargets  = @('OrcaSlicer_app_gui', 'slic3rutils_tests')

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$sw = [Diagnostics.Stopwatch]::StartNew()

function Step([string]$text) { Write-Host ("[{0:mm\:ss}] {1}" -f $sw.Elapsed, $text) -ForegroundColor Cyan }

function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments)
    Write-Host ("> {0} {1}" -f $Exe, ($Arguments -join ' '))
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw ("{0} failed with exit code {1}" -f (Split-Path -Leaf $Exe), $LASTEXITCODE) }
}

# --------------------------------------------------------------------------
# Version
# --------------------------------------------------------------------------
$versionFile = Join-Path $RepoRoot 'platecycler\VERSION'
$Version = (Get-Content -LiteralPath $versionFile -TotalCount 1).Trim()
if ($Version -notmatch '^(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.]+)?$') { throw "platecycler\VERSION must look like 0.18.0-dev.1, got '$Version'" }
$AssemblyVersion = '{0}.{1}.{2}.0' -f $Matches[1], $Matches[2], $Matches[3]

$AppName    = 'Application-' + $Version
$AppDir     = Join-Path $OutDir $AppName
$AppPartial = $AppDir + '.partial'
$SymbolsDir = Join-Path $OutDir ('symbols\' + $Version)
$DataDir    = Join-Path $OutDir 'Data'
$Launcher   = Join-Path $OutDir ('Void Slicer ' + $Version + '.exe')

if ($Jobs -le 0) { $Jobs = [Math]::Min([Environment]::ProcessorCount, 16) }

Step "Void Slicer $Version  repo=$RepoRoot  jobs=$Jobs"

# Refuse before spending an hour compiling.
if (-not $NoStage -and -not $DepsOnly -and -not $Force) {
    foreach ($p in @($AppDir, $Launcher)) {
        if (Test-Path -LiteralPath $p) { throw "$p already exists. Use -Force to replace it, or -NoStage to build only." }
    }
}

# --------------------------------------------------------------------------
# Toolchain environment (this process only)
# --------------------------------------------------------------------------
Step 'Setting up the toolchain environment'
foreach ($tool in @($CMakeBin, $PerlBin, $Csc, (Join-Path $BuildTools 'VC\Auxiliary\Build\vcvars64.bat'))) {
    if (-not (Test-Path -LiteralPath $tool)) { throw "Missing toolchain piece: $tool" }
}
# A previous attempt died in git_commit_hash_header with "missing config value GIT_CONFIG_VALUE_0".
Get-ChildItem Env: | Where-Object { $_.Name -like 'GIT_CONFIG*' } | ForEach-Object { Remove-Item -LiteralPath ("Env:" + $_.Name) }

$vcvars = Join-Path $BuildTools 'VC\Auxiliary\Build\vcvars64.bat'
$envDump = & cmd.exe /d /c ('"{0}" >nul && set' -f $vcvars)
if ($LASTEXITCODE -ne 0) { throw 'vcvars64.bat failed' }
foreach ($line in $envDump) {
    $i = $line.IndexOf('=')
    if ($i -gt 0) { Set-Item -LiteralPath ('Env:' + $line.Substring(0, $i)) -Value $line.Substring($i + 1) }
}
# CMake first, then Perl; Strawberry's own c\bin is deliberately not added (the top-level CMakeLists refuses it ahead of CMake).
$env:PATH = "$CMakeBin;$PerlBin;$env:PATH"
$env:CMAKE_GENERATOR_INSTANCE = $BuildTools
$env:CMAKE_POLICY_VERSION_MINIMUM = '3.5'
$env:CL_MPCount = [string]$Jobs
$cmake = Join-Path $CMakeBin 'cmake.exe'
Invoke-Native $cmake @('--version')

# --------------------------------------------------------------------------
# Dependencies
# --------------------------------------------------------------------------
$depsReady = Join-Path $DepsDir 'OrcaSlicer_dep\usr\local\lib'
if ($BuildDeps -or $DepsOnly -or -not (Test-Path -LiteralPath $depsReady)) {
    Step "Building dependencies into $DepsDir (about an hour from scratch)"
    $dlCache = Join-Path $RepoRoot 'deps\DL_CACHE'
    if (-not (Test-Path -LiteralPath $dlCache)) { throw "deps\DL_CACHE is missing ($dlCache). It is git-ignored; copy it from the original checkout (source\deps\DL_CACHE)." }
    if (-not (Test-Path -LiteralPath (Join-Path $DepsDir 'CMakeCache.txt'))) {
        Invoke-Native $cmake @('-S', (Join-Path $RepoRoot 'deps'), '-B', $DepsDir, '-G', $Generator, '-A', 'x64', "-DCMAKE_BUILD_TYPE=$Config")
    }
    Invoke-Native $cmake @('--build', $DepsDir, '--config', $Config, '--target', 'deps')
    if (-not (Test-Path -LiteralPath $depsReady)) { throw "Dependency build finished but $depsReady is missing" }
}
if ($DepsOnly) { Step 'Dependencies done (-DepsOnly)'; return }

# --------------------------------------------------------------------------
# Configure and build
# --------------------------------------------------------------------------
if ($Clean -and (Test-Path -LiteralPath $BuildDir)) {
    Step "Wiping $BuildDir"
    Remove-Item -LiteralPath $BuildDir -Recurse -Force
}
$cache = Join-Path $BuildDir 'CMakeCache.txt'
if (-not (Test-Path -LiteralPath $cache)) {
    Step 'Configuring'
    Invoke-Native $cmake @('-S', $RepoRoot, '-B', $BuildDir, '-G', $Generator, '-A', 'x64',
        '-DORCA_TOOLS=ON', '-DBUILD_TESTS=ON', '-DSLIC3R_CAD=ON',
        "-DDEP_BUILD_DIR=$DepsDir", "-DCMAKE_BUILD_TYPE=$Config")
} else {
    Step 'Build folder already configured; not reconfiguring (CMake re-runs itself when CMakeLists change)'
}

$targets = @($BuildTargets[0])
if (-not $SkipTests) { $targets = $BuildTargets }
Step ('Building: ' + ($targets -join ', '))
Invoke-Native $cmake (@('--build', $BuildDir, '--config', $Config, '--target') + $targets)

$compiled = Join-Path $BuildDir 'src\Release'
foreach ($f in @('orca-slicer.exe', 'OrcaSlicer.dll', 'OrcaSlicer.pdb')) {
    if (-not (Test-Path -LiteralPath (Join-Path $compiled $f))) { throw "Build finished but $f is missing from $compiled" }
}
$testExe = Join-Path $BuildDir 'tests\slic3rutils\Release\slic3rutils_tests.exe'
if (-not $SkipTests -and -not (Test-Path -LiteralPath $testExe)) { throw "Build finished but $testExe is missing" }

if ($NoStage) { Step 'Build done (-NoStage)'; return }

# --------------------------------------------------------------------------
# Stage
# --------------------------------------------------------------------------
Step "Staging $AppName"
foreach ($f in $BinaryFolders) {
    if (-not (Test-Path -LiteralPath (Join-Path $BinaryInputs $f))) { throw "Binary input $f not found under $BinaryInputs" }
}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
foreach ($p in @($AppPartial)) { if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force } }
Invoke-Native $cmake @('--install', $BuildDir, '--config', $Config, '--prefix', $AppPartial)
foreach ($f in $BinaryFolders) {
    # robocopy exit codes 0-7 are success
    & robocopy.exe (Join-Path $BinaryInputs $f) (Join-Path $AppPartial $f) /E /XJ /R:1 /W:1 /MT:16 /NFL /NDL /NP /NJH /NJS | Out-Null
    if ($LASTEXITCODE -gt 7) { throw "robocopy of $f failed with $LASTEXITCODE" }
}
$global:LASTEXITCODE = 0

# Symbols stay outside the application folder.
if (Test-Path -LiteralPath $SymbolsDir) { Remove-Item -LiteralPath $SymbolsDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $SymbolsDir | Out-Null
foreach ($f in @('OrcaSlicer.pdb', 'orca-slicer.pdb')) {
    $src = Join-Path $compiled $f
    if (Test-Path -LiteralPath $src) { Copy-Item -LiteralPath $src -Destination $SymbolsDir }
}

# Replace the old output only now that the new one is complete.
if (Test-Path -LiteralPath $AppDir) { Remove-Item -LiteralPath $AppDir -Recurse -Force }
Move-Item -LiteralPath $AppPartial -Destination $AppDir

# Profile seed for the run-in-place launcher: the plugin and its templates sit in the profile, not in the application folder.
$pluginDest = Join-Path $DataDir 'orca_plugins\PlateCycler_Orca'
$dataDest   = Join-Path $DataDir 'orca_plugins\plugin_data\PlateCycler_Orca'
New-Item -ItemType Directory -Force -Path $pluginDest, $dataDest | Out-Null
Copy-Item -LiteralPath (Join-Path $RepoRoot 'platecycler\plugin\PlateCycler_Orca.py') -Destination $pluginDest -Force
Copy-Item -LiteralPath (Join-Path $RepoRoot 'platecycler\templates\swap-templates.json') -Destination $dataDest -Force

# A plugin package without .install_state.json is discovered but never loaded, so a fresh profile would
# have no "Slice for PlateCycler". Seed the sidecar switched on, with the two grants the plugin needs
# (its worker thread and opening its own files), so the first start neither hides the feature nor asks.
$pluginSource  = Get-Content -LiteralPath (Join-Path $pluginDest 'PlateCycler_Orca.py') -TotalCount 30
$pluginVersion = ($pluginSource | Select-String -Pattern '^#\s*version\s*=\s*"([^"]+)"' | Select-Object -First 1).Matches.Groups[1].Value
$pluginName    = ($pluginSource | Select-String -Pattern '^#\s*name\s*=\s*"([^"]+)"' | Select-Object -First 1).Matches.Groups[1].Value
if (-not $pluginVersion -or -not $pluginName) { throw 'Could not read the PlateCycler plugin name and version from its header.' }
$sidecar = [ordered]@{
    installed_from    = 'local'
    installed_version = $pluginVersion
    plugin_name       = $pluginName
    enabled           = $true
    permissions       = [ordered]@{ fs_read = @(); fs_readwrite = @(); network_http = @(); network_socket = @(); process = @(); threading = @('thread'); events = @('FsReadWrite:open') }
    capabilities      = @()
}
[IO.File]::WriteAllText((Join-Path $pluginDest '.install_state.json'), ($sidecar | ConvertTo-Json -Depth 4), (New-Object Text.UTF8Encoding($false)))

# Optional: Bambu Lab's network plugin, so a Bambu printer works on a fresh profile without the in-app download.
# The DLLs are Bambu Lab's own binaries and are not kept in this repository; when <Dev>\vendor\bambu-network-plugin
# holds them they are copied into the profile seed, with the two settings that tell the slicer which one to load.
$bambuVendor = Join-Path $DevRoot 'vendor\bambu-network-plugin'
$bambuDll    = Get-ChildItem -LiteralPath $bambuVendor -Filter 'bambu_networking_*.dll' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($bambuDll) {
    $bambuDest = Join-Path $DataDir 'plugins'
    New-Item -ItemType Directory -Force -Path $bambuDest | Out-Null
    Copy-Item -Path (Join-Path $bambuVendor '*.dll') -Destination $bambuDest -Force
    $bambuVersion = $bambuDll.BaseName -replace '^bambu_networking_', ''
    $seedConf = Join-Path $DataDir 'OrcaSlicer.conf'
    if (-not (Test-Path -LiteralPath $seedConf)) {
        $conf = "{`n`t`"app`": {`n`t`t`"installed_networking`": true,`n`t`t`"network_plugin_version`": `"$bambuVersion`"`n`t}`n}`n"
        [IO.File]::WriteAllText($seedConf, $conf, (New-Object Text.UTF8Encoding($false)))
    }
}

# --------------------------------------------------------------------------
# Launcher (run-in-place mode: no DESKTOP_INSTALL)
# --------------------------------------------------------------------------
Step 'Compiling the launcher'
$genDir = Join-Path $BuildDir 'void-build'
New-Item -ItemType Directory -Force -Path $genDir | Out-Null
$genFile = Join-Path $genDir 'BuildInfo.g.cs'
$gen = @(
    '// Generated by tools\void-build\build.ps1 from platecycler\VERSION. Do not edit.',
    'using System.Reflection;',
    ('[assembly: AssemblyVersion("{0}")]' -f $AssemblyVersion),
    ('[assembly: AssemblyInformationalVersion("{0}")]' -f $Version),
    ('internal static class BuildInfo {{ internal const string Version = "{0}"; }}' -f $Version)
)
[IO.File]::WriteAllLines($genFile, $gen, (New-Object Text.UTF8Encoding($true)))
if (Test-Path -LiteralPath $Launcher) { Remove-Item -LiteralPath $Launcher -Force }
Invoke-Native $Csc @('/nologo', '/target:winexe', '/r:System.Windows.Forms.dll',
    ('/win32icon:' + (Join-Path $RepoRoot 'resources\images\VoidSlicer.ico')),
    ('/out:' + $Launcher),
    (Join-Path $RepoRoot 'platecycler\launcher\Program.cs'), $genFile)

# --------------------------------------------------------------------------
# Receipt
# --------------------------------------------------------------------------
$git = (Get-Command git.exe -ErrorAction SilentlyContinue)
$commit = ''
if ($git) { $commit = (& git.exe -C $RepoRoot rev-parse HEAD 2>$null) }
$hashes = [ordered]@{}
foreach ($p in @((Join-Path $AppDir 'OrcaSlicer.dll'), (Join-Path $AppDir 'orca-slicer.exe'), $Launcher)) {
    $hashes[(Split-Path -Leaf $p)] = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash
}
$receipt = [ordered]@{ version = $Version; commit = $commit; built = (Get-Date).ToString('s'); sha256 = $hashes }
$receipt | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $OutDir ("build-" + $Version + ".json")) -Encoding UTF8

Step "Done: $AppDir"
Write-Host "      launcher: $Launcher"
Write-Host "      symbols:  $SymbolsDir"
Write-Host "      tests:    $testExe"
Write-Host ("Total wall time: {0:hh\:mm\:ss}" -f $sw.Elapsed)
