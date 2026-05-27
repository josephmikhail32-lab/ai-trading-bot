@echo off
title Trading Bot Quick Backtest (3 months, USO+AMD)
cd /d "%~dp0"
echo ====================================
echo Quick Backtest - 3 months, USO and AMD only
echo ====================================
echo Takes about 30 seconds.
echo.
python tools\backtest.py --months 3 --tickers USO,AMD
echo.
pause
