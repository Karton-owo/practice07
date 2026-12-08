param(
    [string]$OutputPath = (Join-Path $PSScriptRoot 'practice07.ico')
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

$size = 256
$bitmap = New-Object System.Drawing.Bitmap($size, $size)
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
$graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$graphics.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit

$rect = New-Object System.Drawing.Rectangle(0, 0, $size, $size)
$background = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
    $rect,
    [System.Drawing.Color]::FromArgb(31, 78, 121),
    [System.Drawing.Color]::FromArgb(14, 38, 61),
    90
)
$graphics.FillRectangle($background, $rect)

$barBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 193, 7))
$graphics.FillRectangle($barBrush, 48, 168, 28, 48)
$graphics.FillRectangle($barBrush, 90, 144, 28, 72)
$graphics.FillRectangle($barBrush, 132, 120, 28, 96)
$graphics.FillRectangle($barBrush, 174, 96, 28, 120)

$font = New-Object System.Drawing.Font(
    'Segoe UI', 86,
    [System.Drawing.FontStyle]::Bold,
    [System.Drawing.GraphicsUnit]::Pixel
)
$format = New-Object System.Drawing.StringFormat
$format.Alignment = [System.Drawing.StringAlignment]::Center
$format.LineAlignment = [System.Drawing.StringAlignment]::Center
$textRect = New-Object System.Drawing.RectangleF(0, 0, $size, 155)
$graphics.DrawString('P7', $font, [System.Drawing.Brushes]::White, $textRect, $format)

$pngStream = New-Object System.IO.MemoryStream
$bitmap.Save($pngStream, [System.Drawing.Imaging.ImageFormat]::Png)
$png = $pngStream.ToArray()

$graphics.Dispose()
$bitmap.Dispose()
$background.Dispose()
$barBrush.Dispose()
$font.Dispose()
$pngStream.Dispose()

# ICO с одной PNG-картинкой 256x256: формат поддерживается Windows Vista+.
$icoStream = New-Object System.IO.MemoryStream
$writer = New-Object System.IO.BinaryWriter($icoStream)
$writer.Write([UInt16]0)
$writer.Write([UInt16]1)
$writer.Write([UInt16]1)
$writer.Write([Byte]0)
$writer.Write([Byte]0)
$writer.Write([Byte]0)
$writer.Write([Byte]0)
$writer.Write([UInt16]1)
$writer.Write([UInt16]32)
$writer.Write([UInt32]$png.Length)
$writer.Write([UInt32]22)
$writer.Write($png)
$writer.Flush()

[System.IO.File]::WriteAllBytes($OutputPath, $icoStream.ToArray())
$writer.Dispose()
$icoStream.Dispose()

Write-Host "Иконка создана: $OutputPath" -ForegroundColor Green
