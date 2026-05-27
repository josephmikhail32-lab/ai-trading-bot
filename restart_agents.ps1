$WindowTitle = "TradingAgent24_7"

# Kill any existing trading-agent python processes
Get-Process python -ErrorAction SilentlyContinue | Stop-Process -Force -Confirm:$false

# Close the previous tagged PowerShell window (matched by title)
Get-Process powershell -ErrorAction SilentlyContinue |
    Where-Object { $_.MainWindowTitle -eq $WindowTitle } |
    Stop-Process -Force -Confirm:$false

Start-Sleep -Milliseconds 800

# Launch a fresh window with the same identifying title
$cmd = "`$Host.UI.RawUI.WindowTitle = '$WindowTitle'; Set-Location 'c:\Users\josep\Downloads\claude codefiles\trading-agent'; python run_all.py"
Start-Process powershell -ArgumentList '-NoExit', '-Command', $cmd
