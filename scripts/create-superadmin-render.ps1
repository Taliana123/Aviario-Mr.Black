$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'

if (-not (Test-Path $python)) {
    Set-Location $projectRoot
    & python -m venv .venv
    if ($LASTEXITCODE -ne 0) {
        throw 'No se pudo crear el entorno .venv. Instala Python y vuelve a intentarlo.'
    }
    & $python -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) {
        throw 'No se pudieron instalar las dependencias del proyecto.'
    }
}

$databaseUri = Read-Host 'Pega la URI de sesión de PostgreSQL de Supabase (la entrada no se mostrará)' -AsSecureString
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($databaseUri)
$previousDbEngine = [Environment]::GetEnvironmentVariable('AVIARIO_DB_ENGINE', 'Process')
$previousDatabaseUri = [Environment]::GetEnvironmentVariable('AVIARIO_DATABASE_URL', 'Process')

try {
    $env:AVIARIO_DB_ENGINE = 'postgres'
    $env:AVIARIO_DATABASE_URL = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    Push-Location $projectRoot
    try {
        & $python -m flask --app app create-superadmin
        if ($LASTEXITCODE -ne 0) {
            throw 'No se pudo crear el superadministrador.'
        }
    }
    finally {
        Pop-Location
        if ($null -eq $previousDatabaseUri) {
            Remove-Item Env:AVIARIO_DATABASE_URL -ErrorAction SilentlyContinue
        } else {
            $env:AVIARIO_DATABASE_URL = $previousDatabaseUri
        }
        if ($null -eq $previousDbEngine) {
            Remove-Item Env:AVIARIO_DB_ENGINE -ErrorAction SilentlyContinue
        } else {
            $env:AVIARIO_DB_ENGINE = $previousDbEngine
        }
    }
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    $databaseUri.Dispose()
}
