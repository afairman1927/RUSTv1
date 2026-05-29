@echo off
chcp 65001 >nul 2>&1
setlocal enabledelayedexpansion

REM ============================================================================
REM ATHENA COMMAND CENTER LAUNCHER
REM Boots FastAPI backend + React frontend + opens dashboard in browser
REM ============================================================================

echo.
echo ================================================================
echo.
echo      ATHENA COMMAND CENTER - TOTAL BACKTESTER
echo                 LEARNING MACHINE
echo.
echo ================================================================
echo.

REM Get the directory where this bat file lives
cd /d "%~dp0"
set PROJECT_ROOT=%cd%

echo [1/5] Checking Python and Node.js...
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found. Please install Python 3.10+
    pause
    exit /b 1
)

node --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Node.js not found. Please install Node.js 18+
    pause
    exit /b 1
)

echo OK - Python and Node.js found
echo.

REM ============================================================================
REM STEP 2: INSTALL PYTHON DEPENDENCIES (if needed)
REM ============================================================================
echo [2/5] Checking Python dependencies...
cd /d "%PROJECT_ROOT%\api"
pip show fastapi >nul 2>&1
if errorlevel 1 (
    echo Installing Python dependencies...
    pip install -r requirements.txt
)
echo OK - Python dependencies ready
echo.

REM ============================================================================
REM STEP 3: START FASTAPI BACKEND IN A NEW WINDOW
REM ============================================================================
echo [3/5] Starting FastAPI Backend Server...

REM Write a temp script for the backend (avoids nested-quote issues with spaces in path)
echo @echo off > "%TEMP%\athena_backend.bat"
echo cd /d "%PROJECT_ROOT%\api" >> "%TEMP%\athena_backend.bat"
echo set PYTHONPATH=%PROJECT_ROOT%\brain >> "%TEMP%\athena_backend.bat"
echo python -m uvicorn athena_api:app --reload --port 8000 >> "%TEMP%\athena_backend.bat"

start "ATHENA BACKEND - FastAPI :8000" cmd /k ""%TEMP%\athena_backend.bat""

echo OK - FastAPI starting on http://localhost:8000
echo Waiting 6 seconds for backend to initialize...
timeout /t 6 /nobreak >nul

echo.

REM ============================================================================
REM STEP 4: INSTALL NODE DEPS + START REACT FRONTEND IN A NEW WINDOW
REM ============================================================================
echo [4/5] Starting React Frontend Server...

cd /d "%PROJECT_ROOT%\web\frontend"

if not exist "node_modules" (
    echo Installing Node.js dependencies (first time only, ~1-2 min)...
    call npm install
    echo.
)

REM Write a temp script for the frontend
echo @echo off > "%TEMP%\athena_frontend.bat"
echo cd /d "%PROJECT_ROOT%\web\frontend" >> "%TEMP%\athena_frontend.bat"
echo npx vite --port 5173 >> "%TEMP%\athena_frontend.bat"

start "ATHENA FRONTEND - React :5173" cmd /k ""%TEMP%\athena_frontend.bat""

echo OK - React dev server starting on http://localhost:5173
echo Waiting 10 seconds for frontend to build...
timeout /t 10 /nobreak >nul

echo.

REM ============================================================================
REM STEP 5: OPEN BROWSER
REM ============================================================================
echo [5/5] Opening browser to dashboard...
start "" "http://localhost:5173"

echo.
echo ================================================================
echo.
echo   ATHENA COMMAND CENTER IS READY
echo.
echo   Backend:  http://localhost:8000
echo   Frontend: http://localhost:5173
echo   Health:   http://localhost:8000/health
echo.
echo   Two server windows are now running.
echo   Close them when you are done.
echo.
echo   You can close THIS window safely.
echo.
echo ================================================================
echo.

pause
endlocal
