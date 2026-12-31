# B15: installs what is missing, checks the project, then opens the interface. Windows 10 or 11.
#   powershell -ExecutionPolicy Bypass -File INSTALL.ps1
# It installs Python and Ollama with winget, the tool of Microsoft. What is already there is kept.
$ErrorActionPreference = "Continue"
Set-Location -LiteralPath $PSScriptRoot

function Say($text) { Write-Host ""; Write-Host "=== $text" -ForegroundColor Yellow }

function Update-Path {      # a program installed a moment ago is found without a new window
    $all = @([Environment]::GetEnvironmentVariable("Path", "Machine"), [Environment]::GetEnvironmentVariable("Path", "User"), $env:Path)
    $env:Path = ($all | Where-Object { $_ }) -join [IO.Path]::PathSeparator
}

function Find-Python {      # full path of a Python 3.9 or later, or nothing
    $code = "import sys; print(sys.executable if sys.version_info >= (3, 9) else '')"
    foreach ($try in @(@("py", "-3"), @("python"), @("python3"))) {
        if (Get-Command $try[0] -ErrorAction SilentlyContinue) {
            $before = @($try | Select-Object -Skip 1)
            $found = & $try[0] @before -c $code 2>$null | Select-Object -Last 1
            if ($found -and (Test-Path -LiteralPath $found)) { return $found }
        }
    }
    if ($env:LOCALAPPDATA) {
        $exe = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue | Select-Object -Last 1
        if ($exe) { return $exe.FullName }
    }
}

function Find-Ollama {
    if (Get-Command ollama -ErrorAction SilentlyContinue) { return $true }
    return [bool]($env:LOCALAPPDATA -and (Test-Path "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"))
}

function Get-Program($id) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host "winget is missing. Open the Microsoft Store, install 'App Installer', then paste the command again." -ForegroundColor Red
        return
    }
    winget install --id $id -e --source winget --accept-package-agreements --accept-source-agreements | Out-Host
    Update-Path
}

Update-Path
Say "1 of 4. Python"
$python = Find-Python
if (-not $python) { Get-Program "Python.Python.3.13"; $python = Find-Python }
if (-not $python) { Write-Host "Python is not installed. Close this window, open a new one and paste the command again." -ForegroundColor Red; exit 1 }
Write-Host "OK: $python"

Say "2 of 4. Ollama, the program that runs the AI (more than 1 GB, please wait)"
if (-not (Find-Ollama)) { Get-Program "Ollama.Ollama" }
if (Find-Ollama) { Write-Host "OK" } else { Write-Host "Ollama is not installed. The check still works, but the interface will use the fixed rules." -ForegroundColor Red }

Say "3 of 4. Check of the project (a few minutes the first time)"
& $python (Join-Path "analysis" "check_all.py")
if ($LASTEXITCODE -ne 0) { Write-Host "Copy this window and send it to the team." -ForegroundColor Red; exit 1 }

Say "4 of 4. Interface"
Write-Host "The first time, it downloads the AI model (2.5 GB). Then your browser opens."
Write-Host "To stop: close this window. To open it again later: double-click INTERFACE.bat"
Read-Host "Press Enter to continue" | Out-Null
& $python run_local.py --app
