@echo off
cd /d "C:\Users\afair\THE PUB\RUSTv1\athena_protocol\brain"
set PYTHONIOENCODING=utf-8
echo Starting grid search at %date% %time%
python backtest_driver.py --start 2026-03-01 --end 2026-05-06 --mode grid_search --output-dir "backtest_results\grid_search" > "backtest_results\grid_search_log.txt" 2>&1
echo Finished at %date% %time% >> "backtest_results\grid_search_log.txt"
pause
