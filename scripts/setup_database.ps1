<#
.SYNOPSIS
  Creates the PeoplesHR knowledge-base database (role, database, extensions, empty tables) on the
  PostgreSQL installed on this machine. Run it once, on a fresh server.

.DESCRIPTION
  Steps: read POSTGRES_PASSWORD from .env, ask once for the PostgreSQL superuser password, check
  pgvector is installed, check the database is not already set up, then run
  01_create_role_and_database.sql, 02_extensions.sql and 03_schema.sql with psql
  (-v ON_ERROR_STOP=1, so the first error stops everything). 03 runs as a single transaction, so a
  failure leaves no tables behind and the script can simply be run again.

  Passwords never appear on a command line. The superuser password is typed at a hidden prompt (or
  taken from PGPASSWORD if you already set it in this session) and is given to psql through the
  PGPASSWORD variable of each call only. The kb password reaches script 01 through KB_PASSWORD and
  script 03 through PGPASSWORD, again for those calls only. Your previous values are restored after
  every call. Run it in Windows PowerShell or Windows Terminal, not the PowerShell ISE.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\setup_database.ps1
#>
[CmdletBinding()]
param(
    [string]$PsqlPath = 'C:\Program Files\PostgreSQL\18\bin\psql.exe',
    [string]$DbHost = 'localhost',
    [int]$Port = 5432,
    [string]$SuperUser = 'postgres',
    # Empty = the .env in the repository root (resolved below: Windows PowerShell 5.1 leaves
    # $PSScriptRoot empty in param() defaults when the script is run with -File).
    [string]$EnvFile = ''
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
    # Same rules as python-dotenv / Docker Compose for the simple cases: KEY=VALUE lines, blank and
    # # comment lines ignored, optional "export " prefix, optional single or double quotes, an
    # unquoted value ends at " #", the LAST occurrence of a key wins. No ${...} interpolation.
    $result = ''
    foreach ($line in [System.IO.File]::ReadAllLines($Path)) {
        $text = $line.Trim().TrimStart([char]0xFEFF).Trim()
        if ($text -eq '' -or $text.StartsWith('#')) { continue }
        $text = $text -replace '^export\s+', ''
        $eq = $text.IndexOf('=')
        if ($eq -lt 1) { continue }
        if ($text.Substring(0, $eq).Trim() -cne $Key) { continue }
        $value = $text.Substring($eq + 1).Trim()
        $close = -1
        if ($value.StartsWith('"') -or $value.StartsWith("'")) {
            $close = $value.IndexOf($value[0], 1)
        }
        if ($close -gt 0) {
            $value = $value.Substring(1, $close - 1)
        }
        else {
            $value = ($value -replace '\s+#.*$', '').Trim()
        }
        $result = $value
    }
    return $result
}

function ConvertTo-PlainText([System.Security.SecureString]$Secure) {
    $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    $plain = [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    return $plain
}

function Restore-EnvVar([string]$Name, $Value) {
    if ($null -eq $Value) { Remove-Item "Env:$Name" -ErrorAction SilentlyContinue }
    else { Set-Item "Env:$Name" $Value }
}

function Invoke-Psql([string[]]$PsqlArgs, [string]$Password, [string]$KbPassword = '') {
    # Runs psql with the password in PGPASSWORD (and KB_PASSWORD for script 01) for this call only.
    # The exit code is left in $script:PsqlExit; psql's output is returned.
    $savedPg = $env:PGPASSWORD
    $savedKb = $env:KB_PASSWORD
    try {
        $env:PGPASSWORD = $Password
        if ($KbPassword -ne '') { $env:KB_PASSWORD = $KbPassword }
        & $PsqlPath @PsqlArgs
        $script:PsqlExit = $LASTEXITCODE
    }
    finally {
        Restore-EnvVar 'PGPASSWORD' $savedPg
        Restore-EnvVar 'KB_PASSWORD' $savedKb
    }
}

$scriptsDir = $PSScriptRoot
if ($EnvFile -eq '') { $EnvFile = Join-Path (Split-Path -Parent $scriptsDir) '.env' }
$connection = @('-X', '-h', $DbHost, '-p', "$Port", '-U', $SuperUser)
$script:PsqlExit = 0

# --- 1. Inputs ---------------------------------------------------------------------------------
Step "Reading POSTGRES_PASSWORD from $EnvFile"
if (-not (Test-Path -LiteralPath $EnvFile)) {
    Stop-Setup "The env file '$EnvFile' does not exist. Copy .env.example to .env and set POSTGRES_PASSWORD."
}
$kbPassword = Read-EnvValue $EnvFile 'POSTGRES_PASSWORD'
if ([string]::IsNullOrWhiteSpace($kbPassword)) {
    Stop-Setup "POSTGRES_PASSWORD is missing or empty in $EnvFile. Set it (letters and digits only) and run this script again."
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

Step "Superuser password for '$SuperUser' on ${DbHost}:${Port}"
if (Test-Path Env:PGPASSWORD) {
    Write-Host 'Using the PGPASSWORD already set in this PowerShell session as the superuser password.'
    $superPassword = $env:PGPASSWORD
}
else {
    $superPassword = ConvertTo-PlainText (Read-Host -AsSecureString "Password for PostgreSQL superuser '$SuperUser'")
}

# --- 2. Pre-checks -----------------------------------------------------------------------------
Step 'Checking that pgvector is installed and that the database is not already set up'
$probeSql = "SELECT (SELECT count(*) FROM pg_available_extensions WHERE name = 'vector') || ',' || (SELECT count(*) FROM pg_database WHERE datname = 'kb')"
$probe = Invoke-Psql ($connection + @('-d', 'postgres', '-v', 'ON_ERROR_STOP=1', '-t', '-A', '-c', $probeSql)) $superPassword
if ($script:PsqlExit -ne 0) {
    Stop-Setup "psql could not connect to ${DbHost}:${Port} as '$SuperUser' (exit code $($script:PsqlExit)). Check that the service is running, the port and the password."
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
    $existing = Invoke-Psql ($connection + @('-d', 'kb', '-v', 'ON_ERROR_STOP=1', '-t', '-A', '-c', "SELECT to_regclass('public.kb_documents') IS NOT NULL")) $superPassword
    if ($script:PsqlExit -ne 0) {
        Stop-Setup "psql could not read the existing 'kb' database (exit code $($script:PsqlExit))."
    }
    if (("$existing").Trim() -eq 't') {
        Stop-Setup "The database is already set up ('kb' already has the table public.kb_documents). Nothing was changed. Use 'uv run alembic upgrade head' for later schema changes."
    }
}

# --- 3. Run the three scripts ------------------------------------------------------------------
Step "01: role 'kb' and database 'kb' (superuser)"
Invoke-Psql ($connection + @('-d', 'postgres', '-v', 'ON_ERROR_STOP=1', '-f', (Join-Path $scriptsDir '01_create_role_and_database.sql'))) $superPassword $kbPassword
if ($script:PsqlExit -ne 0) { Stop-Setup "01_create_role_and_database.sql failed (exit code $($script:PsqlExit)). Nothing after it was run." }

Step '02: extensions vector and pgcrypto in database kb (superuser)'
Invoke-Psql ($connection + @('-d', 'kb', '-v', 'ON_ERROR_STOP=1', '-f', (Join-Path $scriptsDir '02_extensions.sql'))) $superPassword
if ($script:PsqlExit -ne 0) { Stop-Setup "02_extensions.sql failed (exit code $($script:PsqlExit)). Fix the error and run the script again." }

Step "03: empty tables and Alembic version 0001 (role 'kb', one transaction)"
Invoke-Psql @('-X', '-h', $DbHost, '-p', "$Port", '-U', 'kb', '-d', 'kb', '-v', 'ON_ERROR_STOP=1', '--single-transaction', '-f', (Join-Path $scriptsDir '03_schema.sql')) $kbPassword
if ($script:PsqlExit -ne 0) {
    Stop-Setup "03_schema.sql failed (exit code $($script:PsqlExit)). It ran as one transaction, so no table was created. Fix the error and run this script again."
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
