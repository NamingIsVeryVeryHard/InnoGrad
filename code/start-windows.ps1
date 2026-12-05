param(
    [switch]$Setup,
    [switch]$InitializeDemo,
    [ValidateSet('chat', 'agent', 'rules')][string]$ModelMode
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$backendRoot = Join-Path $repoRoot 'backend'
$pythonExe = Join-Path $backendRoot '.venv\Scripts\python.exe'
$env:PYTHONUTF8 = '1'
if ($ModelMode) { $env:AI_MODE = $ModelMode }

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed: $Program (exit $LASTEXITCODE)" }
}

Push-Location $repoRoot
try {
    if ($Setup) {
        if (-not (Test-Path -LiteralPath $pythonExe)) {
            Invoke-Checked 'py' @('-3.12', '-m', 'venv', (Join-Path $backendRoot '.venv'))
        }
        Invoke-Checked $pythonExe @('-m', 'pip', 'install', '-r', (Join-Path $backendRoot 'requirements.lock.txt'))
        Push-Location (Join-Path $repoRoot 'frontend')
        try {
            Invoke-Checked 'npm.cmd' @('ci')
            Invoke-Checked 'npm.cmd' @('run', 'build')
        } finally { Pop-Location }
    }
    if (-not (Test-Path -LiteralPath $pythonExe)) { throw 'Run with -Setup first (Python 3.12 and Node.js required).' }
    if (-not (Test-Path -LiteralPath (Join-Path $repoRoot 'frontend\dist\prototype\index.html'))) {
        throw 'Frontend build missing. Run with -Setup first.'
    }
    Push-Location $backendRoot
    try {
        Invoke-Checked $pythonExe @('-m', 'alembic', 'upgrade', 'head')
        if ($InitializeDemo) {
            # Only for an empty local database. Existing accounts are never reset.
            Invoke-Checked $pythonExe @('-m', 'app.seed')
            Write-Host 'Keep the generated demo passwords locally. Do not commit or share them publicly.'
        }
        Invoke-Checked $pythonExe @('-m', 'app.run_local')
    } finally { Pop-Location }
} finally { Pop-Location }
