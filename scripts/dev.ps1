<#
.SYNOPSIS
    kb-site Windows task runner -- the PowerShell equivalent of the Makefile.

.DESCRIPTION
    `make` is not installed on Windows by default. This script provides the
    same targets so you never have to remember docker compose flags.

    Run it from anywhere; it locates the project root itself.

.PARAMETER Command
    help      Show all commands (default)
    env       Create .env from .env.example if missing
    doctor    Diagnose the environment WITHOUT starting anything (read-only)
    config    Print the resolved compose config (dry run, starts nothing)
    up        Start the backend-only stack (postgres + redis + api)
    down      Stop the backend-only stack
    full      Start the full stack including nginx + frontend (batch 14+)
    full-down Stop the full stack
    ps        List containers
    logs      Tail api logs
    health    Probe the health endpoint
    build     Build images without starting
    migrate   Run database migrations (batch 4+)
    seed      Load the demo knowledge base (batch 13+)
    admin     Create / reset the admin account (batch 13+)
    test      Run the backend test suite (batch 13+)
    backup    Dump postgres into .\backup
    shell     Open a bash shell inside the api container
    dbshell   Open psql against the database
    clean     Stop everything and DELETE all data (asks for confirmation)

.EXAMPLE
    .\scripts\dev.ps1 doctor
    .\scripts\dev.ps1 up
    .\scripts\dev.ps1 health

.NOTES
    --------------------------------------------------------------------
    Windows / Docker Compose V2 rules this script obeys
    --------------------------------------------------------------------
    These are not stylistic choices. Each one prevents a concrete failure
    that was observed on Windows PowerShell 5.1 + Docker Desktop:

    1. Call `docker compose` (the V2 plugin), never the `docker-compose`
       V1 compatibility shim. The shim initialises a console progress
       renderer and fails with:
           failed to get console: The handle is invalid.
       Typing the same command by hand works, because the shim only breaks
       when its stdout is not an interactive console.

    2. NEVER capture compose output into a variable ($x = Invoke-...) and
       never pipe it to Out-Null. Capturing stdout turns the stream into a
       pipe, Compose concludes it is non-interactive, and on Windows 5.1
       native stderr then gets rewrapped as NativeCommandError, which
       $ErrorActionPreference='Stop' escalates into a terminating error.
       Output is therefore streamed straight through to the console.

    3. `--progress plain` is passed explicitly so Compose does not attempt
       to build a TTY progress widget at all.

    4. `--project-directory` is deliberately NOT used. Compose resolves
       relative paths (`context: ../backend`, `env_file: ../.env`) against
       the *project directory*, and passing the repo root made those
       resolve to C:\backend and C:\.env -- outside the project. Omitting
       the flag makes Compose use the compose file's own directory
       (deploy\), which resolves every path correctly.

    5. `-f` and `--env-file` are absolute, so the current directory of the
       caller is irrelevant.

    6. $LASTEXITCODE is checked after every single compose invocation.

    If PowerShell refuses to run scripts (UnauthorizedAccess /
    PSSecurityException), the execution policy is blocking it. The scoped
    workaround for a single shell session is:
        Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
    That affects only the current window and reverts when you close it.
#>

[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet(
        'help', 'env', 'doctor', 'config', 'up', 'down', 'full', 'full-down', 'ps', 'logs',
        'health', 'build', 'migrate', 'seed', 'admin', 'test',
        'backup', 'shell', 'dbshell', 'clean'
    )]
    [string]$Command = 'help'
)

# 'Stop' makes cmdlet failures fatal, which is what we want for Test-Path /
# Copy-Item mistakes. Native command stderr is handled separately inside
# Invoke-Compose (see note 2 above), so this does not fight Docker.
$ErrorActionPreference = 'Stop'

# ---------- locate project root --------------------------------------
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$DeployDir   = Join-Path $ProjectRoot 'deploy'
$CoreCompose = Join-Path $DeployDir 'docker-compose.core.yml'
$FullCompose = Join-Path $DeployDir 'docker-compose.yml'
# 2GB 主机的低内存档。叠在完整栈之上，后者的值被它覆盖：
# redis maxmemory 1gb->96mb、postgres 100 连接->30、uvicorn 2 worker->1、
# celery 并发->1，并给每个容器加上内存上限。
# 只用于完整栈：本档还定义了 worker/beat/nginx/frontend，套到后端栈会凭空
# 多出这些服务。默认开启，因为本项目的目标部署机就是 2 核 2G。
$LowMemCompose = Join-Path $DeployDir 'docker-compose.low-memory.yml'
$EnvFile     = Join-Path $ProjectRoot '.env'
$EnvExample  = Join-Path $ProjectRoot '.env.example'
$BackupDir   = Join-Path $ProjectRoot 'backup'
$PgContainer = 'kbsite-postgres'
$AppContainer = 'kbsite-app'

# The full stack (project kb-site) and the core stack (kb-site-core) use the
# SAME container names but are different compose projects. Commands below talk
# to the running container by name (docker exec) so they work with whichever
# stack is up, instead of `compose -f core exec` which fails when only the full
# stack is running ("service postgres is not running").
function Test-ContainerRunning { param([string]$Name)
    $running = @(& docker ps --format '{{.Names}}')
    return ($running -contains $Name)
}

# The backend image only packages backend/, so scripts/ (seed_demo, create_admin)
# is NOT inside the container. Copy the needed host scripts into a temp dir that
# mirrors the repo layout (scripts/ next to backend/) so their ROOT/BACKEND path
# math resolves, run there, then clean up. Works with whichever stack is up.
function Invoke-ScriptInApp {
    param([string]$Module, [string[]]$Files)
    if (-not (Test-ContainerRunning $AppContainer)) {
        Stop-Fatal "container '$AppContainer' is not running. Start it with: .\scripts\dev.ps1 full"
    }
    $tmp = "/tmp/kbsite-run-$([guid]::NewGuid().ToString('N').Substring(0,8))"
    & docker exec $AppContainer mkdir -p "$tmp/scripts"
    foreach ($f in $Files) {
        & docker cp (Join-Path $ProjectRoot "scripts\$f") "${AppContainer}:$tmp/scripts/$f"
        if ($LASTEXITCODE -ne 0) { Stop-Fatal "docker cp $f failed" 3 }
    }
    & docker exec -w "$tmp/scripts" $AppContainer python -m $Module
    $code = $LASTEXITCODE
    & docker exec $AppContainer rm -rf $tmp
    if ($code -ne 0) { Stop-Fatal "$Module failed" $code }
}

function Write-Step  { param([string]$m) Write-Host "[kb-site] $m" -ForegroundColor Cyan }
function Write-Warn2 { param([string]$m) Write-Host "[kb-site] $m" -ForegroundColor Yellow }
function Write-Ok    { param([string]$m) Write-Host "[kb-site]   OK  $m" -ForegroundColor Green }
function Write-Bad   { param([string]$m) Write-Host "[kb-site]   BAD $m" -ForegroundColor Red }

function Stop-Fatal {
    param([string]$Message, [int]$Code = 1)
    Write-Host "[kb-site] ERROR: $Message" -ForegroundColor Red
    exit $Code
}

# ---------- docker discovery -----------------------------------------
# Resolves once and caches. Prefers the V2 plugin; falls back to the V1
# shim only if the plugin is genuinely absent, with a loud warning.
$script:DockerCmd  = $null
$script:DockerArgs = @()

function Resolve-Docker {
    if ($script:DockerCmd) { return }

    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $docker) {
        Stop-Fatal @'
docker is not installed or not on PATH.
Install Docker Desktop from https://www.docker.com/products/docker-desktop/
then start it and wait for the whale icon to stop animating.
'@
    }

    # `docker compose version` succeeds only when the V2 plugin is present.
    & docker compose version *> $null
    if ($LASTEXITCODE -eq 0) {
        $script:DockerCmd  = 'docker'
        $script:DockerArgs = @('compose', '--progress', 'plain')
        return
    }

    # V2 plugin missing. The shim still works for non-interactive commands,
    # but it is what produced "failed to get console" before.
    $shim = Get-Command docker-compose -ErrorAction SilentlyContinue
    if (-not $shim) {
        Stop-Fatal 'Neither the `docker compose` V2 plugin nor `docker-compose` is available. Update Docker Desktop.'
    }
    Write-Warn2 'the `docker compose` V2 plugin was not found; falling back to the `docker-compose` shim.'
    Write-Warn2 'If you see "failed to get console: The handle is invalid", update Docker Desktop.'
    $script:DockerCmd  = 'docker-compose'
    $script:DockerArgs = @('--progress', 'plain')
}

function Assert-DockerEngine {
    Resolve-Docker
    # `docker info` fails when the CLI exists but the engine is not running.
    & docker info *> $null
    if ($LASTEXITCODE -ne 0) {
        Stop-Fatal 'Docker is installed but the engine is not running. Start Docker Desktop and try again.'
    }
}

function Assert-Env {
    if (-not (Test-Path -LiteralPath $EnvFile)) {
        if (-not (Test-Path -LiteralPath $EnvExample)) {
            Stop-Fatal ".env is missing and .env.example was not found at $EnvExample"
        }
        Write-Warn2 '.env not found -- creating it from .env.example'
        Copy-Item -LiteralPath $EnvExample -Destination $EnvFile
        Write-Warn2 'EDIT .env: set SECRET_KEY and SEED_ADMIN_PASSWORD before going live.'
    }
}

# ---------- the single compose entry point ---------------------------
#
# THREE rules that this function exists to enforce. Each one was violated
# by the previous version and each caused a distinct, confusing failure:
#
# 1. Never capture Compose's stdout. `$null = Invoke-Compose ...`,
#    `$x = Invoke-Compose ...` and `Invoke-Compose ... | Out-Null` all
#    rewire stdout from the real console to a pipe. Compose then tries to
#    initialise its progress renderer, calls GetConsoleMode on a handle
#    that is no longer a console, and dies with
#        failed to get console: The handle is invalid
#    Typing the same command by hand works precisely because stdout is a
#    console then. So: call this function bare and let output flow.
#
# 2. Never return a value from a function that also runs a native command.
#    In PowerShell every line of native stdout joins the function's output
#    stream, so `return $LASTEXITCODE` hands the caller an Object[] of
#    (all output lines + the code). That made `$code -ne 0` meaningless and
#    blew up Stop-Fatal's [int]$Code binding. The exit code now travels via
#    $script:LastComposeExit instead.
#
# 3. Run the native call with $ErrorActionPreference='Continue'. Compose
#    writes normal progress and image notices to stderr; under 'Stop',
#    PowerShell 5.1 rewraps those as NativeCommandError and aborts the
#    script even when Docker succeeded.
#
# Streams output to the console. Sets $script:LastComposeExit.
function Invoke-Compose {
    param(
        [Parameter(Mandatory = $true)][string]$ComposeFile,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [string]$What = '',
        [switch]$MustSucceed
    )
    Assert-Env
    Resolve-Docker

    $all = @()
    $all += $script:DockerArgs
    $all += @('-f', $ComposeFile)
    # 完整栈自动叠加低内存档（2 核 2G 目标机）。放在 -f 之后、--env-file 之前，
    # compose 按文件顺序合并，后者覆盖前者。后端栈不叠：本档定义了
    # worker/beat/nginx/frontend，套上去会凭空多出这些服务。
    # 设 KBSTACK_PROFILE=default 可临时回到未限额的默认档（例如在大机器上压测）。
    if ($ComposeFile -eq $FullCompose -and $env:KBSTACK_PROFILE -ne 'default') {
        if (Test-Path -LiteralPath $LowMemCompose) {
            $all += @('-f', $LowMemCompose)
        } else {
            Write-Warn2 "low-memory profile not found at $LowMemCompose; starting with DEFAULT limits (unsafe on a 2GB host)."
        }
    }
    $all += @('--env-file', $EnvFile)
    $all += $Arguments

    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        # Bare call: stdout/stderr go straight to the console. Do not
        # assign, do not pipe, do not redirect (see rule 1).
        & $script:DockerCmd @all
        $script:LastComposeExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }

    if ($MustSucceed -and $script:LastComposeExit -ne 0) {
        $label = if ($What) { $What } else { "docker compose $($Arguments -join ' ')" }
        Stop-Fatal "$label failed (docker compose exit code $script:LastComposeExit)" $script:LastComposeExit
    }
}

# Exit code of the most recent Invoke-Compose call. Read this instead of
# relying on a return value (rule 2 above).
$script:LastComposeExit = 0

# Batch-gated targets: fail with a clear message instead of a cryptic one.
function Assert-Delivered {
    param([string]$RelativePath, [string]$Batch)
    $full = Join-Path $ProjectRoot $RelativePath
    if (-not (Test-Path -LiteralPath $full)) {
        Stop-Fatal "$RelativePath is not delivered yet (arrives in batch $Batch). Nothing to run."
    }
}

function Show-Help {
    Write-Host ''
    Write-Host 'kb-site -- Windows task runner' -ForegroundColor White
    Write-Host '------------------------------' -ForegroundColor White
    Write-Host ''
    $rows = @(
        @{ c = 'doctor';    d = 'Diagnose the environment, start nothing (run this first)' }
        @{ c = 'env';       d = 'Create .env from .env.example' }
        @{ c = 'config';    d = 'Print resolved compose config (dry run)' }
        @{ c = 'up';        d = 'Start backend stack (postgres + redis + api)' }
        @{ c = 'down';      d = 'Stop the backend stack' }
        @{ c = 'full';      d = 'Start full stack incl. nginx + frontend (batch 14+)' }
        @{ c = 'full-down'; d = 'Stop the full stack' }
        @{ c = 'ps';        d = 'List containers' }
        @{ c = 'logs';      d = 'Tail api logs' }
        @{ c = 'health';    d = 'Probe http://localhost:8000/health' }
        @{ c = 'build';     d = 'Build images without starting' }
        @{ c = 'migrate';   d = 'Run database migrations (batch 4+)' }
        @{ c = 'seed';      d = 'Load the demo knowledge base (batch 13+)' }
        @{ c = 'admin';     d = 'Create / reset the admin account (batch 13+)' }
        @{ c = 'test';      d = 'Run backend tests (batch 13+)' }
        @{ c = 'backup';    d = 'Dump database into .\backup' }
        @{ c = 'shell';     d = 'Bash shell inside the api container' }
        @{ c = 'dbshell';   d = 'psql against the database' }
        @{ c = 'clean';     d = 'Stop everything and DELETE all data' }
    )
    foreach ($r in $rows) {
        Write-Host ('  .\scripts\dev.ps1 {0,-10}' -f $r.c) -NoNewline -ForegroundColor Green
        Write-Host $r.d
    }
    Write-Host ''
    Write-Host 'Typical first run:' -ForegroundColor White
    Write-Host '  .\scripts\dev.ps1 doctor'
    Write-Host '  .\scripts\dev.ps1 up'
    Write-Host '  .\scripts\dev.ps1 health'
    Write-Host ''
    Write-Host 'Resource profile (full stack only):' -ForegroundColor White
    Write-Host '  default behaviour = low-memory profile, sized for a 2 vCPU / 2GB host.'
    Write-Host '  To start WITHOUT limits (big machine, load testing):'
    Write-Host '    $env:KBSTACK_PROFILE = "default"; .\scripts\dev.ps1 full'
    Write-Host '  Clear it again with: Remove-Item Env:\KBSTACK_PROFILE'
    Write-Host ''
}

# ---------- doctor: read-only diagnosis ------------------------------
function Invoke-Doctor {
    Write-Host ''
    Write-Host 'kb-site environment doctor' -ForegroundColor White
    Write-Host 'Read-only: this starts nothing and changes nothing.' -ForegroundColor DarkGray
    Write-Host ''
    $fail = 0

    # 1. docker CLI
    $d = Get-Command docker -ErrorAction SilentlyContinue
    if ($d) {
        Write-Ok "docker CLI: $($d.Source)"
        & docker compose version *> $null
        if ($LASTEXITCODE -eq 0) {
            $v = (& docker compose version) -join ''
            Write-Ok "compose V2 plugin: $v"
        } else {
            Write-Bad 'compose V2 plugin NOT found -- update Docker Desktop'
            $fail++
        }
    } else {
        Write-Bad 'docker CLI not on PATH'
        $fail++
    }

    # 2. engine reachable
    & docker info *> $null
    if ($LASTEXITCODE -eq 0) { Write-Ok 'docker engine is running' }
    else { Write-Bad 'docker engine not running -- start Docker Desktop'; $fail++ }

    # 3. required files
    foreach ($f in @($CoreCompose, $FullCompose, $EnvExample)) {
        if (Test-Path -LiteralPath $f) { Write-Ok "present: $f" }
        else { Write-Bad "missing: $f"; $fail++ }
    }

    # 4. .env
    if (Test-Path -LiteralPath $EnvFile) {
        Write-Ok ".env present: $EnvFile"
        $content = Get-Content -LiteralPath $EnvFile -Encoding UTF8
        foreach ($key in @('POSTGRES_PASSWORD', 'SECRET_KEY', 'SEED_ADMIN_PASSWORD')) {
            $line = $content | Where-Object { $_ -match "^\s*$key=" } | Select-Object -First 1
            if ($null -eq $line) { Write-Bad ".env has no $key"; $fail++ }
            else {
                $val = ($line -split '=', 2)[1]
                if ([string]::IsNullOrWhiteSpace($val)) { Write-Bad ".env $key is EMPTY"; $fail++ }
                else { Write-Ok ".env $key is set" }
            }
        }
    } else {
        Write-Warn2 ".env missing -- 'up' will create it from .env.example"
    }

    # 5. stray .env copies outside the project root. These are the residue of
    #    the old --project-directory bug: `env_file: ../.env` resolved outside
    #    the repo, so people copied .env to the parent directory to satisfy it.
    $parent = Split-Path -Parent $ProjectRoot
    $stray = @()
    if ($parent) {
        $cand = Join-Path $parent '.env'
        if ((Test-Path -LiteralPath $cand) -and ($cand -ne $EnvFile)) { $stray += $cand }
    }
    $deployEnv = Join-Path $DeployDir '.env'
    if (Test-Path -LiteralPath $deployEnv) { $stray += $deployEnv }
    if ($stray.Count -gt 0) {
        Write-Warn2 'stray .env copies found (no longer needed now that --project-directory is gone):'
        foreach ($s in $stray) { Write-Host "           $s" -ForegroundColor Yellow }
        Write-Warn2 'They are not read by this script. Removing them is optional and up to you.'
    } else {
        Write-Ok 'no stray .env copies beside the project'
    }

    # 6. ports
    foreach ($port in @(8000, 5432, 6379)) {
        $p = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
        if ($p) {
            $owner = (Get-Process -Id $p[0].OwningProcess -ErrorAction SilentlyContinue).ProcessName
            Write-Warn2 "port $port is already in use by $owner (PID $($p[0].OwningProcess))"
        } else {
            Write-Ok "port $port is free"
        }
    }

    # 7. compose config parses and resolves paths inside the project
    if ((Test-Path -LiteralPath $CoreCompose)) {
        Write-Host ''
        Write-Host 'resolving deploy/docker-compose.core.yml ...' -ForegroundColor DarkGray
        $cfg = (& docker compose -f $CoreCompose --env-file $EnvFile config 2>&1) -join "`n"
        if ($LASTEXITCODE -ne 0) {
            Write-Bad 'compose config failed to parse'
            Write-Host $cfg -ForegroundColor Red
            $fail++
        } else {
            Write-Ok 'compose config parsed'
            $bad = [regex]::Matches($cfg, 'context:\s*(\S+)') |
                Where-Object { $_.Groups[1].Value -notlike "$ProjectRoot*" }
            if ($bad) {
                foreach ($b in $bad) { Write-Bad "build context escapes the project: $($b.Groups[1].Value)" }
                $fail++
            } else {
                Write-Ok 'all build contexts resolve inside the project root'
            }
        }
    }

    # 8. batch-gated directories
    Write-Host ''
    if (Test-Path -LiteralPath (Join-Path $ProjectRoot 'frontend\package.json')) {
        Write-Ok 'frontend is delivered -- `full` will work'
    } else {
        Write-Warn2 'frontend not delivered yet (batch 14) -- use `up`, not `full`'
    }
    if (Test-Path -LiteralPath (Join-Path $ProjectRoot 'backend\alembic\env.py')) {
        Write-Ok 'alembic is delivered -- `migrate` will work'
    } else {
        Write-Warn2 'alembic not delivered yet (batch 4) -- `migrate` is gated off'
    }

    Write-Host ''
    if ($fail -eq 0) {
        Write-Host 'doctor: no blocking problems found.' -ForegroundColor Green
        Write-Host 'Next: .\scripts\dev.ps1 up' -ForegroundColor White
    } else {
        Write-Host "doctor: $fail blocking problem(s) found -- fix them before running 'up'." -ForegroundColor Red
        exit 1
    }
}

# ---------- dispatch -------------------------------------------------
switch ($Command) {

    'help' { Show-Help }

    'doctor' {
        Assert-DockerEngine
        Invoke-Doctor
    }

    'env' {
        if (Test-Path -LiteralPath $EnvFile) {
            Write-Step '.env already exists, leaving it untouched'
        } else {
            Copy-Item -LiteralPath $EnvExample -Destination $EnvFile
            Write-Step 'created .env -- EDIT SECRET_KEY AND SEED_ADMIN_PASSWORD BEFORE GOING LIVE'
        }
    }

    'config' {
        Assert-DockerEngine
        Write-Step 'resolved configuration for deploy/docker-compose.core.yml'
        Invoke-Compose -ComposeFile $CoreCompose -Arguments @('config') -What 'compose config' -MustSucceed
    }

    'up' {
        Assert-DockerEngine
        Write-Step 'starting the backend stack (first run builds the image, this takes a few minutes)'
        Invoke-Compose -ComposeFile $CoreCompose -Arguments @('up', '-d', '--build') -What 'compose up' -MustSucceed
        Write-Host ''
        Write-Step 'stack is up. Verify with:'
        Write-Host '  .\scripts\dev.ps1 health'
        Write-Host '  curl http://localhost:8000/health'
    }

    'down' {
        Assert-DockerEngine
        Invoke-Compose -ComposeFile $CoreCompose -Arguments @('down')
    }

    'full' {
        Assert-DockerEngine
        Assert-Delivered -RelativePath 'frontend\package.json' -Batch '14'
        if ($env:KBSTACK_PROFILE -eq 'default') {
            Write-Warn2 'profile: DEFAULT (no memory limits) -- do NOT use this on a 2GB host.'
        } else {
            Write-Step 'profile: low-memory (2 vCPU / 2GB target: 1 uvicorn worker, celery concurrency 1, redis 96mb, pg 30 conns)'
        }
        Write-Step 'starting the full stack'
        Invoke-Compose -ComposeFile $FullCompose -Arguments @('up', '-d', '--build') -What 'compose up (full)' -MustSucceed
        Write-Step 'full stack is up: http://localhost'
    }

    'full-down' {
        Assert-DockerEngine
        Invoke-Compose -ComposeFile $FullCompose -Arguments @('down')
    }

    'ps' {
        Assert-DockerEngine
        # By container name, not by compose project: works whether the core or
        # the full stack is up (they are different projects, same names).
        & docker ps -a --filter "name=kbsite-" --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
    }

    'logs' {
        Assert-DockerEngine
        # By container name for the same reason as 'ps'. Tails the API log,
        # which is what you want 90% of the time; nginx/frontend have their
        # own containers if needed.
        if (-not (Test-ContainerRunning $AppContainer)) {
            Stop-Fatal "container '$AppContainer' is not running. Start it with: .\scripts\dev.ps1 full"
        }
        $prev = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try { & docker logs -f --tail 100 $AppContainer } finally { $ErrorActionPreference = $prev }
    }

    'health' {
        # The full stack does NOT publish port 8000 (only nginx 80/443), so try
        # the core port first and fall back to nginx's /health proxy.
        $urls = @('http://localhost:8000/health', 'http://localhost/health')
        $done = $false
        foreach ($u in $urls) {
            try {
                $resp = Invoke-WebRequest -Uri $u -UseBasicParsing -TimeoutSec 10
                Write-Step "HTTP $($resp.StatusCode) via $u"
                Write-Host $resp.Content
                $done = $true
                break
            } catch { continue }
        }
        if (-not $done) {
            Stop-Fatal "api not reachable at :8000 or :80. Start the full stack with: .\scripts\dev.ps1 full"
        }
    }

    'build' {
        Assert-DockerEngine
        Invoke-Compose -ComposeFile $CoreCompose -Arguments @('build') -What 'compose build' -MustSucceed
    }

    'migrate' {
        Assert-DockerEngine
        Assert-Delivered -RelativePath 'backend\alembic\env.py' -Batch '4'
        if (-not (Test-ContainerRunning $AppContainer)) {
            Stop-Fatal "container '$AppContainer' is not running. Start it with: .\scripts\dev.ps1 full"
        }
        & docker exec $AppContainer alembic upgrade head
        if ($LASTEXITCODE -ne 0) { Stop-Fatal 'alembic upgrade failed' $LASTEXITCODE }
    }

    'seed' {
        Assert-DockerEngine
        Assert-Delivered -RelativePath 'scripts\seed_demo.py' -Batch '13'
        Invoke-ScriptInApp -Module 'seed_demo' -Files @('seed_demo.py', '_b5_support.py')
    }

    'admin' {
        Assert-DockerEngine
        Assert-Delivered -RelativePath 'scripts\create_admin.py' -Batch '13'
        Invoke-ScriptInApp -Module 'create_admin' -Files @('create_admin.py')
    }

    'test' {
        Assert-DockerEngine
        Assert-Delivered -RelativePath 'backend\tests\conftest.py' -Batch '13'
        Invoke-Compose -ComposeFile $CoreCompose -Arguments @('exec', '-T', 'app', 'pytest', '-q') -What 'pytest' -MustSucceed
    }

    'backup' {
        Assert-DockerEngine
        if (-not (Test-Path -LiteralPath $BackupDir)) {
            New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
        }
        $stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
        $dbOut = Join-Path $BackupDir "kbsite-db-$stamp.sql.gz"

        $running = @(& docker ps --format '{{.Names}}')
        if ($running -notcontains $PgContainer) {
            Stop-Fatal "container '$PgContainer' is not running. Start it with: .\scripts\dev.ps1 up"
        }

        Write-Step "dumping database to $dbOut"
        # Docker cannot redirect a gzip stream from PowerShell directly, so
        # dump inside the container and copy the file out.
        $inContainer = "/tmp/kbsite-db-$stamp.sql.gz"
        $prev = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        & docker exec $PgContainer sh -c "pg_dump -U kbsite -d kbsite --no-owner --no-privileges --clean --if-exists | gzip -9 > $inContainer"
        $dumpCode = $LASTEXITCODE
        & docker cp "${PgContainer}:$inContainer" $dbOut
        $cpCode = $LASTEXITCODE
        & docker exec $PgContainer rm -f $inContainer
        $ErrorActionPreference = $prev

        if ($dumpCode -ne 0) { Stop-Fatal 'pg_dump failed -- nothing was written' 2 }
        if ($cpCode -ne 0)   { Stop-Fatal 'docker cp failed' 3 }
        if (-not (Test-Path -LiteralPath $dbOut)) { Stop-Fatal 'dump file was not created' 4 }

        $size = (Get-Item -LiteralPath $dbOut).Length
        if ($size -lt 1024) {
            Write-Warn2 "dump is suspiciously small ($size bytes) -- verify it before relying on it"
        }
        Write-Step ("database dump written: $dbOut ($size bytes)")

        Write-Step 'pruning backups older than 7 days'
        $cutoff = (Get-Date).AddDays(-7)
        Get-ChildItem -LiteralPath $BackupDir -File -Filter 'kbsite-db-*.sql.gz' |
            Where-Object { $_.LastWriteTime -lt $cutoff } |
            ForEach-Object {
                Write-Step "  removing $($_.Name)"
                Remove-Item -LiteralPath $_.FullName
            }

        Write-Host ''
        Write-Step 'NOTE: this Windows path backs up the DATABASE ONLY.'
        Write-Warn2 'For attachments too (the full backup), run scripts/backup.sh under WSL or Git Bash.'
    }

    # shell / dbshell are interactive: -T must NOT be passed, and output must
    # not be captured, or the pty is lost and the shell exits immediately.
    'shell' {
        Assert-DockerEngine
        if (-not (Test-ContainerRunning $AppContainer)) {
            Stop-Fatal "container '$AppContainer' is not running. Start it with: .\scripts\dev.ps1 full"
        }
        $prev = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try { & docker exec -it $AppContainer bash } finally { $ErrorActionPreference = $prev }
    }

    'dbshell' {
        Assert-DockerEngine
        if (-not (Test-ContainerRunning $PgContainer)) {
            Stop-Fatal "container '$PgContainer' is not running. Start it with: .\scripts\dev.ps1 full"
        }
        $prev = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try { & docker exec -it $PgContainer psql -U kbsite -d kbsite } finally { $ErrorActionPreference = $prev }
    }

    'clean' {
        Assert-DockerEngine
        Write-Host ''
        Write-Host 'This DELETES postgres data, redis data and uploaded attachments.' -ForegroundColor Red
        Write-Host 'It cannot be undone. Take a backup first: .\scripts\dev.ps1 backup' -ForegroundColor Red
        Write-Host ''
        $answer = Read-Host 'Type yes to continue'
        if ($answer -eq 'yes') {
            Invoke-Compose -ComposeFile $CoreCompose -Arguments @('down', '-v', '--remove-orphans')
            if (Test-Path -LiteralPath (Join-Path $ProjectRoot 'frontend\package.json')) {
                Invoke-Compose -ComposeFile $FullCompose -Arguments @('down', '-v', '--remove-orphans')
            }
            Write-Step 'cleaned'
        } else {
            Write-Step 'aborted -- nothing was changed'
        }
    }
}
