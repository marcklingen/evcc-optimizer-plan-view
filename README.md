# evcc optimizer plan archive + comparison view

One small service for [evcc](https://evcc.io) that

1. **archives the optimizer plan.** Every `archive_interval_minutes` (default 15)
   it reads evcc's public `GET /api/state` and saves the optimizer plan (the
   `evopt` object) as `YYYY-MM-DD/HHMMSS.json.gz`. Every run saves a snapshot,
   even if the plan did not change. Day folders older than `retention_days`
   (default 365) are deleted.
2. **compares a saved plan with what happened.** A web page lets you pick a saved
   plan and shows it next to the values evcc recorded over the time that plan
   covered: solar, home battery and its charge level, car charging and the car's
   charge level, grid and home consumption. The recorded values are read live
   from evcc's public `GET /api/history/energy?aggregate=15m` each time a plan is
   opened.

Only evcc's public HTTP API and the snapshot files are used. Nothing is written to
evcc. The service is a single Python file using only the standard library.

The optimizer plan is only available from evcc while it is current, so plans from
past days can only be compared if they were saved. That is what the archive does.

## Install with Docker Compose

Requirements: Docker with Compose, and an evcc with the optimizer enabled.

```bash
git clone https://github.com/marcklingen/evcc-optimizer-plan-view.git
cd evcc-optimizer-plan-view
mkdir -p optimizer-archive
docker compose up -d
```

`docker-compose.yml` pulls `ghcr.io/marcklingen/evcc-optimizer-plan-view:latest`.
To build the image from source instead, replace the `image:` line with
`build: .` and run `docker compose up -d --build`.

Open <http://localhost:7085/> or `http://<host>:7085/` from another device.

### Network

The example uses `network_mode: host`, because evcc itself usually runs with host
networking and is then reachable at `http://127.0.0.1:7070`. The page is served on
all interfaces on `listen_port`.

If you do not want host networking, use a bridge network:

```yaml
    ports:
      - "7085:7085"
    extra_hosts:
      - "host.docker.internal:host-gateway"
```

and set `evcc_url: http://host.docker.internal:7070` in `config.yaml`. If evcc is
on another machine, set `evcc_url` to that machine's address.

### Where the snapshots are saved

The snapshots are written to the folder mounted at `/data/optimizer-archive`.
Change the left side of that volume line to choose the folder:

```yaml
    volumes:
      - ./config.yaml:/config/config.yaml:ro
      # snapshots go to /srv/evcc-optimizer-archive on the host
      - /srv/evcc-optimizer-archive:/data/optimizer-archive
```

The folder must be writable by the container user (`PUID`/`PGID`, default
1000:1000). If you already have snapshots from another script in the same
`YYYY-MM-DD/HHMMSS.json.gz` layout, mount that folder and they show up in the page.

Inside the archive:

```
optimizer-archive/
  2026-12-26/
    181055.json.gz
    181501.json.gz
```

Each snapshot contains `capturedAt`, `source` and `optimizerPlan`. If evcc could
not be read, the snapshot is still written with an `errors` list so the gap is
visible. Only the `evopt` object is copied from `/api/state`.

## Configuration

All settings are in `config.yaml`, mounted at `/config/config.yaml`. Restart the
container after a change.

| Key | Default | Meaning |
| --- | --- | --- |
| `evcc_url` | `http://127.0.0.1:7070` | evcc base URL, including the port |
| `archive_interval_minutes` | `15` | minutes between snapshots |
| `archive_on_start` | unused | kept so older config files still load. On start, the service saves one snapshot only when the current aligned interval has none. A startup save in that interval counts, so a later restart does not save again. |
| `github_repo` | `https://github.com/marcklingen/evcc-optimizer-plan-view` | repository used by the Docs link, the Create issue link, and the update check |
| `align_to_clock` | `true` | save on clock boundaries (:00, :15, :30, :45 for 15 minutes) when the interval divides a day |
| `retention_days` | `365` | delete day folders older than this |
| `archive_dir` | `/data/optimizer-archive` | snapshot folder inside the container |
| `listen_address` | `0.0.0.0` | address the web page listens on |
| `listen_port` | `7085` | port of the web page |
| `timezone` | `Europe/Berlin` | time zone for day folders and file names |

Environment variables override the file: `EVCC_URL`, `ARCHIVE_DIR`,
`ARCHIVE_INTERVAL_MINUTES`, `RETENTION_DAYS`, `PORT`, `BIND`, `TZ`, and
`CONFIG_FILE` (path of the config file).

## Endpoints

- `/` the page. `?snapshot=YYYY-MM-DD/HHMMSS.json.gz` opens one snapshot directly.
- `/api/snapshots` saved snapshots
- `/api/compare?id=YYYY-MM-DD/HHMMSS.json.gz` plan and recorded values for one snapshot
- `/api/status` archiver status: last run, last file, next run, settings, version
- `/api/update` whether a newer stable GitHub release exists

## Data used by the comparison

- Plan: `details.timestamp` and `req.time_series.dt` (slots),
  `req.time_series.ft` (PV forecast), `req.time_series.gt` (house demand),
  `res.batteries[]` (charging and discharging energy and state of charge per slot),
  `res.grid_import`, `res.grid_export`, `details.batteryDetails[]` (home battery
  or vehicle, capacity, plan goals).
- Recorded values, 15-minute meter slots in kWh from `/api/history/energy`:
  `pv`, `battery` (charge, discharge, charge level), `grid` (import, export),
  `home`, `loadpoint` (charged energy, vehicle charge level).
- Several PV meters are summed, and several home batteries are summed. Several
  vehicles are summed into one car.
- If the plan contains heating or another unmodelled load in
  `details.demandDetails`, that demand is shown separately.
- The energy price chart shows the grid import price `req.time_series.p_N` and
  the grid export price `req.time_series.p_E`, in ct/kWh.

## Limitations

- `charging_power` and `discharging_power` in the optimizer response are watt-hours
  per slot, despite the name. The page converts them to average power using the
  slot duration.
- Recorded state of charge is `socTemp` from `/api/history/energy`, the value at
  the start of each quarter hour. Planned state of charge is the optimizer state
  at the end of each slot, converted from Wh with the capacity in
  `details.batteryDetails`.
- `/api/history/energy` can return JSON `null` when the requested window has no
  recorded slots yet. The comparison then shows the plan with empty actuals.

- Recorded values exist only for completed quarter hours, so a freshly saved plan
  is mostly plan-only until its hours have passed.
- A quarter hour that evcc did not record is left empty, not drawn as zero.
- If a plan starts inside a quarter hour, the recorded energy of that first
  quarter hour is scaled to the covered part, assuming even power.
- The recorded history is whatever evcc keeps; evcc history older than its own
  retention cannot be compared.

## Images

The GitHub Actions workflow `.github/workflows/docker-publish.yml` builds the
image for `linux/amd64`, `linux/arm64` and `linux/arm/v7` and publishes it to the
GitHub Container Registry as `ghcr.io/<owner>/<repo>`. Pushes to `main` get the
`latest` tag. A tag such as `v0.1.2` publishes that version and the matching
`major.minor` tag. Pull requests build the image but do not publish it.
The workflow checks that `service.py` compiles. It does not run a separate test suite.

Making the repository public does not by itself make the container package
public. After the first publish, set the package visibility to public in the
GitHub package settings if others should pull `latest` without logging in.

## Version

The version is the contents of the `VERSION` file, currently `0.1.2`. The page shows it under the name.

To publish a release, set `VERSION`, then publish a GitHub release whose tag is
that version with a `v` prefix, for example `v0.1.2`. Pushing the tag builds the
versioned image. The page's update hint compares the running version with
published GitHub releases. It ignores drafts, prereleases, and tags that are not
plain `major.minor.patch`. A git tag that is not a GitHub release does not count.

## License

MIT. See [LICENSE](LICENSE). The bundled Montserrat font is licensed under the
SIL Open Font License 1.1.
