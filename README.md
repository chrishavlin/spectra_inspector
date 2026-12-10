# spectra_inspector

A Dash/Plotly frontend and FastAPI backend for inspecting and subsampling EDAX
datasets.

## Initialize configuration

Before running either Docker or a local development environment, create the
environment files for the two packages.

### Frontend package

From the repository root, copy the frontend defaults to a local `.env` file:

```sh
cp packages/spectra_inspector/defaults.env packages/spectra_inspector/.env
```

Then edit `packages/spectra_inspector/.env` and set the frontend values you
need. Every frontend setting is read with a `SPECTRA_INSPECTOR_` prefix
(case-insensitive from the environment):

- `SPECTRA_INSPECTOR_APP_NAME`: display name used by the app. Defaults to
  `Spectra Inspector`.
- `SPECTRA_INSPECTOR_WRITE_DIR`: writable directory for temporary download
  files. Defaults to the current working directory.
- `SPECTRA_INSPECTOR_MAX_TMP_DIRS`: maximum number of temporary directories to
  keep before cleanup begins. Defaults to `100`.
- `SPECTRA_INSPECTOR_EXPORT_SCALE_FACTORS`: the image sizes offered for the
  `.zip` summary export, as a comma separated list of whole factors the map is
  reduced by (`1` is full resolution); the first is preselected. Defaults to
  `2,1`.
- `SPECTRA_INSPECTOR_SERVER_HOST`: host name or address of the FastAPI backend
  used by the frontend. Defaults to `localhost`.
- `SPECTRA_INSPECTOR_SERVER_PORT`: port number of the FastAPI backend used by
  the frontend. Defaults to `8000`.
- `SPECTRA_INSPECTOR_DESKTOP_MODE`: set to `true` to show the working-directory
  picker on the data selection and inspector pages. Defaults to `false`. The
  backend must be started with `SPECTRA_INSPECTOR_DESKTOP_MODE=true` as well;
  see [Configuration for local deployment](#configuration-for-local-deployment).
- `SPECTRA_INSPECTOR_INACTIVITY_TIMEOUT_SECONDS`: desktop mode only. Seconds
  without mouse or keyboard input before an overlay asks whether to continue or
  start a new session. Defaults to `1800`; `0` turns it off.
- `SPECTRA_INSPECTOR_MAP_ZOOM_ON_SELECT_PERCENT`: clicking a sample on the data
  selection map zooms to a view spanning this percentage of the extent of all
  the samples. Defaults to `10`; `0` leaves the zoom alone.
- `SPECTRA_INSPECTOR_N_FRONTEND_WORKERS`: number of gunicorn worker processes
  the docker image starts. Defaults to `2`. Only used by the docker deployment;
  `serve.py` runs the flask development server instead.

These names gained the `SPECTRA_INSPECTOR_` prefix in a later release; an
existing `.env` still using the unprefixed spellings (`WRITE_DIR`,
`SERVER_HOST`, ...) raises a startup error naming the keys to rename.

### Backend package

Create the backend environment file from the packaged defaults:

```sh
cp packages/spectra_inspector_server/defaults.env packages/spectra_inspector_server/.env
```

Then edit `packages/spectra_inspector_server/.env` and set the data paths and
runtime options for your environment. As with the frontend, every backend
setting is read with a `SPECTRA_INSPECTOR_` prefix:

- `SPECTRA_INSPECTOR_APP_NAME`: display name used by the backend service.
  Defaults to `Spectra Inspector Server`.
- `SPECTRA_INSPECTOR_DATA_ROOT`: root directory that the backend scans
  recursively for EDAX datasets. Defaults to `./`. When running in docker, this
  is the **container** directory name (which gets binded to
  `SPECTRA_INSPECTOR_HOST_DATA_ROOT`) and can have any name.
- `SPECTRA_INSPECTOR_HOST_DATA_ROOT`: host-machine directory to bind-mount into
  the Docker container when using Docker Compose. Defaults to `./`. Only used by
  docker compose.
- `SPECTRA_INSPECTOR_DB_ALLOW_MIXED_BASENAMES`: set to `true` to additionally
  detect datasets whose files do **not** all share a basename, pairing
  `map*_0.spd`/`.spc`/`.xml` with the first `fov*.ipr`/`.bmp` in the same
  directory. Defaults to `false`. See the backend README for the caveats.
- `SPECTRA_INSPECTOR_DERIVED_DATA_DIR`: absolute path of an on-disk store of
  data derived from the raw cubes: the full-extent images and spectra the
  inspector page opens on, filled ahead of time by
  `scripts/precompute_derived_data.py`, and the spectral block pyramids that
  answer box and polygon spectra, built by `scripts/build_spectral_pyramids.py`.
  Unset by default, which computes everything on request. Docker compose
  bind-mounts the host directory at the same path inside the container. See
  [DEPLOYMENT.md](DEPLOYMENT.md).
- `SPECTRA_INSPECTOR_DERIVED_WRITE_ON_MISS`: set to `true` to let the backend
  write results it had to compute into the store. Defaults to `false`, which
  keeps the store read-only and leaves filling it to the script.
- `SPECTRA_INSPECTOR_DERIVED_USE_PYRAMIDS`: set to `false` to sum every box and
  polygon spectrum off the raw cube even when the store holds a pyramid for the
  map. Defaults to `true`.
- `SPECTRA_INSPECTOR_DESKTOP_MODE`: set to `true` to skip the recursive scan of
  `SPECTRA_INSPECTOR_DATA_ROOT` at startup and instead let the frontend pick a
  working directory to scan. Defaults to `false`. See
  [Configuration for local deployment](#configuration-for-local-deployment).
- `SPECTRA_INSPECTOR_N_FASTAPI_WORKERS`: number of uvicorn workers that the
  FastAPI backend starts with. Defaults to `1`. Only used by the docker
  deployment, where docker compose passes the value through to the backend
  container.
- `SPECTRA_INSPECTOR_MAX_QUEUED_OPS`: how many spectrum and image operations
  each uvicorn worker lets wait for its compute worker before refusing new ones
  with a `503` (and a `Retry-After` header). Defaults to `32`; the effective cap
  is this times `SPECTRA_INSPECTOR_N_FASTAPI_WORKERS`. An operation that does
  wait but is not reached within two minutes is a `504`.
- `SPECTRA_INSPECTOR_LOG_LEVEL`: logging verbosity for the backend. Accepted
  values are `DEBUG`, `INFO`, `WARNING`, `ERROR`, and `CRITICAL`; the default is
  `INFO`.

### Configuration for local deployment

When serving as a desktop app:

- set `SPECTRA_INSPECTOR_DESKTOP_MODE=true` in **both** `.env` files when the
  data root holds more datasets than are usable in one dataset list, or when
  scanning all of it at startup is too slow.

  In desktop mode the backend does not scan `SPECTRA_INSPECTOR_DATA_ROOT` at
  startup. Instead it exposes two endpoints — `/browse-directory` and
  `/datasets-in-directory` — that the frontend's working-directory picker uses
  to walk the tree and scan one directory on demand. Both endpoints reject any
  path that resolves outside of `SPECTRA_INSPECTOR_DATA_ROOT` (including via
  symlinks), and both return `403` when desktop mode is off, so the data root is
  still the boundary of what a client can reach.

## Running via Docker

Helper scripts build the Docker Compose services and pass both `.env` files to
Compose. Each takes an optional mode, `dev` (the default) or `prod`:

```sh
./start_docker.sh          # development
./start_docker.sh prod     # deployment
./stop_docker.sh [prod]    # stop and remove the containers
```

The scripts are bash, for macOS and Linux. On Windows, run the app natively with
uv instead ([Running via uv](#running-via-uv)).

For any other compose command against a running stack, `compose.sh` supplies the
same configuration; a bare `docker compose` cannot find the `.env` files and
stops with `required variable ... is missing a value`:

```sh
./compose.sh ps                   # development stack
./compose.sh prod logs -f caddy   # deployment stack
```

The `.env` files serve two purposes: Compose interpolates the `${...}`
references in the compose files from them (the data-root bind mount), and it
hands them to the containers as environment. They are not baked into the images,
so a configuration change only needs the stack restarted, not rebuilt. Inside
docker the frontend always reaches the backend by its service name over the
compose network, so `SPECTRA_INSPECTOR_SERVER_HOST`/`_PORT` and
`SPECTRA_INSPECTOR_WRITE_DIR` from the frontend `.env` are overridden. The data
root is mounted read-only.

### Development mode

`compose.yaml` holds the service definitions and `compose.override.yaml`, which
`docker compose` loads automatically, adds the development settings: the
containers run as root with the dev dependencies, the Dash debugger and reloader
are on, and `docker compose watch` syncs edits into the running containers. The
app is available at http://localhost:8050 (published on every interface, so it
can be checked from another device) and the API docs at
http://127.0.0.1:8000/docs (loopback only; the frontend does not use this port).

### Deployment mode

`prod` layers `compose.prod.yaml` on `compose.yaml` instead and starts the stack
detached behind a [Caddy](https://caddyserver.com) reverse proxy.

See [DEPLOYMENT.md](DEPLOYMENT.md) for more information.

## Running via uv

### Initialize the Python environments

The two packages are independent uv projects; there is no root `pyproject.toml`,
so sync each one from its own directory:

```sh
(cd packages/spectra_inspector_server && uv sync)
(cd packages/spectra_inspector && uv sync)
```

### Start the server and frontend

Terminal 1:

```sh
cd packages/spectra_inspector_server
uv run fastapi run src/spectra_inspector_server/main.py
```

Terminal 2:

```sh
cd packages/spectra_inspector
uv run python serve.py
```

### Ways of serving the frontend

The frontend can be started three ways, all serving the same Dash app:

- `uv run python serve.py` for development. This is Flask's development server
  with the Dash reloader (edits restart the app) and the Werkzeug debugger
  (tracebacks shown in the browser) turned on.
- `uv run python serve.py --debug 0` for a local install that is used rather
  than worked on, such as a desktop-mode deployment on a lab PC. Same server,
  reloader and debugger off. This is what `start_uv_local.bat` runs, and it is
  the way to go on Windows.
- gunicorn, inside the docker image only (see
  [Deployment mode](#deployment-mode)). It does not run on Windows, use native
  uv for Windows.

### Start both in the background (Windows)

`start_uv_local.bat` starts both processes from a single Command Prompt. Each
one runs in its own minimized console window, so they keep running after the
window you launched them from is closed, and each writes its output to a log
file under `logs\` in the repository root:

```bat
start_uv_local.bat
```

The frontend is started with `--debug 0`, so the Dash reloader and the Werkzeug
debugger are off; start it by hand as above when you want them.

The backend starts with 1 uvicorn worker and listens on `127.0.0.1` only, like
the frontend. One worker suits a single-user desktop install: each worker keeps
its own cache and desktop-mode working directory, and on Windows an extra worker
sometimes dies at startup with `WinError 10022` (uvicorn restarts it, but the
traceback in `logs\server.log` looks like a failure). With one worker a page's
parallel image fetches are answered one at a time, so the first load of a sample
with many panels is slower; pass a different count as the only argument:

```bat
start_uv_local.bat 4
```

Nothing is started if port 8000 or 8050 is already in use, for example by a
docker container (`wslrelay.exe`, `com.docker.backend.exe`) or by a second copy.
The script prints the process holding the port and also writes it to
`logs\start_uv_local.log`, for a copy started by a scheduled task, which has no
visible window.

Stop both services with:

```bat
stop_uv_local.bat
```

The processes survive a remote desktop disconnect but not a log off; for a
service that outlives the login session, or starts at boot, see
[Tips for a Windows deployment](DEPLOYMENT.md#tips-for-a-windows-deployment). A
copy started by a scheduled task at boot runs in session 0, and
`stop_uv_local.bat` can only stop it when run from an administrator prompt;
without elevation it says so, stops the copies in your own session, and lists
whatever still listens on 8000 and 8050.
