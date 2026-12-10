<#
.SYNOPSIS
Stops the services start_uv_local.bat launched from this checkout, in any
session. Called by stop_uv_local.bat, which only runs it from an elevated
prompt: without elevation Win32_Process hides the command line of another
session's processes, so a copy started by the scheduled task (session 0) is
silently not matched.

start_uv_local.bat launches each service as `cmd /c uv run ... > "<repo>\logs\<name>.log"`,
so the cmd.exe processes to stop are the ones whose command line holds
"uv run" and this checkout's logs\ directory. Matching on the path rather than
on "spectra_inspector" leaves other checkouts and editors alone. Each match is
killed with its whole tree (uv -> python -> uvicorn workers). Exits 1 if any
match could not be stopped.

.PARAMETER RepoRoot
The repository root. Pass it as "%~dp0." from a .bat: a trailing backslash
before the closing quote would escape the quote.
#>
param(
    [Parameter(Mandatory)][string]$RepoRoot
)

$root = [IO.Path]::GetFullPath($RepoRoot)
$logDir = Join-Path $root 'logs'
$needle = $logDir + '\'

try {
    $targets = @(Get-CimInstance Win32_Process -Filter "Name = 'cmd.exe'" -ErrorAction Stop |
        Where-Object {
            $_.CommandLine -and
            $_.CommandLine.Contains('uv run') -and
            $_.CommandLine.IndexOf($needle, [StringComparison]::OrdinalIgnoreCase) -ge 0
        })
} catch {
    Write-Output "Could not list processes: $_"
    exit 1
}

if ($targets.Count -eq 0) {
    Write-Output "No copies started from $root are still running."
    exit 0
}

$failed = 0
foreach ($target in $targets) {
    $output = (& taskkill /f /t /pid $target.ProcessId 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -eq 0) {
        Write-Output ('Stopped PID {0}, session {1}, and its child processes.' -f $target.ProcessId, $target.SessionId)
    } else {
        Write-Output ('Could not stop PID {0}, session {1}: {2}' -f $target.ProcessId, $target.SessionId, $output)
        $failed++
    }
}
if ($failed -gt 0) { exit 1 }
exit 0
