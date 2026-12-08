# Scrit Cribbler service starter - launched at logon via Scheduled Task "ScritCribbler-Startup"
# Starts Ollama then the backend. Keep this script in the backend folder, next to app.py and .env.

$ErrorActionPreference = "Continue"
$root = $PSScriptRoot
$logDir = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# Read one setting from .env (inline comments and quotes stripped), with a default.
function Get-Setting($name, $default) {
    $envFile = Join-Path $root ".env"
    if (Test-Path $envFile) {
        foreach ($line in Get-Content $envFile) {
            if ($line -match "^\s*$name\s*=\s*([^#]*)") {
                $value = $Matches[1].Trim().Trim('"', "'")
                if ($value) { return $value }
            }
        }
    }
    return $default
}
$model = Get-Setting "OLLAMA_MODEL" "mistral"
$port = [int](Get-Setting "PORT" "5443")

# Optional workaround: -1 hides NVIDIA GPUs from Ollama, for older cards whose CUDA backend crashes.
$cuda = Get-Setting "OLLAMA_CUDA_VISIBLE_DEVICES" $null
if ($cuda) { $env:CUDA_VISIBLE_DEVICES = $cuda }

# --- Start Ollama serve (skip if already running) ---
$ollamaRunning = Get-NetTCPConnection -LocalPort 11434 -ErrorAction SilentlyContinue
if (-not $ollamaRunning) {
    Start-Process -FilePath "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" `
        -ArgumentList "serve" `
        -WindowStyle Hidden `
        -RedirectStandardOutput "$logDir\ollama.log" `
        -RedirectStandardError "$logDir\ollama.err.log"

    # Wait for Ollama's HTTP server to come up (up to 60s)
    $deadline = (Get-Date).AddSeconds(60)
    do {
        Start-Sleep -Seconds 2
        try {
            $resp = Invoke-WebRequest -Uri "http://localhost:11434/api/tags" -UseBasicParsing -TimeoutSec 3
            $ready = $resp.StatusCode -eq 200
        } catch {
            $ready = $false
        }
    } while (-not $ready -and (Get-Date) -lt $deadline)

    # /api/tags returning 200 only means the Ollama HTTP server is up - the model
    # itself is lazy-loaded on first inference request. Hitting Ollama with a real
    # request before that lazy-load finishes crashed ollama.exe outright during
    # testing (Vulkan/GTX 1050 Ti backend, ~11-14s load time). Force the load here,
    # synchronously, before Flask is allowed to start accepting real traffic.
    if ($ready) {
        try {
            Invoke-WebRequest -Uri "http://localhost:11434/api/generate" -Method Post `
                -Body (@{ model = $model; prompt = "Say OK."; stream = $false } | ConvertTo-Json) `
                -ContentType "application/json" -TimeoutSec 300 -UseBasicParsing | Out-Null
        } catch {
            # If warmup fails, Flask will still work - it just eats the lazy-load
            # cost (and crash risk) on its first real request instead.
            Add-Content -Path "$logDir\startup.log" -Value "$(Get-Date): Ollama warmup failed: $_"
        }
    }
}

# --- Start backend (HTTPS via cheroot; skip if already running) ---
$backendRunning = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if (-not $backendRunning) {
    Start-Process -FilePath (Join-Path $root "venv\Scripts\python.exe") `
        -ArgumentList "app.py" `
        -WorkingDirectory $root `
        -WindowStyle Hidden `
        -RedirectStandardOutput "$logDir\backend.log" `
        -RedirectStandardError "$logDir\backend.err.log"
}
