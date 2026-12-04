# Wi-Fi & AP Roaming Telemetry Analyzer - PowerShell Launcher
$ErrorActionPreference = "Stop"

function Test-PythonExecutable {
    param([string]$ExePath)

    if ([string]::IsNullOrWhiteSpace($ExePath)) { return $false }
    # Ignorar el alias de Microsoft Store (WindowsApps), ya que falla si Store tiene errores o no hay Python instalado alli
    if ($ExePath -match '(?i)\\Microsoft\\WindowsApps\\') { return $false }
    if (-not (Test-Path -LiteralPath $ExePath -PathType Leaf)) { return $false }

    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $verOut = & $ExePath -c "import sys; print('{}.{}'.format(sys.version_info[0], sys.version_info[1]))" 2>$null
        $verText = ($verOut | Out-String).Trim()
        if ($LASTEXITCODE -eq 0 -and $verText -match '^(\d+)\.(\d+)$') {
            $major = [int]$Matches[1]
            $minor = [int]$Matches[2]
            return ($major -gt 3 -or ($major -eq 3 -and $minor -ge 6))
        }
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $prevEAP
    }
    return $false
}

function Get-VersionSortKey {
    param([string]$Text)
    if ($Text -match '(\d+)\.(\d+)') {
        return ([int]$Matches[1] * 1000) + [int]$Matches[2]
    }
    if ($Text -match '(?i)Python(\d)(\d+)') {
        return ([int]$Matches[1] * 1000) + [int]$Matches[2]
    }
    return 0
}

function Find-PythonExecutable {
    # 1. Variable de entorno explicita (permite override manual sin editar el script)
    if (-not [string]::IsNullOrWhiteSpace($env:PYTHON_EXE)) {
        if (Test-PythonExecutable $env:PYTHON_EXE) { return $env:PYTHON_EXE }
    }

    # 2. Entorno virtual local del proyecto (si existe)
    foreach ($venvExe in @(
        (Join-Path $PSScriptRoot ".venv\Scripts\python.exe"),
        (Join-Path $PSScriptRoot "venv\Scripts\python.exe")
    )) {
        if (Test-PythonExecutable $venvExe) { return $venvExe }
    }

    # 3. Buscar en PATH ignorando el alias de Microsoft Store (WindowsApps)
    foreach ($cmdName in @("python", "python3")) {
        $cmds = Get-Command $cmdName -All -CommandType Application -ErrorAction SilentlyContinue
        foreach ($cmd in $cmds) {
            if (Test-PythonExecutable $cmd.Source) { return $cmd.Source }
        }
    }

    # 4. Carpetas locales y de sistema de instalaciones estandar de Python (mas reciente primero)
    $rawBases = @()
    if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        $rawBases += (Join-Path $env:LOCALAPPDATA "Programs\Python")
        $rawBases += (Join-Path $env:LOCALAPPDATA "Python")
    }
    if (-not [string]::IsNullOrWhiteSpace($env:ProgramFiles)) {
        $rawBases += $env:ProgramFiles
    }
    if (-not [string]::IsNullOrWhiteSpace(${env:ProgramFiles(x86)})) {
        $rawBases += ${env:ProgramFiles(x86)}
    }
    $rawBases += "C:\"

    $folderCandidates = @()
    foreach ($base in ($rawBases | Where-Object { Test-Path -LiteralPath $_ })) {
        $dirs = Get-ChildItem -LiteralPath $base -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '(?i)^(Python\d|pythoncore-)' }
        foreach ($dir in $dirs) {
            $exe = Join-Path $dir.FullName "python.exe"
            if (Test-Path -LiteralPath $exe -PathType Leaf) {
                $folderCandidates += [PSCustomObject]@{
                    Path    = $exe
                    SortKey = Get-VersionSortKey $dir.Name
                }
            }
        }
    }
    foreach ($cand in ($folderCandidates | Sort-Object SortKey -Descending)) {
        if (Test-PythonExecutable $cand.Path) { return $cand.Path }
    }

    # 5. Registro de Windows (PEP 514: instalaciones locales o en rutas personalizadas)
    $regCandidates = @()
    foreach ($regRoot in @(
        "HKCU:\Software\Python\PythonCore",
        "HKLM:\Software\Python\PythonCore",
        "HKLM:\Software\WOW6432Node\Python\PythonCore"
    )) {
        if (-not (Test-Path $regRoot)) { continue }
        foreach ($verKey in (Get-ChildItem $regRoot -ErrorAction SilentlyContinue)) {
            $installPathKey = Join-Path $verKey.PSPath "InstallPath"
            if (-not (Test-Path $installPathKey)) { continue }
            $props = Get-ItemProperty -Path $installPathKey -ErrorAction SilentlyContinue
            $exe = $null
            if ($props.ExecutablePath) {
                $exe = $props.ExecutablePath
            } elseif ($props.'(default)') {
                $exe = Join-Path $props.'(default)' "python.exe"
            }
            if ($exe) {
                $regCandidates += [PSCustomObject]@{
                    Path    = $exe
                    SortKey = Get-VersionSortKey $verKey.PSChildName
                }
            }
        }
    }
    foreach ($cand in ($regCandidates | Sort-Object SortKey -Descending)) {
        if (Test-PythonExecutable $cand.Path) { return $cand.Path }
    }

    # 6. Python Launcher (py.exe) resolviendo el ejecutable real de Python 3
    $pyLaunchers = @()
    $pyCmds = Get-Command py -All -CommandType Application -ErrorAction SilentlyContinue
    if ($pyCmds) {
        $pyLaunchers += ($pyCmds | ForEach-Object { $_.Source })
    }
    if (-not [string]::IsNullOrWhiteSpace($env:SystemRoot)) {
        $pyLaunchers += (Join-Path $env:SystemRoot "py.exe")
    }
    if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        $pyLaunchers += (Join-Path $env:LOCALAPPDATA "Programs\Python\Launcher\py.exe")
    }
    foreach ($pyExe in ($pyLaunchers | Where-Object { $_ } | Select-Object -Unique)) {
        if ($pyExe -match '(?i)\\Microsoft\\WindowsApps\\') { continue }
        if (-not (Test-Path -LiteralPath $pyExe -PathType Leaf)) { continue }
        $prevEAP = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $resolved = (& $pyExe -3 -c "import sys; print(sys.executable)" 2>$null | Out-String).Trim()
            if ($LASTEXITCODE -eq 0 -and (Test-PythonExecutable $resolved)) {
                return $resolved
            }
        } catch {
            # Continuar con la siguiente opcion
        } finally {
            $ErrorActionPreference = $prevEAP
        }
    }

    return $null
}

Write-Host "======================================================" -ForegroundColor Cyan
Write-Host "  Wi-Fi & AP Roaming Telemetry Analyzer" -ForegroundColor Cyan
Write-Host "======================================================" -ForegroundColor Cyan

Set-Location $PSScriptRoot

$PythonExe = Find-PythonExecutable

if ($PythonExe) {
    Write-Host "Python detectado: $PythonExe" -ForegroundColor DarkGray
    Write-Host "Iniciando servidor en http://localhost:8050 ..." -ForegroundColor Green
    Write-Host "Presiona Ctrl+C en esta consola para detener el servidor.`n" -ForegroundColor DarkGray
    & $PythonExe "$PSScriptRoot\server.py" @args
} else {
    Write-Host "[ERROR] No se encontro una instalacion local valida de Python 3.6+." -ForegroundColor Red
    Write-Host "Se omitio el alias de Microsoft Store (WindowsApps)." -ForegroundColor DarkYellow
    Write-Host "Por favor instala Python 3.6+ desde https://www.python.org/downloads/ (marca 'Add python.exe to PATH')" -ForegroundColor Yellow
    Write-Host "o define la variable de entorno PYTHON_EXE apuntando a tu python.exe." -ForegroundColor Yellow
    Read-Host "Presiona Enter para salir"
}
