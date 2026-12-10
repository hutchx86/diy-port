# Orchestrator reporting and control

A diy-port instance can report to a diy-orchestrator and accept typed control
actions. The reporter is a separate `stage6_orchestrator` child; it starts
automatically and idles until configured.

## Configure

1. **Local web UI**: open `127.0.0.1:8090`, choose the instance and fill in the
   orchestrator form. The endpoint and keys are written to
   `<state-dir>/orchestrator.json` at 0600. The reporter reloads it on the next
   cycle, so no restart is needed.
2. **Environment**: `DIY_ORCHESTRATOR_ENDPOINT`, `DIY_ORCHESTRATOR_KEY`,
   optional `DIY_ORCHESTRATOR_CONTROL_KEY`, `DIY_ORCHESTRATOR_INTERVAL`
   (default 30), `DIY_ORCHESTRATOR_CA` and
   `DIY_ORCHESTRATOR_COMMANDS_ENDPOINT` (default derived from the report URL).
   `DIY_ORCHESTRATOR=0` disables the child. The quick installer writes
   `/etc/diy-port/orchestrator.env`.

The saved file takes precedence; the environment is the fallback after the file
is cleared. An invalid value is logged and retried; it does not stop the
instance. Keys are never returned to the browser. A blank key keeps the current
one only while the endpoint host, port and scheme stay the same. Redirects from
the orchestrator are refused.

## Report

The report carries host CPU/GPU/NPU, memory, temperature and storage, adoption
and console state, and one entity per camera and stream. `avclient.py` writes
`runtime.json` every 5 seconds; a missing or older-than-30-second snapshot makes
camera data stale and omits it.

If the report response contains
`{"camera_names": {"<mac>": "<name>"}}`, the reporter stores the map and the web
UI shows the name with a separate MAC column.

## Control

The control loop implements:

| Action | Effect |
| --- | --- |
| `instance.create` | create an instance |
| `instance.restart` | restart this instance |
| `instance.model` | switch between AI Port and AI Port X identities, refused while a camera is paired |
| `instance.destroy` | tear down this instance |
| `instance.list` | list instances |
| `settings.set_interval` | set the report interval, 1..86400 seconds |
| `orchestrator.retry` | wake the reporter immediately |

Results are written to `<state-dir>/orchestrator-commands.json` (newest 64)
before the action runs, so a command redelivered after the restart it caused is
answered rather than repeated. Restart, model and destroy only act on the
instance that owns the key. Create returns a warning that the new instance needs
its own orchestrator project and key.

## Web UI gates

The web UI binds loopback by default. `--bind-ip 0.0.0.0` exposes it. Management
is accepted from any client that can reach the port because containers and port
forwards do not present a loopback peer. Gates:

- `Host` must be an IP literal, `localhost`, this machine's hostname, a
  `.local` name or a name in `DIY_WEBUI_ALLOWED_HOSTS`; anything else gets 421.
- A POST must have a matching `Origin` when the browser sends one, plus the
  per-page CSRF token.
- `DIY_WEBUI_PASSWORD` or `--password-file` enables HTTP Basic auth.
- Every POST and log read needs `X-UI-Token`, from `DIY_WEBUI_TOKEN` or
  `--token-file`. The installer creates `diyport/instances/webui-token` at 0600.
  Without a token, changes and logs are disabled; status stays readable.

There is no TLS, so restrict the port at the network layer.
