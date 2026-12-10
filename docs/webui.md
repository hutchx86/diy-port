<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Local web console

One console on the box shows and drives every instance. It reads the real runtime,
edits the selected instance's `diyport.env`, and applies settings on Linux, macOS
and Docker. The modules are deliberately shaped like diy-key's local console so
the two can be extracted into one shared library later.

## Views

- **Activity**: CPU, GPU, NPU or Coral, memory, storage and temperature; the
  last 24 hours of confirmed detections, plates and faces; the recent task feed
  from `activity.jsonl`; average time per stage; adoption and console state; the
  camera table with FPS, inference time, frames and counters; the managed
  instance list.
- **Services**: the selected instance's systemd unit (or standalone child), the
  web UI unit, the configured detector backend and the orchestrator. Restart and
  logs are offered where the target can do them.
- **Modules**: Object detection, Faces, Licence plates, ONVIF bridge, Motion gate,
  Enrichment, Camera clock, Video path, Camera filters and Runtime backend. Each
  card shows its real switch, model paths, devices and thresholds.
- **Models**: the configured model and device per feature, the settings-file
  target and a restart button. Paths are checked, not loaded.
- **Settings**: system-level keys (`AIPORT_TICK_S`, `AIPORT_POINTS_SCALE`,
  `AIPORT_HOST_STATS`, `AIPORT_DEBUG`), the diy-orchestrator form and the access
  token.

No value on the page is invented. Empty counters mean no task has been recorded,
not zero traffic on Protect's side.

## Where settings go

| Target | File | How it is applied |
|---|---|---|
| Linux systemd | `<state-dir>/diyport.env` (the unit's `EnvironmentFile`) | `systemctl restart aiport-instance-<name>` |
| macOS launchd | `~/.diy-port/<instance>/diyport.env` | touches `~/.diy-port/<instance>/restart`; the wrapper reloads |
| Docker | `/config/diyport.env` or `DIYPORT_ENV_FILE` | recreate with `docker compose up -d` |
| Standalone | `<state-dir>/diyport.env` | restart the process |

`instance_manager.py` writes `EnvironmentFile=-<state-dir>/diyport.env` into each
instance unit, so a per-instance file does not disturb the others. The env writer
preserves comments and keys it does not know, keeps one copy of each key, writes
mode `0600`, preserves the file's owner and keeps the newest five
`.bak-<timestamp>` copies.

`DIYPORT_ENV_FILE` overrides the path on every target. `--token-file` does the
same for the access token.

### Precedence

- Identity, network and the Protect console stay in `diyport/aiport.cfg` and in
  the unit's `ExecStart` arguments. They are not edited from the console.
- The per-instance `diyport.env` holds the `AIPORT_*` behaviour keys. systemd
  loads it into the instance process; the web UI writes it. A key in the file
  overrides the same key in the inherited environment.
- The orchestrator keys live in `<state-dir>/orchestrator.json`, not in the env
  file. The Settings form writes that file.
- `[hardware] detector` and `[hardware] detector_model` in `aiport.cfg` are shown
  as the effective value when the instance env does not override them.

Settings are read at process start. Saving writes the file; **Save and restart**
also restarts the selected instance unit. The web UI unit is separate and is not
restarted by that button.

## Access

- `--bind-ip` sets the address (default `127.0.0.1`); `--port` sets the port
  (default 8090).
- `DIY_WEBUI_ALLOWED_HOSTS` lists extra `Host` names. IP literals and `localhost`
  always work; other names get 421 to block DNS rebinding.
- `DIY_WEBUI_PASSWORD` or `--password-file` enables HTTP Basic auth (any user
  name), as an outer gate for the whole page.
- `DIY_WEBUI_TOKEN` or `--token-file` enables every change (settings, restarts,
  orchestrator settings, creating and tearing down instances) and reading logs.
  Without it those are disabled. The installer creates `diyport/instances/webui-token` at `0600` and
  passes `--token-file`. The page keeps the token in `sessionStorage`; it is sent
  as `X-UI-Token` and never written into the env file or returned by the server.
- Writes also need the per-page CSRF token (`X-CSRF-Token`), and a POST's
  `Origin`, when sent, must match its `Host`.
- There is no TLS; use a trusted network or an SSH tunnel.

## HTTP endpoints

Every `POST` needs `X-UI-Token` as well as the CSRF token.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/status?instance=<name>` | instance, target, metrics, modules, activity, services |
| GET | `/api/logs?instance=<name>&name=instance&lines=200` | log tail; needs `X-UI-Token` |
| POST | `/api/env` | `{"instance": "...", "values": {...}, "restart": false}` |
| POST | `/api/restart` | `{"instance": "..."}` |
| POST | `/api/test` | `{"instance": "...", "kind": "path"|"endpoint", "value": ...}` |
| POST | `/api/activity/clear` | drop the local task feed |
| GET | `/api/stats` | host metrics for the cards (unchanged) |
| GET | `/api/instances` | the managed instance list (unchanged) |
| GET | `/api/orchestrator` | the per-instance orchestrator status (unchanged) |
| POST | `/api/orchestrator/<name>` | save the orchestrator settings (unchanged) |
| POST | `/api/instances/create` / `destroy` | create or tear down a macvlan instance |

The env and test endpoints return `400` for an unknown key or a value outside the
catalog's range and `409` when the target file is not writable. Every `POST`
returns `401` for a missing or wrong access token and `503` when none is
configured.

## Activity feed

`avclient.py` writes `activity.jsonl` in the instance state directory when a
track is confirmed, a plate is read or a face is matched. It is not written per
frame. The file is trimmed to 512 KiB and the newest 600 events under a lock;
the 24-hour counters and stage averages are computed at read time. The detection
event carries the inference time of the frame that produced it.

## Limits

- There is no model upload, conversion or benchmark in the console. Convert with
  `scripts/fetch_models.py` or `rknn_convert/` and set the resulting path.
- The console does not mount the Docker socket and does not recreate containers;
  Docker mode tells the operator to run `docker compose up -d`.
- Logs are redacted through `config.redact` before they reach the browser.
- Status and stats are readable without the token; changes and logs require it.
