# Deploying spectra_inspector

How to run the stack on a server with `./start_docker.sh prod`: the two app
containers behind a [Caddy](https://caddyserver.com) reverse proxy that
terminates TLS with a Let's Encrypt certificate and restricts access. For
development, and for the `.env` files both modes need, see the
[README](README.md). On Windows, running natively with uv is much faster: see
[Tips for a Windows deployment](#tips-for-a-windows-deployment).

## What `prod` runs

`prod` layers `compose.prod.yaml` on `compose.yaml` and starts the stack
detached:

- The only host endpoints are ports 80 and 443 of the `caddy` service. Neither
  app container publishes a port: caddy forwards to the frontend as
  `frontend:8050` over the compose network, and the frontend reaches the backend
  the same way. Caddy applies no response timeout and no request body limit,
  which the frontend needs (backend operations may run for two minutes and Dash
  callbacks upload the figure state).
- The frontend is served by gunicorn (`SPECTRA_INSPECTOR_N_FRONTEND_WORKERS`
  worker processes, four threads each) rather than the flask development server
  that `serve.py` and the development overlay use. Set
  `SPECTRA_INSPECTOR_N_FASTAPI_WORKERS` in the backend `.env` to run more than
  one uvicorn worker.
- Both app containers run as the image's non-root user, so the data root must be
  world-readable (`chmod -R a+rX` on the host directory; `rsync -a` from a
  laptop preserves whatever restrictive modes the source had). It is mounted
  read-only.
- Every service restarts on failure and after a host reboot
  (`restart: unless-stopped`; the docker daemon must itself be enabled at boot,
  `systemctl is-enabled docker`), and caps its json log files at three times 10
  MB.
- The backend has a health check against `/info`; the frontend waits for it. The
  startup scan of the data root counts against a two minute grace period.

## Prerequisites

- A host with docker and the compose plugin, and a user in the `docker` group.
- A DNS name for the host that resolves to its public address, with ports 80 and
  443 reachable from the internet. Let's Encrypt validates from several
  locations, so a campus firewall that only admits campus traffic blocks
  issuance and renewal both.
- The data tree on the host, readable by everyone (see above). Its path must
  exist before the first `up`, otherwise docker creates an empty root-owned
  directory there and the backend reports no datasets.
- Both `.env` files (README, "Initialize configuration"). The two that matter
  for deployment are in `packages/spectra_inspector_server/.env`:
  `SPECTRA_INSPECTOR_HOST_DATA_ROOT` is the tree's path on the host and
  `SPECTRA_INSPECTOR_DATA_ROOT` where it appears inside the container. The
  frontend `.env` can stay as the template: compose overrides the server host
  and write dir inside the container.

## Running compose by hand

`start_docker.sh` and `stop_docker.sh` pass both `.env` files and both compose
files to `docker compose`, and so does `compose.sh prod`, which takes any
compose command. A bare `docker compose` lacks the `.env` files that supply the
`${...}` values in `compose.yaml` and stops with
`required variable SPECTRA_INSPECTOR_HOST_DATA_ROOT is missing a value`. The
rest of this document uses the wrapper:

```sh
./compose.sh prod ps            # state of the three services
./compose.sh prod logs -f caddy # or fastapi, frontend, or nothing for all three
```

## The Caddyfile

`proxy/Caddyfile` is untracked and holds everything deployment-specific:

```sh
cp proxy/Caddyfile.example proxy/Caddyfile
```

The template has three numbered spots to edit: the e-mail address Let's Encrypt
sends expiry warnings to, the site's host name, and access control. Access
control is two layers, each removable on its own:

- An allowlist of client address ranges; everything else gets `403`. Ask IT for
  the authoritative ranges for your institution and its VPN.
- HTTP basic auth, one `user hash` line per account. The template ships with the
  hash of `change-me`; replace it before going live:
  ```sh
  docker run --rm -it caddy:2-alpine caddy hash-password
  ```
  It prompts for the password (hence `-it`) and prints the hash.

An `X-Robots-Tag: noindex` header and a deny-all `robots.txt` are served
regardless. Check the file after editing:

```sh
docker run --rm -v ./proxy/Caddyfile:/etc/caddy/Caddyfile:ro caddy:2-alpine \
    caddy validate --config /etc/caddy/Caddyfile
```

## First start and the certificate

Caddy obtains the Let's Encrypt certificate for the host name on first start and
renews it on its own. Let's Encrypt allows 5 certificates per week for the same
name, so do the first start against the staging CA, which issues certificates
browsers do not trust but has generous limits:

1. In `proxy/Caddyfile`, uncomment the `acme_ca` staging line. The basic auth
   placeholder can stay for this test.
2. `./start_docker.sh prod`, then `./compose.sh prod logs -f caddy`. Within a
   minute you want `certificate obtained successfully` with the staging issuer.
   Repeated `challenge failed` errors mean DNS or port reachability.
3. Open the site, click through the untrusted-issuer warning, log in as
   `spectra` / `change-me`, and check that data loads.
4. Set the real basic auth line, comment the `acme_ca` line out again, validate,
   then remove the staging certificate and restart. The certificate lives in the
   `caddy_data` volume, which `stop_docker.sh` deliberately leaves in place, so
   it has to go by hand:
   ```sh
   ./stop_docker.sh prod
   docker volume ls | grep caddy          # spectra_inspector_caddy_data
   docker volume rm spectra_inspector_caddy_data
   ./start_docker.sh prod
   ./compose.sh prod logs -f caddy        # issuer now acme-v02, not staging
   ```

That last start is the one issuance that counts against the weekly limit.

## Updating a running deployment

Nothing below re-issues the certificate. It is only re-issued when the
`caddy_data` volume is removed, the host name in the Caddyfile changes, or the
renewal window arrives (Caddy handles that one).

**New code.** Fetch, check out what you want to run, and start. No stop step:
`start_docker.sh` runs `compose up --build --detach`, which rebuilds the two app
images and recreates only the containers whose image or configuration changed.
Caddy keeps running throughout, so the site answers the whole time, with a
minute or two of `502` while the backend passes its health check and the
frontend comes up behind it.

```sh
git fetch --tags
git checkout v0.1.0        # a release tag, or `main` and `git pull`
python3 scripts/check_env.py --mode docker
./start_docker.sh prod
./compose.sh prod ps
```

Pinning to a tag rather than `main` means a later merge does not change what the
next `git pull` deploys, and rolling back is the same three commands with the
previous tag. The untracked `.env` files and `proxy/Caddyfile` survive the
checkout.

**A `.env` change.** The files are handed to the containers at start, not baked
into the images, so re-run `./start_docker.sh prod`; compose sees the changed
environment and recreates the affected container. Changing
`SPECTRA_INSPECTOR_HOST_DATA_ROOT` moves the bind mount, so the new path must
exist and be readable first.

**A Caddyfile change** (accounts, allowlist):

```sh
docker run --rm -v ./proxy/Caddyfile:/etc/caddy/Caddyfile:ro caddy:2-alpine \
    caddy validate --config /etc/caddy/Caddyfile
./compose.sh prod restart caddy
```

**More data.** Copy into the data root on the host, `chmod -R a+rX` it, then
restart the backend so it rescans: `./compose.sh prod restart fastapi`.

**Stopping.** `./stop_docker.sh prod` removes the containers and keeps the
images, the data directory, the derived data and the caddy volumes. The host
reboot case needs nothing: every service has `restart: unless-stopped`.

## Cutting a release

Releases are tagged by hand; nothing runs on tags in CI and there is no
changelog file. The version is set in two places, with no `__version__` in
either package:

```sh
# on a branch: bump `version` in both pyproject.toml files, then refresh the lockfiles
cd packages/spectra_inspector        && uv sync && uv lock --check
cd ../spectra_inspector_server      && uv sync && uv lock --check
```

Open a PR with that commit. Once it is merged, tag the merge commit and create
the GitHub release from it:

```sh
git fetch origin main
git tag vX.Y.Z origin/main
git push origin vX.Y.Z
```

You can then create a release from the github interface with that tag, or with
`gh`:

```sh
gh release create vX.Y.Z --generate-notes
```

Deployments pin to these tags, so a release is the unit of "what runs in
`prod`"; update the tag in the deploy example above if it has fallen behind.

## Derived data

Set `SPECTRA_INSPECTOR_DERIVED_DATA_DIR` in the backend `.env` to an absolute
host path and the backend serves full-extent images and spectra from there, one
`.npz` per entry in a tree mirroring the data root; compose mounts it at the
same path inside the container. Subset selections never touch it, a changed
`.spd` is a miss, and nothing is ever deleted. Budget about 50 MB per map. The
entries can be rebuilt, but the UI is only quick while they exist, so treat the
directory as part of the deployment rather than as a cache.

The directory must exist before the first `up` and be readable by uid 999. Keep
it outside the data root. The backend never writes to it unless
`SPECTRA_INSPECTOR_DERIVED_WRITE_ON_MISS=true`, in which case it must also be
writable by uid 999 (`chown -R 999 <derived_data_dir>`).

To fill it ahead of time (safe against a live backend, skips up-to-date
entries), run the script from the server package. With no arguments it reads the
data root, derived data directory and mixed-basenames setting from the backend
`.env`:

```sh
cd packages/spectra_inspector_server
uv run python ../../scripts/precompute_derived_data.py
```

It can also take the two paths explicitly (`DATA_ROOT DERIVED_DIR`) to run on a
laptop against a copy of the data, with the derived data copied alongside; pass
`--allow-mixed-basenames` there to match the backend `.env`. Both copies must
use `rsync -a` so the mtimes match.

`scripts/build_spectral_pyramids.py` takes the same arguments and builds each
map's spectral block pyramid (about 2% of the cube's size at the default block
sizes) in the same directory, which makes box and polygon spectra cheap. It is
likewise safe against a live backend and skips up-to-date pyramids.

`--workers N` processes N filesets at once. Leave it at the default of 1 when
the data sits on spinning disks, where parallel readers only add seeks; on an
SSD a handful of workers is a near-linear speedup.

`--overwrite` empties the directory before filling it, so every entry is
recomputed. Do not run it against a live backend: requests in the meantime
compute everything from the cubes. It keeps the directory itself and its
ownership, and refuses a directory that is, contains or sits inside the data
root.

## Tips for a Windows deployment

The docker stack runs on Windows under Docker Desktop, but it is much slower
there than running the app natively with uv. On a Windows PC, run it natively
through `start_uv_local.bat` and `stop_uv_local.bat`; see
[Start both in the background (Windows)](README.md#start-both-in-the-background-windows)
for what the scripts do. The tips below are for a PC, such as a lab instrument
PC in desktop mode, where the app should come back on its own after a reboot.
The examples use `C:\path\to\spectra_inspector` for the checkout and
`DOMAIN\user` for the account that runs the app.

### Choosing how it starts

- **Someone logs in after every reboot:** put a shortcut to `start_uv_local.bat`
  in the Startup folder (Win + R, `shell:startup`). The app then runs in that
  user's session, exactly as if started by hand.
- **Nobody logs in, for example after a Windows Update reboot:** register an
  at-startup scheduled task, as below. The Startup folder and an at-logon task
  do not help here.
- **Auto-restart on a crash, or `net start` / `net stop`:** register the backend
  and frontend as two Windows services with a service wrapper such as
  [NSSM](https://nssm.cc/). Not covered here.

### Registering the start-at-boot task

From an administrator PowerShell:

```powershell
$repo      = "C:\path\to\spectra_inspector"
$action    = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$repo\start_uv_local.bat`"" -WorkingDirectory $repo
$trigger   = New-ScheduledTaskTrigger -AtStartup
$trigger.Delay = "PT1M"
$principal = New-ScheduledTaskPrincipal -UserId "DOMAIN\user" -LogonType S4U -RunLevel Limited
$settings  = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "Spectra Inspector" -Action $action -Trigger $trigger -Principal $principal -Settings $settings
```

- `S4U` runs the task as that account without storing its password, so it works
  for a single sign-on account with no known Windows password. Its catch is that
  the task gets no network credentials: keep the data root on a local disk. A
  data root on a network share needs a task with a stored password instead, and
  a UNC path (`\\server\share\...`), because mapped drive letters do not exist
  in the task's session.
- `schtasks /create ... /ru DOMAIN\user /np` is meant to do the same, but asked
  for a password anyway with a domain account; `Register-ScheduledTask` did not.
- The task runs as the same account that installed the app, so it shares its uv
  install (`%USERPROFILE%\.local\bin`, which the script adds to `PATH`), uv
  cache and `.venv`s.
- The backend starts with one worker. For more, put the count after the script
  in `-Argument` (``"/c `"$repo\start_uv_local.bat`" 2"``) and register the task
  again.
- `RunLevel Limited` runs it without elevation, which the app does not need.

Start it once without rebooting, then load http://127.0.0.1:8050:

```powershell
Start-ScheduledTask "Spectra Inspector"
```

Then reboot, log in without starting anything and check again. If the app is not
up, look at `(Get-ScheduledTaskInfo "Spectra Inspector").LastTaskResult` and
`logs\start_uv_local.log`. A logon failure there usually means the domain
controller was not reachable yet at boot, which S4U needs: lengthen
`$trigger.Delay`, or ask IT for a local service account.

### Operating the task's copy

The task's copy runs in session 0, so it has no console windows: everything it
reports is in `logs\server.log`, `logs\frontend.log` and, if it refused to
start, `logs\start_uv_local.log`. `Stop-ScheduledTask` and `schtasks /end` do
not stop it, since `start_uv_local.bat` exits as soon as it has launched the two
services.

From an **administrator** prompt in the checkout:

```powershell
# stop it
.\stop_uv_local.bat

# restart it: stop, then start through the task
.\stop_uv_local.bat
Start-ScheduledTask "Spectra Inspector"

# what holds the ports: python.exe is the app, wslrelay.exe or
# com.docker.backend.exe is a docker container
Get-NetTCPConnection -LocalPort 8000,8050 -State Listen -ErrorAction SilentlyContinue |
  ForEach-Object { Get-Process -Id $_.OwningProcess } | Select-Object Id, ProcessName, SessionId

# remove the task
Unregister-ScheduledTask "Spectra Inspector" -Confirm:$false
```

`stop_uv_local.bat` has to run elevated to stop the task's copy: without
elevation Windows hides other sessions' processes from it. It warns about this,
stops only the copies in your own session, and lists what still listens.

Restart through the task rather than by running `start_uv_local.bat` by hand, so
the copy running is always the one that comes back after a reboot. A second copy
started while the first runs refuses to start, naming the process that holds the
port.

### Updating the task's copy

The task only runs whatever is checked out, so an update never touches the task.
From an administrator PowerShell in the checkout:

```powershell
# 1. stop the app before touching its files
.\stop_uv_local.bat

# 2. update the code
git fetch --tags
git checkout vX.Y.Z

# 3. check both .env files against the new version
uv run python scripts\check_env.py --mode native

# 4. install the new dependencies where you can see the output
cd packages\spectra_inspector_server; uv sync
cd ..\spectra_inspector; uv sync
cd ..\..

# 5. start it again
Start-ScheduledTask "Spectra Inspector"
```

Then load the page and read the end of both logs. To roll back, check out the
previous tag and repeat the same steps.

- **Stop first:** Windows locks the files of a running Python, `.venv` included,
  so `uv sync` against the running app can fail partway and leave the
  environment half updated.
- **`check_env.py` before starting:** run natively, a `.env` key that a release
  removed or renamed stops the backend at startup. Under the task that failure
  only shows in `logs\server.log`.
- **`uv sync` by hand:** `uv run` in the script would sync anyway, but out of
  sight in session 0. Doing it interactively shows any download or build error
  and makes the task's start quick.
- Browser tabs left open across the update need a reload.

### Docker on the same PC

Docker and the native scripts use the same ports, 8000 and 8050, so only one of
them can run at a time. `start_uv_local.bat` refuses to start while a container
holds either port. Containers started from the plain `compose.yaml` have no
restart policy and do not come back after a reboot unless someone starts them;
`prod` ones do. If docker is installed but not meant to run the app, remove the
old containers and tell whoever administers the PC that the app runs natively
from the scheduled task.
