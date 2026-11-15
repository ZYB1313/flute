<#
.SYNOPSIS
    Batch-1 supplementary checks (Windows-side): encoding, line endings,
    mount sources, placeholders, inventory.

.NOTES
    Companion to scripts/_validate_batch1.py. This one covers the things
    that matter specifically because the project is authored on Windows
    but runs in Linux containers: CRLF, BOM, and shebang bytes.

    Every file read is guarded. A missing file FAILS loudly instead of
    being silently treated as "0 CRLF found" -- an earlier revision of
    this script produced exactly that false positive.
#>

$ErrorActionPreference = 'Stop'

# Project root = parent of the directory holding this script.
$Root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $Root '.env.example'))) {
    Write-Output "FATAL: cannot locate project root (looked at '$Root')"
    exit 1
}
Set-Location -LiteralPath $Root

$Script:Pass = 0
$Script:Fail = 0
$Script:FailList = New-Object System.Collections.Generic.List[string]

function Report {
    param([bool]$Condition, [string]$Message)
    if ($Condition) {
        $Script:Pass++
        Write-Output "  PASS  $Message"
    } else {
        $Script:Fail++
        $Script:FailList.Add($Message)
        Write-Output "  FAIL  $Message"
    }
}

function Read-Bytes {
    param([string]$Relative)
    $full = Join-Path $Root $Relative
    if (-not (Test-Path -LiteralPath $full)) { return $null }
    return [IO.File]::ReadAllBytes($full)
}

function Test-FileBytes {
    param(
        [string]$Relative,
        [switch]$RequireLf,
        [switch]$RequireShebang
    )
    $b = Read-Bytes -Relative $Relative
    if ($null -eq $b) {
        Report $false "$Relative exists"
        return
    }
    Report ($b.Length -gt 0) "$Relative is non-empty ($($b.Length) bytes)"

    # BOM detection
    $bom = 'none'
    if ($b.Length -ge 2 -and $b[0] -eq 0xFF -and $b[1] -eq 0xFE) { $bom = 'UTF-16 LE' }
    elseif ($b.Length -ge 2 -and $b[0] -eq 0xFF -and $b[1] -eq 0xFE) { $bom = 'UTF-16 LE' }
    elseif ($b.Length -ge 2 -and $b[0] -eq 0xFE -and $b[1] -eq 0xFF) { $bom = 'UTF-16 BE' }
    elseif ($b.Length -ge 3 -and $b[0] -eq 0xEF -and $b[1] -eq 0xBB -and $b[2] -eq 0xBF) { $bom = 'UTF-8' }
    Report ($bom -eq 'none') "$Relative has no BOM (found: $bom)"

    if ($RequireLf) {
        $crlf = 0
        for ($i = 0; $i -lt $b.Length - 1; $i++) {
            if ($b[$i] -eq 13 -and $b[$i + 1] -eq 10) { $crlf++ }
        }
        $loneCr = ($b | Where-Object { $_ -eq 13 }).Count - $crlf
        Report ($crlf -eq 0 -and $loneCr -eq 0) "$Relative is pure LF (CRLF=$crlf, lone CR=$loneCr)"
    }

    if ($RequireShebang) {
        $n = [Math]::Min(40, $b.Length)
        $head = [Text.Encoding]::ASCII.GetString($b, 0, $n) -replace "[\r\n].*$", ''
        Report ($head.StartsWith('#!')) "$Relative starts with a shebang ('$head')"
    }
}

# ---------------------------------------------------------------------
Write-Output ''
Write-Output '=== A. nginx.conf must contain no envsubst placeholders ==='
Write-Output '    (it is mounted raw; only templates/ goes through envsubst)'
$mainPath = Join-Path $Root 'deploy\nginx\nginx.conf'
if (Test-Path -LiteralPath $mainPath) {
    $main = Get-Content -Raw -LiteralPath $mainPath
    $ph = [regex]::Matches($main, '\$\{[A-Z_0-9]+\}')
    Report ($ph.Count -eq 0) "nginx.conf placeholder count = $($ph.Count)"
    if ($ph.Count -gt 0) { $ph | ForEach-Object { Write-Output "        $($_.Value)" } }
} else {
    Report $false 'deploy/nginx/nginx.conf exists'
}

Write-Output ''
Write-Output '=== B. template placeholders resolve to a variable compose sets ==='
$tmplPath = Join-Path $Root 'deploy\nginx\templates\app.conf.template'
$compPath = Join-Path $Root 'deploy\docker-compose.yml'
if ((Test-Path -LiteralPath $tmplPath) -and (Test-Path -LiteralPath $compPath)) {
    $tmpl = Get-Content -Raw -LiteralPath $tmplPath
    $tp = @([regex]::Matches($tmpl, '\$\{([A-Z_0-9]+)\}') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
    Write-Output "    template uses: $($tp -join ', ')"
    $comp = Get-Content -Raw -LiteralPath $compPath
    foreach ($name in $tp) {
        Report ($comp -match "(?m)^\s*$name\s*:") "docker-compose.yml sets $name"
    }
    Report ($tp.Count -gt 0) 'template actually uses at least one placeholder (check is not vacuous)'
} else {
    Report $false 'app.conf.template and docker-compose.yml both exist'
}

Write-Output ''
Write-Output '=== C. compose bind-mount sources exist ==='
foreach ($cf in @('deploy\docker-compose.core.yml', 'deploy\docker-compose.yml')) {
    $cfFull = Join-Path $Root $cf
    if (-not (Test-Path -LiteralPath $cfFull)) { Report $false "$cf exists"; continue }
    Write-Output "--- $cf ---"
    $found = 0
    foreach ($l in Get-Content -LiteralPath $cfFull) {
        if ($l -match '^\s*#') { continue }
        if ($l -match '-\s*(\./[^:]+):([^:\s]+)') {
            $found++
            $src = $Matches[1] -replace '^\./', ''
            $srcFull = Join-Path (Join-Path $Root 'deploy') $src
            Report (Test-Path -LiteralPath $srcFull) "$cf mount source ./$src exists"
        }
    }
    Report ($found -gt 0) "$cf declares bind mounts (found $found)"
}

Write-Output ''
Write-Output '=== D. build contexts ==='
$ctxChecks = @(
    @{ File = 'deploy\docker-compose.core.yml'; Ctx = '..\backend';   Optional = $false }
    @{ File = 'deploy\docker-compose.yml';      Ctx = '..\backend';   Optional = $false }
    @{ File = 'deploy\docker-compose.yml';      Ctx = '..\frontend';  Optional = $true  }
)
foreach ($c in $ctxChecks) {
    $resolved = [IO.Path]::GetFullPath((Join-Path (Join-Path $Root 'deploy') $c.Ctx))
    $exists = Test-Path -LiteralPath $resolved
    if ($c.Optional -and -not $exists) {
        Write-Output "  SKIP  $($c.File) context $($c.Ctx) -- arrives in batch 14 (expected)"
    } else {
        Report $exists "$($c.File) context $($c.Ctx) exists"
    }
    if ($exists) {
        Report (Test-Path -LiteralPath (Join-Path $resolved 'Dockerfile')) "$($c.Ctx)/Dockerfile exists"
    }
}

Write-Output ''
Write-Output '=== E/F/G. bytes, line endings, BOM, shebang ==='
$linuxFiles = @(
    'backend\entrypoint.sh', 'scripts\backup.sh', 'scripts\restore.sh', 'Makefile',
    'deploy\nginx\nginx.conf', 'deploy\nginx\templates\app.conf.template',
    'deploy\nginx\snippets\security-headers.conf', '.env.example',
    'deploy\postgres\init-extensions.sql',
    'deploy\docker-compose.core.yml', 'deploy\docker-compose.yml',
    'backend\Dockerfile', 'backend\requirements.txt', 'backend\app\main.py',
    'backend\pyproject.toml', '.gitattributes', '.gitignore', '.dockerignore',
    'backend\.dockerignore'
)
foreach ($f in $linuxFiles) {
    Test-FileBytes -Relative $f -RequireLf
}
foreach ($f in @('backend\entrypoint.sh', 'scripts\backup.sh', 'scripts\restore.sh')) {
    Test-FileBytes -Relative $f -RequireShebang
}

Write-Output ''
Write-Output '=== H. Makefile recipe lines use real TAB ==='
$mkPath = Join-Path $Root 'Makefile'
if (Test-Path -LiteralPath $mkPath) {
    $mk = [IO.File]::ReadAllText($mkPath)
    $tabCount = ([regex]::Matches($mk, '(?m)^\t')).Count
    Report ($tabCount -gt 0) "Makefile has $tabCount TAB-indented recipe lines"

    $inRecipe = $false
    $bad = New-Object System.Collections.Generic.List[int]
    $lineno = 0
    foreach ($line in ($mk -split "`n")) {
        $lineno++
        $raw = $line -replace "`r$", ''
        if ($raw.StartsWith("`t")) { $inRecipe = $true; continue }
        if ($raw.Trim() -eq '') { $inRecipe = $false; continue }
        if ($raw -match '^\S') { $inRecipe = $false; continue }
        if ($inRecipe -and $raw -match '^ {1,}\S') { $bad.Add($lineno) }
    }
    Report ($bad.Count -eq 0) "no space-indented lines inside recipe bodies (offenders: $($bad.Count))"
    if ($bad.Count -gt 0) { $bad | Select-Object -First 10 | ForEach-Object { Write-Output "        line $_" } }
} else {
    Report $false 'Makefile exists'
}

Write-Output ''
Write-Output '=== I. .env.example vs README consistency ==='
$envPath = Join-Path $Root '.env.example'
$readmePath = Join-Path $Root 'README.md'
if ((Test-Path -LiteralPath $envPath) -and (Test-Path -LiteralPath $readmePath)) {
    $envText = Get-Content -Raw -LiteralPath $envPath
    $readme = Get-Content -Raw -LiteralPath $readmePath
    $keys = @([regex]::Matches($envText, '(?m)^([A-Za-z_][A-Za-z0-9_]*)=') | ForEach-Object { $_.Groups[1].Value })
    Report ($keys.Count -gt 40) ".env.example defines $($keys.Count) keys"

    # Only the "环境变量" section documents env keys. Scanning the whole
    # README picks up unrelated SCREAMING_CASE tokens -- notably the
    # `RESTORE` confirmation phrase that restore.sh requires you to type,
    # which is not an environment variable at all.
    $secMatch = [regex]::Match($readme, '(?s)^##\s*环境变量(.*?)(?=^##\s|\z)', 'Multiline')
    Report $secMatch.Success 'README has a 环境变量 section'
    if ($secMatch.Success) {
        $section = $secMatch.Groups[1].Value
        $docKeys = @([regex]::Matches($section, '`([A-Z][A-Z0-9_]{2,})`') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
        Report ($docKeys.Count -gt 0) "环境变量 section documents $($docKeys.Count) keys (check is not vacuous)"
        $ghost = $docKeys | Where-Object { $keys -notcontains $_ }
        Report ($ghost.Count -eq 0) "every documented env key exists in .env.example (ghosts: $($ghost -join ', '))"
        if ($ghost.Count -gt 0) { $ghost | ForEach-Object { Write-Output "        ghost: $_" } }
    }

    # Reverse direction: the most important keys must be documented.
    $mustDocument = @('SECRET_KEY', 'DEV_MODE', 'MAIL_BACKEND', 'ROBOTS_NOINDEX', 'MAX_ACTIVE_SESSIONS', 'SIGNED_URL_TTL_SECONDS')
    $readmeAll = [regex]::Matches($readme, '`([A-Z][A-Z0-9_]{2,})`') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique
    foreach ($k in $mustDocument) {
        Report ($readmeAll -contains $k) "README documents $k"
    }
} else {
    Report $false '.env.example and README.md both exist'
}

Write-Output ''
Write-Output '=== J. inventory ==='
$all = Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object { $_.FullName -notmatch '\\\.git\\' }
Write-Output "    total files: $($all.Count)"
$all | Sort-Object FullName | ForEach-Object {
    $rel = $_.FullName.Substring($Root.Length + 1)
    Write-Output ("    {0,8} B  {1}" -f $_.Length, $rel)
}
$empty = $all | Where-Object { $_.Length -eq 0 }
Report ($empty.Count -eq 0) "no zero-byte files delivered (found $($empty.Count))"
if ($empty.Count -gt 0) { $empty | ForEach-Object { Write-Output "        $($_.FullName)" } }

Write-Output ''
Write-Output ('=' * 62)
Write-Output "checks passed : $($Script:Pass)"
Write-Output "checks failed : $($Script:Fail)"
if ($Script:Fail -gt 0) {
    Write-Output ''
    Write-Output 'Failed:'
    $Script:FailList | ForEach-Object { Write-Output "  - $_" }
}
Write-Output ('=' * 62)
exit $(if ($Script:Fail -eq 0) { 0 } else { 1 })
