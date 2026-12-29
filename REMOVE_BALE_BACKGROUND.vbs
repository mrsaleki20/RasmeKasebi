Option Explicit
On Error Resume Next

Dim shell, fso, startupFolder, taskNames, i, taskName, shortcutPath, command, userName
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
startupFolder = shell.SpecialFolders("Startup")
userName = shell.ExpandEnvironmentStrings("%USERNAME%")

' Stop only this user's worker process; customer data is never touched here.
command = "taskkill.exe /F /IM RasmeKasebi_Bale_Background.exe /FI " & Chr(34) & _
          "USERNAME eq " & userName & Chr(34) & " >nul 2>&1"
shell.Run command, 0, True

' Remove both commercial and isolated developer task names if present.
taskNames = Array("RasmeKasebi_Bale_Background", "RasmeKasebi_Bale_Background_DEVTEST")
For i = 0 To UBound(taskNames)
    taskName = taskNames(i)
    shell.Run "schtasks.exe /End /TN " & Chr(34) & taskName & Chr(34) & " >nul 2>&1", 0, True
    shell.Run "schtasks.exe /Delete /TN " & Chr(34) & taskName & Chr(34) & " /F >nul 2>&1", 0, True
Next

' Remove per-user Startup fallback shortcuts only.
shortcutPath = fso.BuildPath(startupFolder, "RasmeKasebi_Bale_Background.lnk")
If fso.FileExists(shortcutPath) Then fso.DeleteFile shortcutPath, True
shortcutPath = fso.BuildPath(startupFolder, "RasmeKasebi_Bale_Background_DEVTEST.lnk")
If fso.FileExists(shortcutPath) Then fso.DeleteFile shortcutPath, True

WScript.Quit 0
