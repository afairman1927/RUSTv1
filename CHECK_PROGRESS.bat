@echo off
echo ============================================
echo  Athena Grid Search - Progress Check
echo ============================================
echo.
echo Results so far in grid_search folder:
dir /b "C:\Users\afair\THE PUB\RUSTv1\athena_protocol\brain\backtest_results\grid_search\*.json" 2>nul | find /c ".json"
echo JSON files completed
echo.
echo Process status:
tasklist | findstr backtest_driver
if errorlevel 1 (
    echo ** GRID SEARCH IS DONE - process not running **
) else (
    echo Grid search still running...
)
echo.
echo Last 5 result files written:
dir /b /o-d "C:\Users\afair\THE PUB\RUSTv1\athena_protocol\brain\backtest_results\grid_search\*.json" 2>nul | more +0
echo.
pause
