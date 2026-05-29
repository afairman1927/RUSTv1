# 🚀 ATHENA COMMAND CENTER - DESKTOP LAUNCHER SETUP

## One-Time Setup (2 minutes)

### Step 1: Create the Desktop Shortcut

Navigate to the project folder and run the VBScript to create the desktop shortcut:

```bash
C:\Users\afair\THE PUB\RUSTv1\athena_protocol\CREATE_DESKTOP_SHORTCUT.vbs
```

**OR** simply double-click the file in File Explorer:
```
C:\Users\afair\THE PUB\RUSTv1\athena_protocol\
└── CREATE_DESKTOP_SHORTCUT.vbs  ← Double-click this
```

You'll see a confirmation dialog:
```
✓ Desktop shortcut created successfully!

Location: C:\Users\{YourUsername}\Desktop\TOTAL BACKTESTER - LEARNING MACHINE.lnk

Double-click 'TOTAL BACKTESTER - LEARNING MACHINE' to launch the system.
```

---

## Daily Usage: One Click Launch

Now you have a **desktop icon** named:
```
TOTAL BACKTESTER - LEARNING MACHINE
```

Just **double-click it** and watch the magic happen:

### What Happens Automatically:

1. **Backend Window Opens** (Command Prompt)
   ```
   ATHENA BACKEND - FastAPI (localhost:8000)
   ```
   - FastAPI server initializes
   - Database connections established
   - Ready to receive backtest requests

2. **Waits 5 seconds** for backend to be ready ⏳

3. **Frontend Window Opens** (Command Prompt)
   ```
   ATHENA FRONTEND - React (localhost:5173)
   ```
   - React dev server starts
   - Webpack bundles files
   - HMR (hot module reloading) enabled

4. **Waits 8 seconds** for frontend to be ready ⏳

5. **Browser Opens Automatically** 🌐
   ```
   http://localhost:5173
   ```
   - Athena Command Center dashboard loads
   - Ready to run backtests and learning algorithms

6. **Launcher Window** closes automatically
   - Your two server windows remain open
   - Continue working in your browser

---

## What You See

### Three Windows Open in Sequence:

```
┌─────────────────────────────────────────────┐
│ Window 1: Backend Server (stays open)       │
│ Title: "ATHENA BACKEND - FastAPI..."        │
│ Shows: Server startup messages              │
│ Port: 8000                                  │
└─────────────────────────────────────────────┘
                    ↓ (after 5 sec)
┌─────────────────────────────────────────────┐
│ Window 2: Frontend Server (stays open)      │
│ Title: "ATHENA FRONTEND - React..."         │
│ Shows: Build and dev server messages        │
│ Port: 5173                                  │
└─────────────────────────────────────────────┘
                    ↓ (after 8 sec)
┌─────────────────────────────────────────────┐
│ Browser Window (Chrome/Firefox/Edge)        │
│ URL: http://localhost:5173                  │
│ Shows: ATHENA COMMAND CENTER DASHBOARD      │
│        (ready to use!)                      │
└─────────────────────────────────────────────┘
```

---

## Stopping the System

When you're done:

1. **Close the browser** (optional, doesn't stop servers)
2. **Close the Backend window** (Cmd prompt showing FastAPI)
   - Right-click on title bar → Close, OR
   - Type `exit` and press Enter
3. **Close the Frontend window** (Cmd prompt showing React)
   - Right-click on title bar → Close, OR
   - Type `exit` and press Enter

Next time you want to use Athena, just **double-click the desktop icon again!**

---

## Troubleshooting

### "File Not Found" Error
- Make sure both `START_ATHENA.bat` and `CREATE_DESKTOP_SHORTCUT.vbs` are in:
  ```
  C:\Users\afair\THE PUB\RUSTv1\athena_protocol\
  ```

### Shortcut Not Created
- Run VBScript as Administrator:
  1. Right-click `CREATE_DESKTOP_SHORTCUT.vbs`
  2. Select "Run as administrator"

### Backend Takes Too Long to Start
- If you see "Connection refused" in browser after 15 seconds:
  1. Wait another 10 seconds
  2. Refresh browser (F5)
  3. Check backend window for error messages

### Frontend Won't Load
- Check the React window for build errors
- Try refreshing the browser (Ctrl+F5 for hard refresh)
- Check http://localhost:8000/health in browser to verify backend is running

---

## Files Included

```
C:\Users\afair\THE PUB\RUSTv1\athena_protocol\
├── START_ATHENA.bat                    ← Main launcher script
├── CREATE_DESKTOP_SHORTCUT.vbs         ← Creates desktop icon (run once)
├── DESKTOP_LAUNCHER_SETUP.md           ← This file
├── api/
│   ├── athena_api.py                   ← FastAPI backend
│   ├── learning_engine.py              ← GA optimizer
│   └── requirements.txt
├── web/
│   └── frontend/                       ← React dashboard
│       ├── src/
│       ├── package.json
│       └── vite.config.ts
└── brain/                              ← Phase 1 backtest driver
    ├── backtest_driver.py
    └── (other backtest files)
```

---

## Summary

✅ **Setup**: Run `CREATE_DESKTOP_SHORTCUT.vbs` once  
✅ **Daily Use**: Double-click `TOTAL BACKTESTER - LEARNING MACHINE` icon  
✅ **Result**: Full system boots in 30 seconds, browser opens automatically  
✅ **Stop**: Close the two command windows when done  

That's it! No more terminal commands needed. 🎉

