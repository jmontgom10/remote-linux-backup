# Describe by default. Creating the fixture is always an explicit action.
[CmdletBinding(DefaultParameterSetName='Describe')]
param(
    [Parameter(ParameterSetName='Create', Mandatory)][switch]$Create,
    [Parameter(ParameterSetName='Validate', Mandatory)][switch]$Validate,
    [Parameter(ParameterSetName='Describe')][switch]$Describe
)
$ErrorActionPreference = 'Stop'
$action = if ($Create) { 'create' } elseif ($Validate) { 'validate' } else { 'describe' }
& python.exe -I -B (Join-Path $PSScriptRoot 'benchtools\dataset.py') $action
if ($LASTEXITCODE -ne 0) { throw "Benchmark dataset $action failed" }
