@echo off
title Trading Bot Dashboard
cd /d "%~dp0"
echo ====================================
echo Launching the live dashboard...
echo It opens at http://localhost:8501
echo Keep this window open. Close to stop.
echo ====================================
echo.
streamlit run tools/dashboard.py --server.headless true --browser.gatherUsageStats false
pause
