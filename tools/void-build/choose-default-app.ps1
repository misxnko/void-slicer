<#
.SYNOPSIS
    Opens the Windows "Open with" picker for 3MF and STL files, one after the other, so the user can choose
    Void Slicer and "Always". Windows only accepts the default app for a file type from this picker (or from
    Settings > Default apps); a program cannot set it by itself. Prints what Windows uses afterwards.
#>
param([string[]] $Extensions = @('.3mf', '.stl'))
Add-Type @"
using System; using System.Text; using System.Runtime.InteropServices;
public static class VoidOpenWith {
  [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)] public struct OPENASINFO { public string pcszFile; public string pcszClass; public int oaifInFlags; }
  [DllImport("shell32.dll", CharSet=CharSet.Unicode)] public static extern int SHOpenWithDialog(IntPtr parent, ref OPENASINFO info);
  [DllImport("shlwapi.dll", CharSet=CharSet.Unicode)] public static extern int AssocQueryString(int flags, int str, string assoc, string extra, StringBuilder buf, ref uint len);
  public static string App(string ext) { var sb = new StringBuilder(1024); uint n = 1024; return AssocQueryString(0, 1, ext, null, sb, ref n) == 0 ? sb.ToString() : "(nothing)"; }
}
"@
foreach ($ext in $Extensions) {
    $info = New-Object VoidOpenWith+OPENASINFO
    $info.pcszFile = $ext
    $info.oaifInFlags = 0x1 -bor 0x2 -bor 0x8   # allow registration, register the extension, force "always"
    [void][VoidOpenWith]::SHOpenWithDialog([IntPtr]::Zero, [ref]$info)
}
foreach ($ext in $Extensions) { "$ext now opens with: " + [VoidOpenWith]::App($ext) }
