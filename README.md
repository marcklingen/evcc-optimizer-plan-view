# evcc optimizer plan archive + comparison view

A small service for [evcc](https://github.com/evcc-io/evcc) that archives the [evcc optimizer](https://github.com/evcc-io/optimizer) plan on a schedule and lets you compare a saved plan with what actually happened.

![Comparison of a saved optimizer plan with the recorded solar, battery, car charging, grid and price values](docs/screenshot.png)

One small service for [evcc](https://evcc.io) that

1. **archives the optimizer plan.** Every `archive_interval_minutes` (default 15) it saves the current optimizer plan as `YYYY-MM-DD/HHMMSS.json.gz`. Day folders older than `retention_days` (default 365) are deleted.
2. **compares a saved plan with what happened.** A web page lets you pick a saved plan and shows it next to the values evcc recorded for solar, the home battery, car charging, grid and home consumption, plus the energy prices the plan used.

The optimizer plan is only available from evcc while it is current, so plans from past days can only be compared if they were saved. The service only reads evcc's public HTTP API. Nothing is written to evcc.

## Install with Docker Compose

Requirements: Docker with Compose, and an evcc with the optimizer enabled.

```bash
git clone https://github.com/marcklingen/evcc-optimizer-plan-view.git
cd evcc-optimizer-plan-view
mkdir -p optimizer-archive
docker compose up -d
```

`docker-compose.yml` pulls `ghcr.io/marcklingen/evcc-optimizer-plan-view:latest`.
To build the image from source instead, replace the `image:` line with `build: .` and run `docker compose up -d --build`.

Open <http://localhost:7085/> or `http://<host>:7085/` from another device.

### Network

The example uses `network_mode: host`, because evcc itself usually runs with host networking and is then reachable at `http://127.0.0.1:7070`.

If you do not want host networking, use a bridge network:

```yaml
    ports:
      - "7085:7085"
    extra_hosts:
      - "host.docker.internal:host-gateway"
```

and set `evcc_url: http://host.docker.internal:7070` in `config.yaml`. If evcc is on another machine, set `evcc_url` to that machine's address.

### Where the snapshots are saved

The snapshots are written to the folder mounted at `/data/optimizer-archive`. Change the left side of that volume line to choose the folder:

```yaml
    volumes:
      - ./config.yaml:/config/config.yaml:ro
      - /srv/evcc-optimizer-archive:/data/optimizer-archive
```

The folder must be writable by the container user (`PUID`/`PGID`, default 1000:1000). If you already have snapshots in the same `YYYY-MM-DD/HHMMSS.json.gz` layout, mount that folder and they show up in the page.

## Configuration

All settings are in `config.yaml`, mounted at `/config/config.yaml`. Restart the container after a change.

| Key | Default | Meaning |
| --- | --- | --- |
| `evcc_url` | `http://127.0.0.1:7070` | evcc base URL, including the port |
| `archive_interval_minutes` | `15` | minutes between snapshots |
| `align_to_clock` | `true` | save on clock boundaries (:00, :15, :30, :45 for 15 minutes) when the interval divides a day |
| `retention_days` | `365` | delete day folders older than this |
| `archive_dir` | `/data/optimizer-archive` | snapshot folder inside the container |
| `listen_address` | `0.0.0.0` | address the web page listens on |
| `listen_port` | `7085` | port of the web page |
| `timezone` | `Europe/Berlin` | time zone for day folders and file names |

Environment variables override the file: `EVCC_URL`, `ARCHIVE_DIR`, `ARCHIVE_INTERVAL_MINUTES`, `RETENTION_DAYS`, `PORT`, `BIND`, `TZ`, and `CONFIG_FILE` (path of the config file).

## Limitations

- A quarter hour that evcc did not record is left empty, not drawn as zero.
- If a plan starts inside a quarter hour, the recorded energy of that first quarter hour is scaled to the covered part, assuming even power.
- Recorded history is whatever evcc keeps. History older than evcc's own retention cannot be compared.

## Minute archive and debugger

The service also saves the optimizer plan every minute in a separate `minute/` folder and keeps a rolling 24 hours. The debugger page, linked from the main menu, stitches these minute plans into one forecast and shows it side by side with what evcc recorded.

![Debugger showing the minute-plan forecast side by side with the recorded solar, home, battery, car and grid values, demo data](docs/debugger-screenshot.png)

The minute archive is on by default and has a very small data impact: about 3 KB per snapshot, roughly 5 MB for 24 hours. To disable it, set `minute_archive_enabled: false` in `config.yaml`.

## API

The HTTP API is described in [openapi.yaml](https://github.com/marcklingen/evcc-optimizer-plan-view/blob/main/openapi.yaml).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Build the service with `cargo build`, then run tests with `python3 -m unittest discover -s tests -v`.

## License

MIT. See [LICENSE](LICENSE). The bundled Montserrat font is licensed under the SIL Open Font License 1.1.
