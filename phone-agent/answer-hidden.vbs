' Starts the phone agent's answer daemon with no window (for the Startup folder).
Set sh = CreateObject("WScript.Shell")
here = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
sh.Run "cmd /c """ & here & "\answer-bg.cmd""", 0, False
