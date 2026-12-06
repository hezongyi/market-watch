param(
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$Config
)
$ErrorActionPreference='Stop'
$configPath=(Resolve-Path -LiteralPath $Config).Path
$privateDirectory=Split-Path $configPath -Parent
$projectRoot=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
# Direct OS redirection matters: PowerShell 5.1 can turn a Python stderr warning
# into NativeCommandError under ErrorActionPreference=Stop and terminate recovery.
$process=Start-Process -FilePath $Python -ArgumentList @(
    '-u','-m','adapters.mt4.agent.agent','--config',('"'+$configPath+'"')
) -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -Wait `
  -RedirectStandardOutput (Join-Path $privateDirectory 'agent.stdout.log') `
  -RedirectStandardError (Join-Path $privateDirectory 'agent.stderr.log')
exit $process.ExitCode
