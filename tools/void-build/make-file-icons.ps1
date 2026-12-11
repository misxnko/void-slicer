<#
.SYNOPSIS
    Draws the Void Slicer document icons (one per file type) from the mascot head and writes multi-size .ico files.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File make-file-icons.ps1            # writes resources\images\VoidSlicer_file_<ext>.ico
    powershell -ExecutionPolicy Bypass -File make-file-icons.ps1 -PreviewDir C:\tmp   # also writes PNG previews
#>
param(
    [string[]] $Labels = @('3MF', 'STL'),
    [string]   $PreviewDir = ''
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$images = Join-Path (Split-Path (Split-Path $PSScriptRoot)) 'resources\images'
$head   = [Drawing.Image]::FromFile((Join-Path $images 'VoidSlicer_head.png'))

$fontFile = Join-Path (Split-Path (Split-Path $PSScriptRoot)) 'resources\fonts\BarlowSemiCondensed-SemiBold.ttf'
$fonts = New-Object Drawing.Text.PrivateFontCollection
if (Test-Path -LiteralPath $fontFile) { $fonts.AddFontFile($fontFile) }
$family = if ($fonts.Families.Count) { $fonts.Families[0] } else { New-Object Drawing.FontFamily 'Arial Narrow' }

function New-Color([string] $hex, [int] $alpha = 255) {
    [Drawing.Color]::FromArgb($alpha, [Convert]::ToInt32($hex.Substring(0,2),16), [Convert]::ToInt32($hex.Substring(2,2),16), [Convert]::ToInt32($hex.Substring(4,2),16))
}

function New-IconBitmap([int] $size, [string] $label) {
    $bmp = New-Object Drawing.Bitmap $size, $size, ([Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $g = [Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = 'AntiAlias'; $g.InterpolationMode = 'HighQualityBicubic'; $g.PixelOffsetMode = 'HighQuality'
    $g.TextRenderingHint = 'AntiAliasGridFit'
    $g.Clear([Drawing.Color]::Transparent)

    # Page: portrait sheet with a folded top-right corner.
    $w = [float]($size * 0.76); $h = [float]($size * 0.96)
    $x = [float](($size - $w) / 2); $y = [float](($size - $h) / 2)
    $fold = [float]($size * 0.24); $r = [float]([Math]::Max(1, $size * 0.06))
    $page = New-Object Drawing.Drawing2D.GraphicsPath
    $page.AddArc($x, $y, 2*$r, 2*$r, 180, 90)
    $page.AddLine($x + $r, $y, $x + $w - $fold, $y)
    $page.AddLine($x + $w - $fold, $y, $x + $w, $y + $fold)
    $page.AddArc($x + $w - 2*$r, $y + $h - 2*$r, 2*$r, 2*$r, 0, 90)
    $page.AddArc($x, $y + $h - 2*$r, 2*$r, 2*$r, 90, 90)
    $page.CloseFigure()
    $top = New-Object Drawing.PointF $x, $y; $bottom = New-Object Drawing.PointF $x, ($y + $h)
    $fill = New-Object Drawing.Drawing2D.LinearGradientBrush $top, $bottom, (New-Color '2d2143'), (New-Color '17121f')
    $g.FillPath($fill, $page)

    $showLabel = $size -ge 40
    $bandH = if ($showLabel) { [float]($size * 0.27) } else { 0 }

    # Mascot head, centred in the space above the label band.
    $areaH = $h - $bandH
    $headSize = [float]([Math]::Min($w * 0.86, $areaH * 0.80))
    $hx = $x + ($w - $headSize) / 2; $hy = $y + ($areaH - $headSize) / 2 + $size * 0.04
    $g.DrawImage($head, $hx, $hy, $headSize, $headSize)

    if ($showLabel) {
        # Mint band with the file type, clipped to the page so the bottom corners stay rounded.
        $g.SetClip($page)
        $mint = New-Object Drawing.SolidBrush (New-Color '80e7bb')
        $g.FillRectangle($mint, $x, $y + $h - $bandH, $w, $bandH)
        $g.ResetClip()
        $font = New-Object Drawing.Font $family, ([float]($bandH * 0.74)), ([Drawing.FontStyle]::Bold), ([Drawing.GraphicsUnit]::Pixel)
        $fmt = New-Object Drawing.StringFormat; $fmt.Alignment = 'Center'; $fmt.LineAlignment = 'Center'
        $ink = New-Object Drawing.SolidBrush (New-Color '15111d')
        $rect = New-Object Drawing.RectangleF $x, ($y + $h - $bandH + $size * 0.008), $w, $bandH
        $g.DrawString($label, $font, $ink, $rect, $fmt)
    } elseif ($size -ge 20) {
        # Small sizes: a thin mint foot instead of text.
        $g.SetClip($page)
        $mint = New-Object Drawing.SolidBrush (New-Color '80e7bb')
        $foot = [float]([Math]::Max(2, [Math]::Round($size * 0.09)))
        $g.FillRectangle($mint, $x, $y + $h - $foot, $w, $foot)
        $g.ResetClip()
    }

    # Folded corner and outline.
    $corner = New-Object Drawing.Drawing2D.GraphicsPath
    $corner.AddPolygon([Drawing.PointF[]]@(
        (New-Object Drawing.PointF ($x + $w - $fold), $y),
        (New-Object Drawing.PointF ($x + $w), ($y + $fold)),
        (New-Object Drawing.PointF ($x + $w - $fold), ($y + $fold))))
    $g.FillPath((New-Object Drawing.SolidBrush (New-Color '8a55c8')), $corner)
    $pen = New-Object Drawing.Pen (New-Color '8a55c8'), ([float]([Math]::Max(1, $size / 48)))
    $pen.LineJoin = 'Round'
    $g.DrawPath($pen, $page)
    $g.Dispose()
    $bmp
}

function Write-Ico([string] $path, [Drawing.Bitmap[]] $bitmaps) {
    # 256 px is stored as PNG; smaller sizes as classic 32-bit bitmaps, which every part of Windows reads.
    $pngs = foreach ($b in $bitmaps) {
        $ms = New-Object IO.MemoryStream
        if ($b.Width -ge 256) { $b.Save($ms, [Drawing.Imaging.ImageFormat]::Png) }
        else {
            $s = $b.Width
            $rect = New-Object Drawing.Rectangle 0, 0, $s, $s
            $data = $b.LockBits($rect, [Drawing.Imaging.ImageLockMode]::ReadOnly, [Drawing.Imaging.PixelFormat]::Format32bppArgb)
            $pixels = New-Object byte[] ($s * $s * 4)
            for ($row = 0; $row -lt $s; $row++) {   # icon bitmaps are stored bottom row first
                [Runtime.InteropServices.Marshal]::Copy([IntPtr]($data.Scan0.ToInt64() + ($s - 1 - $row) * $data.Stride), $pixels, $row * $s * 4, $s * 4)
            }
            $b.UnlockBits($data)
            $maskRow = [int]([Math]::Ceiling($s / 32.0) * 4)
            $w2 = New-Object IO.BinaryWriter $ms
            $w2.Write([uint32]40); $w2.Write([int32]$s); $w2.Write([int32]($s * 2)); $w2.Write([uint16]1); $w2.Write([uint16]32)
            $w2.Write([uint32]0); $w2.Write([uint32]($pixels.Length + $maskRow * $s)); $w2.Write([int32]0); $w2.Write([int32]0); $w2.Write([uint32]0); $w2.Write([uint32]0)
            $w2.Write($pixels); $w2.Write((New-Object byte[] ($maskRow * $s)))
            $w2.Flush()
        }
        ,$ms.ToArray()
    }
    $out = New-Object IO.MemoryStream; $bw = New-Object IO.BinaryWriter $out
    $bw.Write([uint16]0); $bw.Write([uint16]1); $bw.Write([uint16]$bitmaps.Count)
    $offset = 6 + 16 * $bitmaps.Count
    for ($i = 0; $i -lt $bitmaps.Count; $i++) {
        $s = $bitmaps[$i].Width
        $bw.Write([byte]($s % 256)); $bw.Write([byte]($s % 256)); $bw.Write([byte]0); $bw.Write([byte]0)
        $bw.Write([uint16]1); $bw.Write([uint16]32); $bw.Write([uint32]$pngs[$i].Length); $bw.Write([uint32]$offset)
        $offset += $pngs[$i].Length
    }
    foreach ($p in $pngs) { $bw.Write($p) }
    [IO.File]::WriteAllBytes($path, $out.ToArray())
}

foreach ($label in $Labels) {
    $bitmaps = foreach ($s in 16, 20, 24, 32, 40, 48, 64, 96, 128, 256) { New-IconBitmap $s $label }
    $ico = Join-Path $images ("VoidSlicer_file_" + $label.ToLowerInvariant() + ".ico")
    Write-Ico $ico $bitmaps
    "wrote $ico"
    if ($PreviewDir) {
        foreach ($b in $bitmaps) { if ($b.Width -in 16, 32, 48, 256) { $b.Save((Join-Path $PreviewDir ("$label-" + $b.Width + ".png")), [Drawing.Imaging.ImageFormat]::Png) } }
    }
}
