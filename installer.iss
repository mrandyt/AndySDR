; Inno Setup script – makes AndySDR-Setup.exe (Start menu + desktop shortcuts + uninstaller)
; the build passes the real version: ISCC /DAppVer=1.11.1 installer.iss
#ifndef AppVer
  #define AppVer "1.11.1"
#endif

[Setup]
AppId={{6C1E2A47-1D3B-4E7A-9C11-A4D5D0B2045A}
AppName=AndySDR
AppVersion={#AppVer}
AppPublisher=AndySDR
DefaultDirName={autopf}\AndySDR
DefaultGroupName=AndySDR
OutputBaseFilename=AndySDR-Setup
SetupIconFile=andysdr\web\andysdr.ico
UninstallDisplayIcon={app}\AndySDR.exe
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequiredOverridesAllowed=dialog
; silent self-update (AndySDR runs this installer itself): close the running program, then start it again
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: checkedonce
Name: "firewall"; Description: "Allow other PCs on my network to use AndySDR (Windows Firewall rule, private networks)"; Flags: checkedonce

; 28 Dec 2026: Intel's maths library (MKL) and what came with it left the program in 2.3.52, but Setup only adds and overwrites,
; so an update kept about 640 MB of old files.  These are deleted before the new files are copied: program libraries only.
[InstallDelete]
Type: files; Name: "{app}\_internal\mkl_*.dll"
Type: files; Name: "{app}\_internal\icu*.dll"
Type: files; Name: "{app}\_internal\tbb*.dll"
Type: files; Name: "{app}\_internal\tcm.dll"
Type: files; Name: "{app}\_internal\hwloc*.dll"
Type: files; Name: "{app}\_internal\libomp.dll"
Type: files; Name: "{app}\_internal\libiomp5md.dll"
Type: files; Name: "{app}\_internal\soapy\bin\tbb*.dll"
Type: files; Name: "{app}\_internal\soapy\bin\tcm.dll"
Type: files; Name: "{app}\_internal\soapy\bin\hwloc*.dll"
Type: files; Name: "{app}\_internal\soapy\bin\libomp.dll"
Type: files; Name: "{app}\_internal\soapy\bin\libiomp5md.dll"

[Files]
Source: "dist\AndySDR\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
; Microsoft Visual C++ runtime (needed by SatDump) - installed silently if it is missing
Source: "redist\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall skipifsourcedoesntexist

[Dirs]
Name: "{app}\decoders"; Permissions: users-modify

[Icons]
Name: "{group}\AndySDR"; Filename: "{app}\AndySDR.exe"
Name: "{group}\AndySDR (server only)"; Filename: "{app}\AndySDR.exe"; Parameters: "--server"
Name: "{group}\AndySDR (connect to another PC)"; Filename: "{app}\AndySDR.exe"; Parameters: "--connect"
Name: "{group}\Decoders folder"; Filename: "{app}\decoders"
Name: "{autodesktop}\AndySDR"; Filename: "{app}\AndySDR.exe"; Tasks: desktopicon

[Run]
Filename: "{tmp}\vc_redist.x64.exe"; Parameters: "/install /quiet /norestart"; StatusMsg: "Installing Visual C++ runtime for the decoders..."; Flags: waituntilterminated skipifdoesntexist
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""AndySDR"" dir=in action=allow program=""{app}\AndySDR.exe"" profile=private"; Flags: runhidden; Tasks: firewall
; Tailscale (phone away from home): its network can count as "public", so allow AndySDR from Tailscale addresses only (100.64.0.0/10)
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""AndySDR (Tailscale)"""; Flags: runhidden; Tasks: firewall
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""AndySDR (Tailscale)"" dir=in action=allow program=""{app}\AndySDR.exe"" profile=any remoteip=100.64.0.0/10"; Flags: runhidden; Tasks: firewall
; runasoriginaluser: the installer is elevated to write to Program Files, but AndySDR itself must start with the normal
; user's rights - an elevated copy ignores clicks and keys from other normal-rights programs (Windows UIPI) and runs the
; whole radio app as administrator for no reason.
Filename: "{app}\AndySDR.exe"; Description: "Start AndySDR now"; Flags: nowait postinstall skipifsilent runasoriginaluser
; after an in-app update ( /RELAUNCH=1 ) start AndySDR again, with --server / --browser if it was started that way
Filename: "{app}\AndySDR.exe"; Parameters: "{param:LAUNCHARGS|}"; Flags: nowait runasoriginaluser; Check: RelaunchAfterUpdate

; updates from inside AndySDR run through this task, so Windows does not ask "allow changes?" every time.
; Only created when it is not there yet: re-creating it while it is running this very update would stop it half-way
Filename: "schtasks"; Parameters: "/create /f /tn ""AndySDR Update"" /tr ""\""{app}\AndySDR.exe\"" --apply-update"" /sc once /st 00:00 /sd 01/01/2020 /rl highest"; Flags: runhidden; Check: UpdateTaskMissing
; 14 Dec 2026: over Remote Desktop the task above can't start AndySDR.exe (0xC0000142 - it runs on the desktop). This one
; runs in the background whether or not anyone is logged on (S4U: no password stored, local rights only), so it works
; over Remote Desktop too; AndySDR prefers it. It never starts AndySDR itself - the update watchdog on the desktop does.
; 15 Dec: made with PowerShell, not "schtasks /ru /np" - on this PC schtasks asked for the password, unseen in a hidden
; window, and Setup waited for it for hours. -NonInteractive: PowerShell never waits for an answer.
Filename: "powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command ""$a = New-ScheduledTaskAction -Execute '{app}\AndySDR.exe' -Argument '--apply-update'; $p = New-ScheduledTaskPrincipal -UserId ($env:USERDOMAIN + '\' + $env:USERNAME) -LogonType S4U -RunLevel Highest; $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries; Register-ScheduledTask -TaskName 'AndySDR Updater' -Action $a -Principal $p -Settings $s -Force | Out-Null"""; Flags: runhidden; Check: UpdaterTaskMissing
; 20 Dec 2026: restarts one RTL-SDR / SDRplay dongle's USB in software (a frozen Nooelec tuner needs it; Windows wants
; administrator rights), so it can be done from another PC or automatically before a satellite pass. Same S4U task style
; as the updater. The task only touches Realtek 0BDA / SDRplay 1DF7 USB devices and only by a plain serial.
Filename: "powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command ""$a = New-ScheduledTaskAction -Execute '{app}\AndySDR.exe' -Argument '--reset-usb'; $p = New-ScheduledTaskPrincipal -UserId ($env:USERDOMAIN + '\' + $env:USERNAME) -LogonType S4U -RunLevel Highest; $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 3); Register-ScheduledTask -TaskName 'AndySDR Dongle Reset' -Action $a -Principal $p -Settings $s -Force | Out-Null"""; Flags: runhidden; Check: ResetTaskMissing

[UninstallRun]
Filename: "schtasks"; Parameters: "/delete /f /tn ""AndySDR Update"""; Flags: runhidden; RunOnceId: "task"
Filename: "schtasks"; Parameters: "/delete /f /tn ""AndySDR Updater"""; Flags: runhidden; RunOnceId: "task2"
Filename: "schtasks"; Parameters: "/delete /f /tn ""AndySDR Dongle Reset"""; Flags: runhidden; RunOnceId: "task3"
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""AndySDR"""; Flags: runhidden; RunOnceId: "fw"
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""AndySDR (Tailscale)"""; Flags: runhidden; RunOnceId: "fwts"

[Code]
function UpdateTaskMissing: Boolean;
var
  Code: Integer;
begin
  Result := not (Exec(ExpandConstant('{sys}\schtasks.exe'), '/query /tn "AndySDR Update"', '', SW_HIDE,
                      ewWaitUntilTerminated, Code) and (Code = 0));
end;

function UpdaterTaskMissing: Boolean;
var
  Code: Integer;
begin
  Result := not (Exec(ExpandConstant('{sys}\schtasks.exe'), '/query /tn "AndySDR Updater"', '', SW_HIDE,
                      ewWaitUntilTerminated, Code) and (Code = 0));
end;

function ResetTaskMissing: Boolean;
var
  Code: Integer;
begin
  Result := not (Exec(ExpandConstant('{sys}\schtasks.exe'), '/query /tn "AndySDR Dongle Reset"', '', SW_HIDE,
                      ewWaitUntilTerminated, Code) and (Code = 0));
end;

function RelaunchAfterUpdate: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;
