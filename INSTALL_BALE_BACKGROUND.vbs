Option Explicit
On Error Resume Next

Const TASK_CREATE_OR_UPDATE = 6
Const TASK_LOGON_INTERACTIVE_TOKEN = 3
Const TASK_ACTION_EXEC = 0
Const TASK_TRIGGER_LOGON = 9
Const TASK_INSTANCES_STOP_EXISTING = 3

Dim shell, fso, folderPath, taskName, logPath, network, userId
Dim scheduler, rootFolder, taskDefinition, trigger, action, registeredTask, runningTask
Dim pyExe, pywExe, workerExe, actionPath, actionArgs, message, isDevTest, arg, profilePath, workerVersion
Dim versionHandle, existingTask, existingDefinition, existingAction, versionPath, sourcePath, sourceText
Dim startupFolder, startupShortcutPath, startupShortcutName, startupShortcut
Dim fallbackCommand, regErrorNumber, regErrorDescription, regErrorSource, fallbackErrorText, fallbackLaunchError

Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
folderPath = fso.GetParentFolderName(WScript.ScriptFullName)
isDevTest = False
For Each arg In WScript.Arguments
    If LCase(Trim(CStr(arg))) = "--devtest" Then isDevTest = True
Next
If isDevTest Then
    taskName = "RasmeKasebi_Bale_Background_DEVTEST"
Else
    taskName = "RasmeKasebi_Bale_Background"
End If
logPath = shell.ExpandEnvironmentStrings("%TEMP%\RasmeKasebi_Bale_Task_Install.log")

Sub LogLine(text)
    Dim handle
    On Error Resume Next
    Set handle = fso.OpenTextFile(logPath, 8, True, -1)
    If Err.Number = 0 Then
        handle.WriteLine Now & " " & text
        handle.Close
    End If
    Err.Clear
End Sub

Sub Fail(text)
    LogLine "ERROR: " & text
    WScript.Echo "ERROR: " & text
    WScript.Quit 1
End Sub

Function IsDevelopmentSourceBuild()
    Dim handle, body
    IsDevelopmentSourceBuild = False
    sourcePath = folderPath & "\src\rasme_kasebi_persian\build_policy.py"
    If Not fso.FileExists(sourcePath) Then Exit Function
    Err.Clear
    Set handle = fso.OpenTextFile(sourcePath, 1, False, 0)
    If Err.Number <> 0 Then
        Err.Clear
        Exit Function
    End If
    body = handle.ReadAll
    handle.Close
    IsDevelopmentSourceBuild = (InStr(body, "BUILD_CHANNEL = ""development""") > 0)
End Function

Function ReadWorkerVersion()
    Dim handle, value
    ReadWorkerVersion = "unknown"
    versionPath = folderPath & "\VERSION.txt"
    If Not fso.FileExists(versionPath) Then Exit Function
    Err.Clear
    Set handle = fso.OpenTextFile(versionPath, 1, False, 0)
    If Err.Number <> 0 Then
        Err.Clear
        Exit Function
    End If
    value = Trim(handle.ReadAll)
    handle.Close
    If Len(value) > 0 Then ReadWorkerVersion = value
End Function

Function IsSupportedPython(candidate)
    Dim rc, quoted
    IsSupportedPython = False
    If Len(candidate) = 0 Then Exit Function
    If Not fso.FileExists(candidate) Then Exit Function
    quoted = Chr(34) & candidate & Chr(34)
    Err.Clear
    rc = shell.Run(quoted & " -c ""import sys; sys.exit(0 if sys.version_info >= (3,8) else 1)""", 0, True)
    If Err.Number = 0 And rc = 0 Then IsSupportedPython = True
    Err.Clear
End Function

Function TryWherePython()
    Dim execObj, line, candidate
    TryWherePython = ""
    Err.Clear
    Set execObj = shell.Exec("%ComSpec% /d /c where python.exe 2>nul")
    If Err.Number <> 0 Then
        Err.Clear
        Exit Function
    End If
    Do While Not execObj.StdOut.AtEndOfStream
        line = Trim(execObj.StdOut.ReadLine)
        If IsSupportedPython(line) Then
            TryWherePython = line
            Exit Function
        End If
    Loop
End Function

Function TryWherePyPython()
    Dim execObj, line, quoted, pyRun, candidate
    TryWherePyPython = ""
    Err.Clear
    Set execObj = shell.Exec("%ComSpec% /d /c where py.exe 2>nul")
    If Err.Number <> 0 Then
        Err.Clear
        Exit Function
    End If
    Do While Not execObj.StdOut.AtEndOfStream
        line = Trim(execObj.StdOut.ReadLine)
        If Len(line) > 0 And fso.FileExists(line) Then
            quoted = Chr(34) & line & Chr(34)
            Err.Clear
            Set pyRun = shell.Exec(quoted & " -3.8 -c ""import sys; print(sys.executable if sys.version_info >= (3,8) and sys.version_info < (3,9) else '')""")
            If Err.Number = 0 Then
                Do While Not pyRun.StdOut.AtEndOfStream
                    candidate = Trim(pyRun.StdOut.ReadLine)
                    If Len(candidate) > 0 And fso.FileExists(candidate) Then
                        If IsSupportedPython(candidate) Then
                            TryWherePyPython = candidate
                            Exit Function
                        End If
                    End If
                Loop
            End If
            Err.Clear
        End If
    Loop
End Function

Function FindPython()
    Dim baseLocal, baseRoaming, programFiles, programFilesX86, candidates, candidate, i, found
    baseLocal = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%")
    baseRoaming = shell.ExpandEnvironmentStrings("%APPDATA%")
    programFiles = shell.ExpandEnvironmentStrings("%ProgramFiles%")
    programFilesX86 = shell.ExpandEnvironmentStrings("%ProgramFiles(x86)%")
    candidates = Array( _
        baseLocal & "\Programs\Python\Python38\python.exe", _
        baseLocal & "\Programs\Python\Python38-32\python.exe", _
        programFiles & "\Python38\python.exe", _
        programFilesX86 & "\Python38-32\python.exe", _
        "C:\Python38\python.exe", _
        "C:\Python38-32\python.exe" _
    )
    For i = 0 To UBound(candidates)
        candidate = candidates(i)
        If IsSupportedPython(candidate) Then
            FindPython = candidate
            Exit Function
        End If
    Next
    ' Match the desktop launcher priority: Python 3.8 paths, then py -3.8,
    ' then the default python command. This avoids a different interpreter set.
    found = TryWherePyPython()
    If Len(found) > 0 Then
        FindPython = found
        Exit Function
    End If
    ' Match the desktop launcher priority: Python 3.8 paths, then py -3.8,
    ' then the default python command. This avoids a different interpreter set.
    found = TryWherePython()
    If Len(found) > 0 Then
        FindPython = found
    Else
        FindPython = ""
    End If
End Function

Function CreateStartupFallback(shortcutPath, failureText)
    Dim startupLink, createError, createDescription
    CreateStartupFallback = False
    failureText = ""
    On Error Resume Next
    Err.Clear
    Set startupLink = shell.CreateShortcut(shortcutPath)
    If Err.Number <> 0 Then
        createError = Err.Number
        createDescription = Err.Description
        failureText = "CreateShortcut failed; HRESULT=0x" & Right("00000000" & Hex(createError), 8) & "; " & createDescription
        Err.Clear
        Exit Function
    End If
    startupLink.TargetPath = actionPath
    startupLink.Arguments = actionArgs
    startupLink.WorkingDirectory = folderPath
    startupLink.WindowStyle = 7
    startupLink.Description = "Rasme Kasebi Bale background worker (current Windows user)"
    Err.Clear
    startupLink.Save
    If Err.Number <> 0 Then
        createError = Err.Number
        createDescription = Err.Description
        failureText = "Saving Startup shortcut failed; HRESULT=0x" & Right("00000000" & Hex(createError), 8) & "; " & createDescription
        Err.Clear
        Exit Function
    End If
    If fso.FileExists(shortcutPath) Then
        CreateStartupFallback = True
    Else
        failureText = "Startup shortcut save returned without creating the expected .lnk file."
    End If
    Err.Clear
End Function

Function ErrorDetails(errorNumber, errorDescription, errorSource)
    Dim codeText
    codeText = Right("00000000" & Hex(errorNumber), 8)
    ErrorDetails = "HRESULT=0x" & codeText
    If Len(Trim(CStr(errorSource))) > 0 Then ErrorDetails = ErrorDetails & "; source=" & CStr(errorSource)
    If Len(Trim(CStr(errorDescription))) > 0 Then
        ErrorDetails = ErrorDetails & "; description=" & CStr(errorDescription)
    Else
        ErrorDetails = ErrorDetails & "; description=(empty from Windows Script Host)"
    End If
End Function

workerExe = folderPath & "\RasmeKasebi_Bale_Background.exe"
If Not fso.FileExists(workerExe) And Not fso.FileExists(folderPath & "\run_bale_background.py") Then
    Fail "Neither the packaged Bale worker nor run_bale_background.py was found."
End If
If isDevTest And Not IsDevelopmentSourceBuild() Then
    Fail "Developer live-bot task is allowed only in a development source build."
End If

workerVersion = ReadWorkerVersion()
If isDevTest Then profilePath = fso.BuildPath(folderPath, "DEV_TEST_DATA_STAGE395")

If fso.FileExists(workerExe) And Not isDevTest Then
    ' Commercial installer ships a frozen worker beside the desktop executable.
    ' It runs without a separately installed Python interpreter.
    actionPath = workerExe
    actionArgs = "--worker-version " & Chr(34) & workerVersion & Chr(34)
Else
    ' Source/developer installs retain the interpreter-based fallback.
    pyExe = FindPython()
    If Len(pyExe) = 0 Then
        Fail "Python 3.8 or newer was not found for source-mode background worker."
    End If
    pywExe = fso.BuildPath(fso.GetParentFolderName(pyExe), "pythonw.exe")
    If fso.FileExists(pywExe) Then
        actionPath = pywExe
    Else
        actionPath = pyExe
    End If
    actionArgs = Chr(34) & folderPath & "\run_bale_background.py" & Chr(34)
    If isDevTest Then
        actionArgs = actionArgs & " --profile-dir " & Chr(34) & profilePath & Chr(34) & _
            " --developer-live-bots --worker-version " & Chr(34) & workerVersion & Chr(34)
    Else
        actionArgs = actionArgs & " --worker-version " & Chr(34) & workerVersion & Chr(34)
    End If
End If

Set network = CreateObject("WScript.Network")
userId = network.UserDomain & "\" & network.UserName
Set scheduler = CreateObject("Schedule.Service")
scheduler.Connect
If Err.Number <> 0 Then
    message = "Could not connect to Windows Task Scheduler: " & Err.Description
    Err.Clear
    Fail message
End If

Set rootFolder = scheduler.GetFolder("\")
' Keep a matching current-version task alive. This installer is called on every
' commercial app startup, so it must not restart a healthy worker each time.
Err.Clear
Set existingTask = Nothing
Set existingTask = rootFolder.GetTask(taskName)
If Err.Number = 0 And Not (existingTask Is Nothing) Then
    Err.Clear
    Set existingDefinition = existingTask.Definition
    If Err.Number = 0 Then
        Err.Clear
        Set existingAction = existingDefinition.Actions.Item(1)
        If Err.Number = 0 Then
            If LCase(Trim(CStr(existingAction.Path))) = LCase(Trim(CStr(actionPath))) _
               And LCase(Trim(CStr(existingAction.Arguments))) = LCase(Trim(CStr(actionArgs))) _
               And LCase(Trim(CStr(existingAction.WorkingDirectory))) = LCase(Trim(CStr(folderPath))) Then
                If existingTask.State = 4 Then
                    LogLine "Matching task already running; version=" & workerVersion & "; task=" & taskName
                    WScript.Echo "Persistent Bale background task is already running."
                    WScript.Quit 0
                Else
                    Err.Clear
                    Set runningTask = existingTask.Run(Null)
                    If Err.Number = 0 Then
                        LogLine "Matching task was idle and has been started; version=" & workerVersion & "; task=" & taskName
                        WScript.Echo "Persistent Bale background task started."
                        WScript.Quit 0
                    End If
                    Err.Clear
                End If
            End If
        End If
    End If
End If
Err.Clear
' Stop an older/mismatched worker before replacing its task definition.
shell.Run "schtasks.exe /End /TN " & Chr(34) & taskName & Chr(34) & " >nul 2>&1", 0, True
Err.Clear
Set taskDefinition = scheduler.NewTask(0)
If Err.Number <> 0 Then
    message = "Could not create a task definition: " & Err.Description
    Err.Clear
    Fail message
End If

taskDefinition.RegistrationInfo.Description = "Runs the persistent Rasme Kasebi Bale worker directly under Task Scheduler while this Windows user is signed in."
taskDefinition.RegistrationInfo.Author = "Almas Group"
taskDefinition.Settings.Enabled = True
taskDefinition.Settings.AllowDemandStart = True
taskDefinition.Settings.StartWhenAvailable = True
taskDefinition.Settings.Hidden = True
taskDefinition.Settings.MultipleInstances = TASK_INSTANCES_STOP_EXISTING
taskDefinition.Settings.ExecutionTimeLimit = "PT0S"
taskDefinition.Settings.RestartCount = 10
taskDefinition.Settings.RestartInterval = "PT1M"
taskDefinition.Principal.UserId = userId
taskDefinition.Principal.LogonType = TASK_LOGON_INTERACTIVE_TOKEN
taskDefinition.Principal.RunLevel = 0

Set trigger = taskDefinition.Triggers.Create(TASK_TRIGGER_LOGON)
trigger.UserId = userId
trigger.Enabled = True
Set action = taskDefinition.Actions.Create(TASK_ACTION_EXEC)
action.Path = actionPath
action.Arguments = actionArgs
action.WorkingDirectory = folderPath
If Err.Number <> 0 Then
    message = "Could not configure the task trigger or direct worker action: " & Err.Description
    Err.Clear
    Fail message
End If

Set registeredTask = rootFolder.RegisterTaskDefinition( _
    taskName, taskDefinition, TASK_CREATE_OR_UPDATE, userId, "", _
    TASK_LOGON_INTERACTIVE_TOKEN, "")
If Err.Number <> 0 Then
    regErrorNumber = Err.Number
    regErrorDescription = Err.Description
    regErrorSource = Err.Source
    Err.Clear
    message = "Windows could not register the scheduled task for user " & userId & "; " & _
              ErrorDetails(regErrorNumber, regErrorDescription, regErrorSource)
    LogLine "ERROR: " & message

    ' Standard users may be denied permission to register tasks in the root Task Scheduler folder.
    ' A per-user Startup shortcut is a safe fallback: it runs only in this user's signed-in session,
    ' requires no administrator credentials, and the worker's own profile lock prevents duplicates.
    If isDevTest Then
        startupShortcutName = "RasmeKasebi_Bale_Background_DEVTEST.lnk"
    Else
        startupShortcutName = "RasmeKasebi_Bale_Background.lnk"
    End If
    startupFolder = shell.SpecialFolders("Startup")
    startupShortcutPath = fso.BuildPath(startupFolder, startupShortcutName)
    fallbackErrorText = ""
    If CreateStartupFallback(startupShortcutPath, fallbackErrorText) Then
        fallbackCommand = Chr(34) & actionPath & Chr(34) & " " & actionArgs
        Err.Clear
        shell.Run fallbackCommand, 0, False
        If Err.Number <> 0 Then
            fallbackLaunchError = Err.Number
            fallbackErrorText = "Startup shortcut was installed, but immediate worker launch failed; " & _
                ErrorDetails(fallbackLaunchError, Err.Description, Err.Source)
            Err.Clear
            LogLine "ERROR: " & fallbackErrorText
            WScript.Echo "ERROR: " & fallbackErrorText
            WScript.Quit 1
        End If
        LogLine "WARNING: Task Scheduler registration failed (" & ErrorDetails(regErrorNumber, regErrorDescription, regErrorSource) & ")."
        LogLine "Startup fallback shortcut installed: " & startupShortcutPath
        LogLine "Immediate isolated worker launch requested; profile=" & profilePath & "; task=" & taskName
        WScript.Echo "Task Scheduler did not allow task registration for this user."
        WScript.Echo "Per-user Startup fallback was installed and the isolated worker launch was requested now."
        WScript.Echo "It will start again at the next Windows sign-in and can run while the desktop app is closed, as long as this user remains signed in."
        WScript.Echo "Startup shortcut: " & startupShortcutPath
        WScript.Echo "Check worker readiness with CHECK_BALE_BACKGROUND_DEVTEST.bat."
        WScript.Quit 0
    Else
        Fail message & "; Startup fallback also failed: " & fallbackErrorText
    End If
End If

Set runningTask = registeredTask.Run(Null)
If Err.Number <> 0 Then
    message = "Task was registered, but Windows could not start it immediately: " & Err.Description
    Err.Clear
    LogLine "WARNING: " & message
    WScript.Echo message
    WScript.Quit 2
End If

LogLine "Task registered and started directly for " & userId & "; interpreter=" & actionPath & "; folder=" & folderPath & "; task=" & taskName & "; version=" & workerVersion
LogLine "Task policy=STOP_EXISTING; worker restart is configured after failure."
If isDevTest Then
    LogLine "WARNING: explicit developer live-bot mode uses isolated profile " & profilePath & " and can send real messages through configured test bots."
    WScript.Echo "Developer live-bot test task installed for the isolated profile. Real messages may be sent by configured test bots."
Else
    WScript.Echo "Persistent Bale background task installed and started."
End If
WScript.Echo "Worker executable: " & actionPath
WScript.Echo "The task can run while the desktop window is closed and restarts after a crash."
WScript.Quit 0
