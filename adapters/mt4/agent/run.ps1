param(
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$Config
)
$ErrorActionPreference='Stop'
$configPath=(Resolve-Path -LiteralPath $Config).Path
$privateDirectory=Split-Path $configPath -Parent
$projectRoot=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$requiredPythonVersion='3.13.17'
# Keep every account on the reviewed runtime. Python 3.12 produced recurring
# Windows libssl access violations on the live terminal.
$pythonVersionOutput=& $Python -c 'import platform; print(platform.python_version())' 2>$null
if($LASTEXITCODE -ne 0) { throw 'Unable to read the bridge Python version' }
$pythonVersion=(($pythonVersionOutput -join "`n").Trim())
if($pythonVersion -ne $requiredPythonVersion) {
    throw "Bridge requires Python $requiredPythonVersion; found $pythonVersion"
}
# Direct OS redirection matters: PowerShell 5.1 can turn a Python stderr warning
# into NativeCommandError under ErrorActionPreference=Stop and terminate recovery.
$process=Start-Process -FilePath $Python -ArgumentList @(
    '-u','-m','adapters.mt4.agent.agent','--config',('"'+$configPath+'"')
) -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -Wait `
  -RedirectStandardOutput (Join-Path $privateDirectory 'agent.stdout.log') `
  -RedirectStandardError (Join-Path $privateDirectory 'agent.stderr.log')
exit $process.ExitCode
