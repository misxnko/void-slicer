<#
.SYNOPSIS
    Makes 3MF and STL files open in Void Slicer when double-clicked and gives them Void Slicer file icons
    (current user only).

.DESCRIPTION
    Registers one file type per extension ("VoidSlicer.3MF.1", "VoidSlicer.STL.1") that starts the given
    launcher with the file and shows the matching document icon, makes it the type for that extension under
    HKCU\Software\Classes, and removes an earlier per-user "always open with" choice so Windows uses the new
    type. The icons are copied from resources\images into a "FileIcons" folder beside the launcher.
    Nothing machine-wide is changed. Run with -Undo to remove what this script added (an earlier
    "always open with" choice is not restored).
#>
param(
    [string]   $Launcher   = (Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'PlateCycler\Void Slicer.exe'),
    [string[]] $Extensions = @('.3mf', '.stl'),
    [switch]   $Undo
)
$ErrorActionPreference = 'Stop'
$classes = 'HKCU:\Software\Classes'
$fileExt = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts'
$images  = Join-Path (Split-Path (Split-Path $PSScriptRoot)) 'resources\images'
$iconDir = Join-Path (Split-Path $Launcher) 'FileIcons'
$legacy  = 'VoidSlicer.Model.1'   # the single type an earlier version of this script registered

function Get-ProgId([string] $ext) { 'VoidSlicer.' + $ext.TrimStart('.').ToUpperInvariant() + '.1' }

if (-not $Undo -and -not (Test-Path -LiteralPath $Launcher)) { throw "Launcher not found: $Launcher" }
if (Test-Path (Join-Path $classes $legacy)) { Remove-Item -Path (Join-Path $classes $legacy) -Recurse -Force }

foreach ($ext in $Extensions) {
    $progId = Get-ProgId $ext
    $key    = Join-Path $classes $ext
    $open   = Join-Path $key 'OpenWithProgids'
    if (Test-Path $open) { Remove-ItemProperty -Path $open -Name $legacy -ErrorAction SilentlyContinue }

    if ($Undo) {
        if ((Test-Path $key) -and ((Get-Item $key).GetValue('') -in $progId, $legacy)) { Set-ItemProperty -Path $key -Name '(default)' -Value '' }
        if (Test-Path $open) { Remove-ItemProperty -Path $open -Name $progId -ErrorAction SilentlyContinue }
        if (Test-Path (Join-Path $classes $progId)) { Remove-Item -Path (Join-Path $classes $progId) -Recurse -Force }
        continue
    }

    $name = $ext.TrimStart('.').ToLowerInvariant()
    $icon = '"' + $Launcher + '",0'
    $source = Join-Path $images "VoidSlicer_file_$name.ico"
    if (Test-Path -LiteralPath $source) {
        New-Item -ItemType Directory -Force -Path $iconDir | Out-Null
        Copy-Item -LiteralPath $source -Destination $iconDir -Force
        $icon = (Join-Path $iconDir "VoidSlicer_file_$name.ico") + ',0'
    }

    New-Item -Path (Join-Path $classes "$progId\shell\open\command") -Force | Out-Null
    New-Item -Path (Join-Path $classes "$progId\DefaultIcon") -Force | Out-Null
    Set-ItemProperty -Path (Join-Path $classes $progId) -Name '(default)' -Value ($name.ToUpperInvariant() + ' model (Void Slicer)')
    Set-ItemProperty -Path (Join-Path $classes "$progId\DefaultIcon") -Name '(default)' -Value $icon
    Set-ItemProperty -Path (Join-Path $classes "$progId\shell\open") -Name 'FriendlyAppName' -Value 'Void Slicer'
    Set-ItemProperty -Path (Join-Path $classes "$progId\shell\open\command") -Name '(default)' -Value ('"' + $Launcher + '" "%1"')

    New-Item -Path $open -Force | Out-Null
    Set-ItemProperty -Path $key -Name '(default)' -Value $progId
    New-ItemProperty -Path $open -Name $progId -PropertyType String -Value '' -Force | Out-Null

    # An earlier "always open with" pick wins over the file type, so it has to go.
    $choice = Join-Path (Join-Path $fileExt $ext) 'UserChoice'
    if (Test-Path $choice) {
        $was = (Get-Item $choice).GetValue('ProgId')
        try {
            $parent = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey(("Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\$ext"), $true)
            $parent.DeleteSubKey('UserChoice', $true); $parent.Close()
            "$ext : removed the earlier choice ($was)"
        } catch { "$ext : could not remove the earlier choice ($was): $($_.Exception.Message)" }
    }
}
if ($Undo -and (Test-Path -LiteralPath $iconDir)) { Remove-Item -LiteralPath $iconDir -Recurse -Force }

# Tell Explorer the file types and icons changed.
Add-Type -Namespace VoidSlicer -Name Shell -MemberDefinition '[DllImport("shell32.dll")] public static extern void SHChangeNotify(int eventId, uint flags, IntPtr item1, IntPtr item2);'
[VoidSlicer.Shell]::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero)
# Explorer keeps drawn icons in a cache; ask it to rebuild so files stop showing the previous icon.
$refresh = Join-Path $env:WINDIR 'System32\ie4uinit.exe'
if (Test-Path -LiteralPath $refresh) { Start-Process -FilePath $refresh -ArgumentList '-show' -Wait -WindowStyle Hidden }

foreach ($ext in $Extensions) {
    $key    = Join-Path $classes $ext
    $type   = if (Test-Path $key) { (Get-Item $key).GetValue('') } else { '' }
    $choice = Join-Path (Join-Path $fileExt $ext) 'UserChoice'
    $pick   = if (Test-Path $choice) { (Get-Item $choice).GetValue('ProgId') } else { '(none)' }
    $iconKey = Join-Path $classes "$type\DefaultIcon"
    $shown  = if ($type -and (Test-Path $iconKey)) { (Get-Item $iconKey).GetValue('') } else { '' }
    "$ext : type = '$type', always-open-with choice = $pick, icon = $shown"
}
