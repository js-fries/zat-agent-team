param([Parameter(Mandatory)][ValidatePattern('^[a-z0-9_-]+$')][string]$ProfileName)
$ErrorActionPreference='Stop'
$folder=Join-Path $HOME ".claude/zat-auto/$ProfileName"
if (!(Test-Path "$folder/state.json")) {throw "Seed profile first"}
$exe=(Get-Command pythonw.exe -CommandType Application | Select-Object -First 1).Source
$cli=(Resolve-Path "$PSScriptRoot/../zat/zat.py").Path
$name="ZAT-Auto-$ProfileName"
$action=New-ScheduledTaskAction -Execute $exe -Argument "-X utf8 ""$cli"" auto $ProfileName tick" -WorkingDirectory $folder
$trigger=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(10) -RepetitionInterval (New-TimeSpan -Minutes 10)
$settings=New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 6)
$user=[Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $principal -ErrorAction Stop
