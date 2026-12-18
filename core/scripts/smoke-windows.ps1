[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$WheelPath,
    [Parameter(Mandatory = $true)][string]$Wheelhouse,
    [switch]$KeepWorkspace
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$wheel = (Resolve-Path -LiteralPath $WheelPath).Path
if ([IO.Path]::GetFileName($wheel) -notmatch '^pulsecli-1\.4\.0rc1-py3-none-any\.whl$') {
    throw "Expected the PulseCLI 1.4.0rc1 wheel."
}
$helper = Join-Path $PSScriptRoot 'smoke_support.py'
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
$workspace = Join-Path ([IO.Path]::GetTempPath()) ('M05 Ω ' + [guid]::NewGuid().ToString('N'))
$arguments = @('-B', '-X', 'utf8', $helper, 'windows', $wheel, $workspace)
if ($Wheelhouse) { $arguments += (Resolve-Path -LiteralPath $Wheelhouse).Path }
$originalEnvironment = @{}
foreach ($key in @('PYTHONPATH', 'PYTHONHOME', 'PYTHONUTF8', 'PULSECLI_DB', 'PYTHONOPTIMIZE')) {
    $originalEnvironment[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
}
$oldEncoding = [Console]::OutputEncoding
New-Item -ItemType Directory -Path $workspace | Out-Null
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $env:PYTHONPATH = $null
    $env:PYTHONHOME = $null
    $env:PYTHONOPTIMIZE = $null
    $env:PYTHONUTF8 = '1'
    $env:PULSECLI_DB = Join-Path $workspace 'College Ω records.db'
    Write-Output "Windows $([Environment]::OSVersion.VersionString) PowerShell $($PSVersionTable.PSVersion)"
    Write-Output "Interpreter $python"
    foreach ($file in @($wheel, $PSCommandPath, $helper)) {
        Write-Output "SHA256 $((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash)  $file"
    }
    # Expected CLI failures are checked inside the bounded subprocess runner.
    & $python @arguments
    if ($LASTEXITCODE -ne 0) { throw "Windows smoke failed with exit $LASTEXITCODE." }
}
finally {
    foreach ($key in $originalEnvironment.Keys) {
        if ($null -eq $originalEnvironment[$key]) {
            # PowerShell 7.5+ distinguishes absent variables from empty strings.
            Remove-Item -LiteralPath "Env:$key" -ErrorAction SilentlyContinue
        }
        else {
            [Environment]::SetEnvironmentVariable($key, $originalEnvironment[$key], 'Process')
        }
    }
    [Console]::OutputEncoding = $oldEncoding
    if ($KeepWorkspace) { Write-Output "Smoke workspace retained: $workspace" }
    else {
        Remove-Item -LiteralPath $workspace -Recurse -Force
        Write-Output "Removed temporary workspace $workspace"
    }
}
Write-Output 'PULSE-M05 native Windows smoke: PASS'
