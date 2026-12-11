param(
    [Parameter(Mandatory=$true)][ValidateSet('Start','Stop','Restart','Status','Diagnose')][string]$Action,
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$Config,
    [Parameter(Mandatory=$true)][string]$InstallationRoot,
    [Parameter(Mandatory=$true)][string]$TaskName
)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $InstallationRoot).Path.TrimEnd('\')+'\'
$configPath=(Resolve-Path -LiteralPath $Config).Path
$pythonPath=(Resolve-Path -LiteralPath $Python).Path
if(!$configPath.StartsWith($root,[StringComparison]::OrdinalIgnoreCase) -or
   !$pythonPath.StartsWith($root,[StringComparison]::OrdinalIgnoreCase)) {
    throw 'Python and private config must belong to the separate installation'
}
$binding=Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
if($binding.identity.environment -notin @('demo','live') -or $binding.identity.currency -notin @('USD','CHF')) {
    throw 'Only the exact USD/CHF MT4 binding is supported'
}
$modulePattern='(?:^|\s)-m\s+adapters\.mt4\.agent\.agent(?:\s|$)'
$configPattern='(?:^|\s)--config\s+(?:"'+[regex]::Escape($configPath)+'"|'+[regex]::Escape($configPath)+')(?:\s|$)'
function Get-BridgeProcesses {
    @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -eq 'python.exe' -and $_.ExecutablePath -and
        $_.ExecutablePath.StartsWith($root,[StringComparison]::OrdinalIgnoreCase) -and
        $_.CommandLine -match $modulePattern -and $_.CommandLine -match $configPattern
    })
}
function Get-BridgeTask {
    $tasks=@(Get-ScheduledTask -TaskName $TaskName)
    if($tasks.Count -ne 1 -or $tasks[0].TaskName -ne $TaskName) { throw 'Expected one exact bridge task' }
    $task=$tasks[0]
    # Refuse a mistyped task name before stopping or starting someone else's task.
    $actions=@($task.Actions)
    $launcher=Join-Path $PSScriptRoot 'run.ps1'
    $shell=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $pattern='^-NoProfile(?:\s+-NonInteractive)?(?:\s+-WindowStyle\s+Hidden)?\s+-ExecutionPolicy\s+Bypass'+
        '\s+-File\s+(?:"'+[regex]::Escape($launcher)+'"|'+[regex]::Escape($launcher)+')'+
        '\s+-Python\s+(?:"'+[regex]::Escape($pythonPath)+'"|'+[regex]::Escape($pythonPath)+')'+
        '\s+-Config\s+(?:"'+[regex]::Escape($configPath)+'"|'+[regex]::Escape($configPath)+')\s*$'
    if($actions.Count -ne 1 -or ($actions[0].Execute -ne 'powershell.exe' -and $actions[0].Execute -ne $shell) -or
       $actions[0].Arguments -notmatch $pattern) {
        throw 'Task action does not identify this launcher and private config'
    }
    return $task
}
$task=Get-BridgeTask
if($Action -in @('Stop','Restart')) {
    Stop-ScheduledTask -TaskName $TaskName
    # Stop the venv redirector first to prevent it outliving the task, then its
    # exact module/config-matched interpreter. OS releases locks; journals stay.
    $old=@(Get-BridgeProcesses)
    foreach($item in $old) { Stop-Process -Id $item.ProcessId -Force -ErrorAction SilentlyContinue }
    $deadline=(Get-Date).AddSeconds(10)
    while(@(Get-BridgeProcesses).Count -gt 0 -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 200 }
    if(@(Get-BridgeProcesses).Count -gt 0) { throw 'Bridge did not stop; preserve journals and investigate' }
}
if($Action -in @('Start','Restart')) {
    $running=@(Get-BridgeProcesses)
    if($running.Count -gt 0 -and (Get-BridgeTask).State -ne 'Running') {
        throw 'Bridge Python is outside its task; use Restart to recover ownership'
    }
    if($running.Count -eq 0) {
        if((Get-BridgeTask).State -eq 'Running') { throw 'Task is running without a bridge; use Restart' }
        Start-ScheduledTask -TaskName $TaskName
        $deadline=(Get-Date).AddSeconds(10)
        while(@(Get-BridgeProcesses).Count -eq 0 -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 200 }
    }
    if(@(Get-BridgeProcesses).Count -eq 0) { throw 'Bridge failed to start; run Diagnose' }
}
$task=Get-BridgeTask
$processes=@(Get-BridgeProcesses)
$pids=@($processes | ForEach-Object {$_.ProcessId})
$executors=@($processes | Where-Object {$_.ParentProcessId -notin $pids}).Count
if($executors -gt 1) { throw 'Multiple independent bridge executors; do not start another' }
$report=[ordered]@{taskState=[string]$task.State;executors=$executors;pythonProcesses=$processes.Count;
    automaticTriggers=@($task.Triggers | Where-Object {$null -ne $_}).Count}
if($Action -eq 'Diagnose') {
    $projectRoot=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
    Push-Location $projectRoot
    try {
        $local=& $pythonPath -m adapters.mt4.agent.diagnostics --config $configPath
        if($LASTEXITCODE -ne 0) { throw 'Local diagnostics failed' }
        $report.local=($local | ConvertFrom-Json)
    } finally { Pop-Location }
}
$report | ConvertTo-Json -Depth 8
