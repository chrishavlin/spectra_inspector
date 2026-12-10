<#
.SYNOPSIS
Reports which processes listen on the ports start_uv_local.bat uses (8000 for
the backend, 8050 for the frontend). Called by start_uv_local.bat and
stop_uv_local.bat; exits 0 when both ports are free and 1 otherwise.

.PARAMETER Purpose
start: called before anything is launched. A taken port is reported as the
reason for not starting, and the message is also appended to -LogFile, since a
copy started by the scheduled task has no visible console.
stop: called after the services were killed. Waits a few seconds for the ports
to be released before reporting what still listens.
#>
param(
    [ValidateSet('start', 'stop')][string]$Purpose = 'stop',
    [string]$LogFile
)

$ports = 8000, 8050

function Get-Listeners {
    foreach ($port in $ports) {
        $owners = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty OwningProcess -Unique
        foreach ($owner in $owners) {
            $proc = Get-Process -Id $owner -ErrorAction SilentlyContinue
            if ($proc) {
                '  port {0}: {1}.exe, PID {2}, session {3}' -f $port, $proc.ProcessName, $owner, $proc.SessionId
            } else {
                '  port {0}: PID {1}, process details unavailable' -f $port, $owner
            }
        }
    }
}

$listeners = @(Get-Listeners)
if ($Purpose -eq 'stop') {
    for ($attempt = 0; $listeners.Count -gt 0 -and $attempt -lt 5; $attempt++) {
        Start-Sleep -Seconds 1
        $listeners = @(Get-Listeners)
    }
}

if ($listeners.Count -eq 0) {
    if ($Purpose -eq 'stop') { Write-Output 'Ports 8000 and 8050 are free.' }
    exit 0
}

if ($Purpose -eq 'start') {
    $message = @('Not starting spectra_inspector: port 8000 or 8050 is already in use.') + $listeners + @(
        '  wslrelay.exe or com.docker.backend.exe means a docker container holds the port.',
        '  A python.exe or uv.exe is probably another native copy: stop it with stop_uv_local.bat,',
        '  from an administrator prompt if the scheduled task started it.'
    )
} else {
    $message = @('Still listening:') + $listeners + @(
        '  wslrelay.exe or com.docker.backend.exe means a docker container holds the port.',
        '  A copy started by the scheduled task, session 0, is only stopped from an administrator prompt.'
    )
}

$message | Write-Output
if ($LogFile) {
    $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    Add-Content -Path $LogFile -Value (@("[$stamp] start_uv_local.bat") + $message)
}
exit 1
