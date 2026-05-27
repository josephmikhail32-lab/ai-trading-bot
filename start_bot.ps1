# Trading bot supervisor — auto-restarts python on crash, survives external
# Stop-Process. Uses Start-Process -PassThru + Wait-Process so the parent
# tracks the actual python PID instead of waiting on a hung cmd/Tee pipeline.
# stderr merges into stdout INSIDE python via the -u flag plus shell redirect.

$ErrorActionPreference = "Continue"
$Host.UI.RawUI.WindowTitle = "Trading Bot (auto-restart wrapper)"

$botDir = "C:\Users\josep\Downloads\claude codefiles\trading-agent"
$logDir = Join-Path $botDir "logs"
if (-not (Test-Path $logDir)) {
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
}
Set-Location $botDir

# Keep last 10 run logs
Get-ChildItem -Path $logDir -Filter "run-*.log" -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending |
    Select-Object -Skip 10 |
    Remove-Item -Force -ErrorAction SilentlyContinue

$supervisorLog = Join-Path $logDir "supervisor.log"

function Write-Sup($msg, $color = "Cyan") {
    $line = "[$([DateTime]::Now)] $msg"
    $line | Out-File -Append -FilePath $supervisorLog -Encoding ascii
    Write-Host $line -ForegroundColor $color
}

# Kill any orphaned bot python from a previous crash so we don't double-run
Get-Process python -ErrorAction SilentlyContinue | Where-Object {
    try {
        $cmd = (Get-CimInstance Win32_Process -Filter "ProcessId=$($_.Id)" -ErrorAction SilentlyContinue).CommandLine
        $cmd -and $cmd -match "run_all\.py"
    } catch { $false }
} | ForEach-Object {
    Write-Sup ("Found orphan python PID $($_.Id) running run_all.py — terminating before restart") "Yellow"
    Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}

while ($true) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $logFile = Join-Path $logDir "run-$stamp.log"

    Write-Host ""
    Write-Host "================================================================" -ForegroundColor Cyan
    Write-Sup "Starting python run_all.py. Log: $logFile"
    Write-Host "================================================================" -ForegroundColor Cyan

    # Start python as a tracked child. -u = unbuffered. Stderr merged into stdout.
    # PassThru gives us the Process object so we can wait on the real PID.
    $proc = Start-Process -FilePath "python" `
        -ArgumentList "-u", "run_all.py" `
        -WorkingDirectory $botDir `
        -RedirectStandardOutput $logFile `
        -RedirectStandardError "$logFile.err" `
        -NoNewWindow `
        -PassThru

    Write-Sup "python PID $($proc.Id) launched"

    # Block until python exits. If user kills it externally, Wait-Process returns.
    try {
        Wait-Process -Id $proc.Id -ErrorAction Stop
    } catch {
        # Process already gone — fall through
    }

    $code = if ($proc.HasExited) { $proc.ExitCode } else { "unknown" }
    Write-Sup "python PID $($proc.Id) exited with code $code. Restarting in 15s." "Yellow"

    # Merge any stderr that arrived after python detached
    if ((Test-Path "$logFile.err") -and (Get-Item "$logFile.err").Length -gt 0) {
        "`n=== STDERR ===" | Add-Content -Path $logFile -Encoding ascii
        Get-Content "$logFile.err" | Add-Content -Path $logFile -Encoding ascii
    }
    Remove-Item "$logFile.err" -ErrorAction SilentlyContinue

    Start-Sleep -Seconds 15
}
