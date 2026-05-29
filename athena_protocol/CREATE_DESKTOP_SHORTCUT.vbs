' ============================================================================
' ATHENA COMMAND CENTER - CREATE DESKTOP SHORTCUT
' Automatically creates a desktop icon to launch the entire system
' ============================================================================

Option Explicit

Dim objShell, objFSO, strDesktop, strShortcutPath, objLink
Dim strBatchFile, strWorkingDir, strProjectRoot

' Get shell and file system objects
Set objShell = CreateObject("WScript.Shell")
Set objFSO = CreateObject("Scripting.FileSystemObject")

' Get the project root directory (where this script is located)
strProjectRoot = objFSO.GetParentFolderName(WScript.ScriptFullName)

' Get desktop path
strDesktop = objShell.SpecialFolders("Desktop")

' Define shortcut path and batch file
strShortcutPath = strDesktop & "\TOTAL BACKTESTER - LEARNING MACHINE.lnk"
strBatchFile = strProjectRoot & "\START_ATHENA.bat"

' Check if batch file exists
If Not objFSO.FileExists(strBatchFile) Then
    MsgBox "Error: START_ATHENA.bat not found at:" & vbCrLf & strBatchFile, vbCritical, "File Not Found"
    WScript.Quit 1
End If

' Create the shortcut
Set objLink = objShell.CreateShortCut(strShortcutPath)
objLink.TargetPath = strBatchFile
objLink.WorkingDirectory = strProjectRoot
objLink.Description = "Launch Athena Command Center - VIX Backtest Dashboard + Learning Engine"
objLink.IconLocation = "C:\Windows\System32\cmd.exe,0"
objLink.WindowStyle = 1  ' Normal window
objLink.Save

' Success message
MsgBox "✓ Desktop shortcut created successfully!" & vbCrLf & vbCrLf & _
        "Location: " & strShortcutPath & vbCrLf & vbCrLf & _
        "Double-click 'TOTAL BACKTESTER - LEARNING MACHINE' to launch the system.", _
        vbInformation, _
        "Athena Command Center"

WScript.Quit 0
