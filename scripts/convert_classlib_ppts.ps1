# Convert every ClassLib .ppt/.pptx into a plain-text .slides.txt companion
# file that the platform's material grounding chain (apps.core.notebook_parser
# parse_slides_txt) can read. One-time, Windows-only (PowerPoint COM), and
# idempotent: a .slides.txt newer than its source is left untouched.
#
# Usage:  powershell -ExecutionPolicy Bypass -File scripts/convert_classlib_ppts.ps1
#         powershell -ExecutionPolicy Bypass -File scripts/convert_classlib_ppts.ps1 -InputFile <path/to/single.ppt>
#
# Output format (UTF-8, no BOM):
#   幻灯片 1
#   <slide text lines>
#   [备注]
#   <speaker notes, when present>
#
#   幻灯片 2
#   ...

param(
    # Single-file mode (used by the course-create upload flow): convert just
    # this .ppt/.pptx (companion written next to it) instead of scanning
    # the whole ClassLib directory.
    [string]$InputFile = ''
)

function Get-ShapeText($shape, $depth = 0) {
    if ($depth -gt 2) { return '' }
    try {
        # Grouped shapes: recurse one level (common in engineering decks).
        # msoGroup == 6 (compare as int — avoids loading Office interop enums)
        if ($shape.Type -eq 6) {
            $parts = @()
            foreach ($item in $shape.GroupItems) {
                $t = Get-ShapeText $item ($depth + 1)
                if ($t) { $parts += $t }
            }
            return ($parts -join "`n")
        }
        if ($shape.HasTextFrame -and $shape.TextFrame.HasText) {
            return $shape.TextFrame.TextRange.Text
        }
        if ($shape.HasTable) {
            $rows = @()
            $table = $shape.Table
            for ($r = 1; $r -le $table.Rows.Count; $r++) {
                $cells = @()
                for ($c = 1; $c -le $table.Columns.Count; $c++) {
                    $t = $table.Cell($r, $c).Shape.TextFrame.TextRange.Text
                    $cells += ($t -replace "`r`n", ' ' -replace "`n", ' ')
                }
                $rows += ($cells -join ' | ')
            }
            return ($rows -join "`n")
        }
    } catch {
        return ''
    }
    return ''
}

$ErrorActionPreference = 'Stop'

$root = Join-Path $PSScriptRoot '..' | Resolve-Path
$classlib = Join-Path $root 'ClassLib'
if (-not $InputFile -and -not (Test-Path $classlib)) {
    Write-Error "ClassLib not found: $classlib"
    exit 1
}

if ($InputFile) {
    $resolved = Resolve-Path $InputFile -ErrorAction SilentlyContinue
    if (-not $resolved) {
        Write-Error "Input file not found: $InputFile"
        exit 1
    }
    $files = @(Get-Item $resolved | Where-Object { $_.Extension -match '^\.pptx?$' })
    if ($files.Count -eq 0) {
        Write-Error "Not a .ppt/.pptx file: $InputFile"
        exit 1
    }
} else {
    $files = Get-ChildItem -Path $classlib -Recurse -Include *.ppt, *.pptx |
        Where-Object { -not $_.Name.StartsWith('~$') } |   # skip PowerPoint lock files
        Sort-Object FullName
}

if ($files.Count -eq 0) {
    Write-Host "No .ppt/.pptx files under ClassLib — nothing to do."
    exit 0
}

$app = New-Object -ComObject PowerPoint.Application
$converted = 0
$skipped = 0
$failed = @()

try {
    foreach ($src in $files) {
        # Append (not replace) — '01.ppt' -> '01.ppt.slides.txt' keeps the
        # material identity in the filename for the parser/grounding chain.
        $out = $src.FullName + '.slides.txt'
        if ((Test-Path $out) -and (Get-Item $out).LastWriteTime -gt $src.LastWriteTime) {
            Write-Host "skip (up to date): $($src.Name)"
            $skipped++
            continue
        }

        $pres = $null
        try {
            # ReadOnly, Untitled, WithWindow=false — headless-ish open
            $pres = $app.Presentations.Open($src.FullName, $true, $false, $false)
            $sb = New-Object System.Text.StringBuilder

            for ($i = 1; $i -le $pres.Slides.Count; $i++) {
                $slide = $pres.Slides.Item($i)
                [void]$sb.AppendLine("幻灯片 $i")

                foreach ($shape in $slide.Shapes) {
                    $text = Get-ShapeText $shape
                    if ($text) { [void]$sb.AppendLine($text) }
                }

                # Speaker notes (standard notes placeholder is shape 2)
                if ($slide.HasNotesPage) {
                    try {
                        $notes = $slide.NotesPage.Shapes.Item(2).TextFrame.TextRange.Text
                        if ($notes -and $notes.Trim()) {
                            [void]$sb.AppendLine('[备注]')
                            [void]$sb.AppendLine($notes.Trim())
                        }
                    } catch {
                        # notes page shape missing — not an error
                    }
                }
                [void]$sb.AppendLine('')
            }

            $content = $sb.ToString()
            # Vertical tabs (line breaks inside PowerPoint text runs) would
            # render as control chars in markdown — drop them.
            $content = $content -replace "\v", ""
            # UTF-8 without BOM (Django/parser read it as utf-8)
            [System.IO.File]::WriteAllText($out, $content,
                (New-Object System.Text.UTF8Encoding($false)))
            Write-Host "converted: $($src.Name) -> $([System.IO.Path]::GetFileName($out))"
            $converted++
        } catch {
            Write-Warning "failed: $($src.FullName): $($_.Exception.Message)"
            $failed += $src.FullName
        } finally {
            if ($pres) { $pres.Close() | Out-Null }
        }
    }
} finally {
    $app.Quit() | Out-Null
    [System.Runtime.InteropServices.Marshal]::ReleaseComObject($app) | Out-Null
}

Write-Host ""
Write-Host "done: $converted converted, $skipped up-to-date, $($failed.Count) failed"
if ($failed.Count -gt 0) {
    $failed | ForEach-Object { Write-Host "  FAILED: $_" }
    exit 1
}
