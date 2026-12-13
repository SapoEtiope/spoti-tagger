Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = baseDir & "\.venv\Scripts\pythonw.exe"
appPy = baseDir & "\app.py"
shell.CurrentDirectory = baseDir
shell.Run """" & pythonw & """ """ & appPy & """", 0, False
