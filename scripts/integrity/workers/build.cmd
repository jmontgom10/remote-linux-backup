@echo off
rem Build on Windows under the standard .NET Framework without PowerShell.
cd /d "%~dp0"
if errorlevel 1 exit /b 1
"%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /optimize+ /r:System.Web.Extensions.dll /out:BackupHash.exe BackupHash.cs
exit /b %errorlevel%
