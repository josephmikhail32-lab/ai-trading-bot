@echo off
title Trading Bot Backtest
cd /d "%~dp0"
echo ====================================
echo Trading Bot - Historical Backtest
echo ====================================
echo.
echo This will pull 12 months of Alpaca bars for your full watchlist
echo and replay every strategy. Takes about 2-5 minutes.
echo.
pause
echo.
python tools\backtest.py
echo.
echo ====================================
echo Results saved to: tools\backtest_results.csv
echo Open it in Excel to see every trade.
echo ====================================
echo.
echo Now running Monte Carlo on the same trades...
echo.
python tools\monte_carlo.py --sims 5000 --by-strategy
echo.
echo ====================================
echo Done. Hit any key to close.
echo ====================================
pause
