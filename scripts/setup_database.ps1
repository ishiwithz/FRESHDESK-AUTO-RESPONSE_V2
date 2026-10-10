<#
.SYNOPSIS
  Creates the PeoplesHR knowledge-base database (role, database, extensions, empty tables) on the
  PostgreSQL installed on this machine. Run it once, on a fresh server.

.DESCRIPTION
  Steps: read POSTGRES_PASSWORD from .env, check pgvector is installed, check the database is not
  already set up, then run 01_create_role_and_database.sql, 02_extensions.sql and 03_schema.sql
  with psql (-v ON_ERROR_STOP=1, so the first error stops everything).

  psql asks for the PostgreSQL superuser password itself; this script never reads or stores it.
  The "kb" password is passed to psql only through the PGPASSWORD variable of the 03 call, and the
  previous value of PGPASSWORD (if any) is restored afterwards.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\setup_database.ps1
#>
[CmdletBinding()]
param(
    [string]$PsqlPath = 'C:\Program Files\PostgreSQL\18\bin\psql.exe',
    [string]$DbHost = 'localhost',
    [int]$Port = 5432,
    [string]$SuperUser = 'postgres',
    [string]$EnvFile = (Join-Path (Split-Path -Parent $PSScriptRoot) '.env')
)

$ErrorActionPreference = 'Stop'

function Stop-Setup([string]$Message) {
    Write-Host ''
    Write-Host "STOPPED: $Message" -ForegroundColor Red
    exit 1
}

function Step([string]$Message) {
    Write-Host ''
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Read-EnvValue([string]$Path, [string]$Key) {
    # Plain KEY=VALUE lines; comments and blank lines are ignored; no ${...} interpolation.
    foreach ($line in [System.IO.File]::ReadAllLines($Path)) {
        $trimmed = $line.Trim().TrimStart([char]0xFEFF)
        if ($trimmed -eq '' -or $trimmed.StartsWith('#')) { continue }
        $eq = $trimmed.IndexOf('=')
        if ($eq -lt 1) { continue }
        if ($trimmed.Substring(0, $eq).Trim() -ne $Key) { continue }
        $value = $trimmed.Substring($eq + 1).Trim()
        $quoted = ($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'"))
        if ($value.Length -ge 2 -and $quoted) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        return $value
    }
    return ''
}

$scriptsDir = $PSScriptRoot
$connection = @('-X', '-h', $DbHost, '-p', "$Port", '-U', $SuperUser)

# --- 1. Inputs ---------------------------------------------------------------------------------
Step "Reading POSTGRES_PASSWORD from $EnvFile"
if (-not (Test-Path -LiteralPath $EnvFile)) {
    Stop-Setup "The env file '$EnvFile' does not exist. Copy .env.example to .env and set POSTGRES_PASSWORD."
}
$kbPassword = Read-EnvValue $EnvFile 'POSTGRES_PASSWORD'
if ([string]::IsNullOrWhiteSpace($kbPassword)) {
    Stop-Setup "POSTGRES_PASSWORD is empty in '$EnvFile'. Set it (letters and digits only) and run this script again."
}
if ($kbPassword -notmatch '^[A-Za-z0-9]+$') {
    Stop-Setup 'POSTGRES_PASSWORD must contain letters and digits only (it is placed inside DATABASE_URL).'
}
if (-not (Test-Path -LiteralPath $PsqlPath)) {
    Stop-Setup "psql was not found at '$PsqlPath'. Install PostgreSQL 18 or pass -PsqlPath."
}
foreach ($name in '01_create_role_and_database.sql', '02_extensions.sql', '03_schema.sql') {
    if (-not (Test-Path -LiteralPath (Join-Path $scriptsDir $name))) {
        Stop-Setup "Missing script $name next to setup_database.ps1."
    }
}

# --- 2. Pre-checks (psql asks for the superuser password) --------------------------------------
Step "Checking pgvector and the existing databases on ${DbHost}:${Port} (enter the '$SuperUser' password when psql asks)"
$probeSql = "SELECT (SELECT count(*) FROM pg_available_extensions WHERE name = 'vector') || ',' || (SELECT count(*) FROM pg_database WHERE datname = 'kb')"
$probe = & $PsqlPath @connection -d postgres -v ON_ERROR_STOP=1 -t -A -c $probeSql
if ($LASTEXITCODE -ne 0) {
    Stop-Setup "psql could not connect to ${DbHost}:${Port} as '$SuperUser' (exit code $LASTEXITCODE). Check that the service is running, the port and the password."
}
$parts = ("$probe").Trim().Split(',')
if ($parts.Count -ne 2) { Stop-Setup "Unexpected answer from psql: '$probe'" }

if ($parts[0] -ne '1') {
    Write-Host ''
    Write-Host 'pgvector is not installed on this PostgreSQL server (pg_available_extensions has no "vector").' -ForegroundColor Yellow
    Write-Host 'Install pgvector 0.8.7, then run this script again:'
    Write-Host '  1. Open an ADMIN "x64 Native Tools Command Prompt for VS 2022" (Visual Studio Build Tools, C++ workload).'
    Write-Host '  2. set "PGROOT=C:\Program Files\PostgreSQL\18"'
    Write-Host '  3. cd %TEMP%'
    Write-Host '     git clone --branch v0.8.7 https://github.com/pgvector/pgvector.git'
    Write-Host '     cd pgvector'
    Write-Host '  4. nmake /F Makefile.win'
    Write-Host '  5. nmake /F Makefile.win install'
    Write-Host 'Details: scripts\README.md'
    Stop-Setup 'pgvector is missing.'
}

if ($parts[1] -ne '0') {
    $existing = & $PsqlPath @connection -d kb -v ON_ERROR_STOP=1 -t -A -c "SELECT to_regclass('public.kb_documents') IS NOT NULL"
    if ($LASTEXITCODE -ne 0) {
        Stop-Setup "psql could not read the existing 'kb' database (exit code $LASTEXITCODE)."
    }
    if (("$existing").Trim() -eq 't') {
        Stop-Setup "The database is already set up ('kb' already has the table public.kb_documents). Nothing was changed. Use 'uv run alembic upgrade head' for later schema changes."
    }
}

# --- 3. Run the three scripts ------------------------------------------------------------------
Step "01: role 'kb' and database 'kb' (superuser)"
& $PsqlPath @connection -d postgres -v ON_ERROR_STOP=1 -v "kb_password=$kbPassword" -f (Join-Path $scriptsDir '01_create_role_and_database.sql')
if ($LASTEXITCODE -ne 0) { Stop-Setup "01_create_role_and_database.sql failed (exit code $LASTEXITCODE). Nothing after it was run." }

Step '02: extensions vector and pgcrypto in database kb (superuser)'
& $PsqlPath @connection -d kb -v ON_ERROR_STOP=1 -f (Join-Path $scriptsDir '02_extensions.sql')
if ($LASTEXITCODE -ne 0) { Stop-Setup "02_extensions.sql failed (exit code $LASTEXITCODE). Fix the error and run the script again." }

Step "03: empty tables and Alembic version 0001 (role 'kb')"
$hadPassword = Test-Path Env:PGPASSWORD
$previousPassword = $env:PGPASSWORD
try {
    $env:PGPASSWORD = $kbPassword
    & $PsqlPath -X -h $DbHost -p "$Port" -U kb -d kb -v ON_ERROR_STOP=1 -f (Join-Path $scriptsDir '03_schema.sql')
    $schemaExit = $LASTEXITCODE
}
finally {
    if ($hadPassword) { $env:PGPASSWORD = $previousPassword } else { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }
}
if ($schemaExit -ne 0) {
    Stop-Setup "03_schema.sql failed (exit code $schemaExit). Fix the error, drop the 'kb' database if it is half-built, and run the script again."
}

# --- 4. Done -----------------------------------------------------------------------------------
Write-Host ''
Write-Host 'Database ready: role kb, database kb, extensions vector + pgcrypto, all tables created (empty), Alembic at 0001.' -ForegroundColor Green
Write-Host ''
Write-Host 'Next steps:'
Write-Host '  1. Keep DATABASE_URL=postgresql://kb:${POSTGRES_PASSWORD}@localhost:5432/kb in .env'
Write-Host '  2. Put the guide PDFs in data\user-guides (one subfolder per module).'
Write-Host '  3. uv run python -m guide_ingestor scan'
Write-Host '  Later schema changes: uv run alembic upgrade head'
