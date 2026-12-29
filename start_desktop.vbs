' Windowless launcher for XiaoDesk Desktop Studio (no flashing CMD console)
Option Explicit
Dim fso, shell, appDir, pyw, mainPy, batPath
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
appDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = appDir
pyw = appDir & "\.venv\Scripts\pythonw.exe"
mainPy = appDir & "\main.py"
batPath = appDir & "\app.bat"
If fso.FileExists(pyw) And fso.FileExists(mainPy) Then
    shell.Run """" & pyw & """ """ & mainPy & """ app", 0, False
Else
    shell.Run """" & batPath & """", 1, False
End If
