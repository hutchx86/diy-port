# diy-port: a DIY UniFi Protect AI Port for Orange Pi, Raspberry Pi, x86 and Mac

<div align="center">

<a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue" alt="License: AGPL-3.0-or-later"></a>
<a href="https://github.com/hutchx86/diy-port/actions/workflows/ci.yml"><img src="https://github.com/hutchx86/diy-port/actions/workflows/ci.yml/badge.svg" alt="CI"></a>

**A reverse-engineering and interoperability proof of concept that makes a
stock SBC or PC present itself to a real UniFi Protect console as genuine AI
Port hardware (catalog model `UVC AI Port`, sysid `0xa5f1`).**

**It speaks the vendor wire protocol only: discovery, adoption, camera pairing,
video relay, pluggable object detection and detection events with thumbnails.
No firmware modification, no controller database writes, no Ubiquiti code or
binaries.**

</div>

> [!WARNING]
> Proof of concept, not production software. It binds privileged ports
> (UDP/10001, TCP/443) and manages macvlan interfaces and DHCP leases;
> misconfiguration can disrupt your network or device. Use it only on hardware
> and consoles you own.

> [!NOTE]
> Not affiliated with, endorsed by, or connected to Ubiquiti Inc. "UniFi",
> "UniFi Protect" and "AI Port" are trademarks of Ubiquiti Inc. No Ubiquiti
> firmware or binaries are distributed here. Built with AI assistance under
> human review; verify anything you rely on. See [Legal](#legal).

## Quick start

```sh
git clone https://github.com/hutchx86/diy-port && cd diy-port

# Orange Pi 5 Plus (RK3588, NPU)
sudo scripts/install.sh --console <console-ip> [--parent-iface <iface>]

# Raspberry Pi 5 + Coral, or Linux CPU, bare metal
sudo scripts/install.sh --console <console-ip> --accel edgetpu   # or cpu

# x86_64 / Raspberry Pi 4/5 with Docker
AIPORT_CONSOLE_HOST=<console-ip> docker compose up -d --build
```

Then adopt **AI Port** in Protect and pair a camera to it. macOS runs bare
metal only because Docker Desktop cannot provide a LAN L2 device. The complete
walkthrough is in [docs/tutorials/first-install.md](docs/tutorials/first-install.md).

## At a glance

|  |  |
| --- | --- |
| **What** | Emulates the UniFi Protect AI Port device role |
| **Hardware** | Orange Pi 5 Plus, Raspberry Pi 4/5, x86_64, Apple-silicon Mac |
| **Protocol / interface** | UBNT discovery UDP/10001; mTLS WSS :7442; RTSP relay :7447; ONVIF push :7550 |
| **Detection** | Pluggable RKNN, Edge TPU, OpenVINO, ONNX Runtime or Core ML backends |
| **Language** | Python 3, Go sidecar, Swift helper, shell |
| **License** | AGPL-3.0-or-later |

## How it compares

|  | Real AI Port | DIY Port |
| --- | --- | --- |
| **What it is** | Ubiquiti appliance (MediaTek MT8390) | This repo, on an SBC or PC |
| **Firmware** | Ubiquiti, signed | None; the emulator itself |
| **Detection** | Ubiquiti classifier | Stock COCO model mapped to person/vehicle/animal, plus optional plates, faces and vehicle attributes |
| **Output** | Full product behaviour | The subset this project implements |

It is a protocol-compatible stand-in built on the same camera and chime
middleware, not a clone.

## How it works

The host answers the console's L2 discovery and adopts like a classic camera.
It keeps two mTLS WebSocket connections: the generic `ucp4` channel for
management RPCs and the avclient channel for pairing and detection events.
For a paired camera the console provides an RTSP URL on its internal relay; the
host pulls it, runs the detector and pushes smart-detect events and snapshots
back.

An assigned ONVIF camera is handled the other way round: Protect stops ingesting
it and asks the AI Port to push its video as `extendedFlv`, while the AI Port
pulls the camera's RTSP for detection.

The component and data-path detail is in
[docs/explanation/limitations.md](docs/explanation/limitations.md) and
[docs/aiport-interface.md](docs/aiport-interface.md).

## Supported hardware

| Model | SoC / variant | Status | Notes |
| --- | --- | --- | --- |
| Orange Pi 5 Plus | RK3588 | Verified | Target board; NPU; four cameras paired and streamed live |
| Other RK3588 boards | RK3588 | Untested | NPU and ffmpeg paths are RK3588-specific |
| Raspberry Pi 5 + Coral USB | BCM2712 + Edge TPU | Verified (Docker bridge) | 4K ONVIF camera with MobileDet, about 33 ms/frame on USB 2 |
| Raspberry Pi 4 | BCM2711 | Verified | CPU Docker image; hardware H.264 decode bare metal only |
| x86_64 server / PC | amd64 | Build and smoke verified | CPU image; live console not verified |
| Intel iGPU / Arc / NPU | OpenVINO | Detector verified | About 13 ms/frame on Iris Xe; NPU path untested |
| Apple-silicon Mac | M-series | Verified | Bare metal only; Core ML on the Neural Engine |
| Generic Linux CPU host | ONNX Runtime | Untested | `--accel cpu`; fine for one or two cameras |

The detector is pluggable through `[hardware] detector`: `rknn`, `edgetpu`,
`openvino`, `cpu` or `auto`. `auto` takes the first backend whose runtime,
hardware and model are present.

## Features

- **Protocol-compatible device**: discovery, adoption, mTLS RPCs, camera
  pairing and smart-detect events with thumbnails.
- **Plug-in detectors**: RKNN on RK3588, Edge TPU on Coral, OpenVINO on Intel,
  ONNX Runtime on CPU and Core ML on Apple silicon.
- **Camera pairing and relay**: UniFi cameras are pulled from the console's
  internal RTSP relay and analysed locally.
- **ONVIF assignment**: third-party cameras can be pushed back to Protect in
  copy, transcode, isolated or Go mode.
- **Detection enrichment**: optional vehicle attributes, licence plates and
  faces matched against Protect's known-faces database.
- **Multi-instance management**: one systemd unit and macvlan interface per
  emulated device.
- **Local console**: five views for activity, services, modules, models and
  settings; status and stats are read-only without the access token.
- **Orchestrator integration**: reports host and camera state and accepts typed
  control actions.
- **Replay and checks**: offline clip replay, detector checks and a no-hardware
  Docker smoke test.

## Requirements

- Python 3.11 or newer, with 3.12 the practical ceiling for the RKNN runtime.
- Go 1.27.4 to build the Go restreamer sidecar.
- ffmpeg; optional GStreamer for ONVIF transcode on macOS.
- Root for UDP/10001 and TCP/443, plus LAN L2 broadcast.
- Model assets downloaded by `scripts/fetch_models.py`; they are not committed.

## Repository layout

```
diyport/              Python emulator, detectors, tests and instance manager
go-restreamer/        Go ONVIF restreamer sidecar
docker/               Dockerfile, compose examples and smoke test
scripts/              install, model download, detector checks, launchd helpers
docs/                 published documentation; start at docs/README.md
```

Full documentation: [docs/README.md](docs/README.md). The internal Python
package notes are in [diyport/README.md](diyport/README.md).

## Install / Usage

The install path depends on the hardware. Every path installs a systemd
instance or a container, downloads the model for the selected backend, and
starts the five-view console on `127.0.0.1:8090` where applicable.

- Orange Pi 5 Plus: `sudo scripts/install.sh --console <ip>`.
- Raspberry Pi 5 + Coral: add `--accel edgetpu`.
- Intel GPU or NPU: add `--accel openvino`.
- CPU Docker: `AIPORT_CONSOLE_HOST=<ip> docker compose up -d --build`.
- macOS: bare metal, with `caffeinate` and a launchd service.

Full commands, options and caveats are in
[docs/how-to/install.md](docs/how-to/install.md). ONVIF assignment is in
[docs/how-to/onvif.md](docs/how-to/onvif.md).

### Install via diy orchestrator

If you run [diy-orchestrator](https://github.com/hutchx86/diy-orchestrator),
open **Deployments**, then **New deployment**, then **diy-port**:

- **Quick install** returns one command. It redeems a single-use enrollment
  token, clones diy-port, writes `/etc/diy-port/orchestrator.env` at 0600 and
  restarts the instance. The keys never appear in the command.
- **Host install** is available when a host agent is enrolled. Select the host
  in the form and the orchestrator queues `host.deploy`; the Linux/systemd host
  runs the same installer with root.
- **Manual** or **Import existing** creates the project and shows the report
  endpoint and keys once. Add them to a daemon you install yourself.

The device or host must reach the orchestrator. See the orchestrator's
[first deployment](https://github.com/hutchx86/diy-orchestrator/blob/main/docs/tutorials/first-deployment.md)
and [hosts](https://github.com/hutchx86/diy-orchestrator/blob/main/docs/how-to/hosts.md)
guides.

## Configuration

Identity, network mode, the console address and the detector live in
`diyport/aiport.cfg`. CLI flags and `AIPORT_*` environment variables override
the file. The full key table, common overrides and web UI gates are in
[docs/reference/configuration.md](docs/reference/configuration.md).

Model assets and their licences are in
[docs/reference/models.md](docs/reference/models.md). Orchestrator reporting and
control are in [docs/how-to/orchestrator.md](docs/how-to/orchestrator.md).

## Verification

```sh
cd diyport && python3 -m unittest discover -s tests -v
cd ../go-restreamer && go test -race ./... && go build ./...
cd .. && docker build -f docker/Dockerfile -t diyport-cpu .
./docker/run-smoke-test.sh
```

The Python suite covers the protocol, detectors, configuration, instance
manager, ONVIF handling and web UI. The Docker smoke test starts every component
without a console or camera. Live verification is per hardware: adoption,
pairing, streaming and detection events.

## Roadmap / known limitations

- Detection is a stock COCO model, not Ubiquiti's classifier. Plate and vehicle
  attribute mappings are best-guess wire formats.
- Paired cameras get motion events from diy-port, not from the camera. There is
  no heatmap and no audio detection for paired cameras.
- An assigned ONVIF camera depends on the AI Port for video; H.264 is required.
  Audio playback in Protect is incomplete.
- Raspberry Pi 4 hardware H.264 decode is flaky; Pi 5 has no hardware decoder.
- macOS is verified on Apple silicon only, bare metal.

More detail is in
[docs/explanation/limitations.md](docs/explanation/limitations.md).

<details>
<summary><b>Troubleshooting</b></summary>

Restart the full stack after partial failures, avoid `pkill -f run_all.py`
matching itself, bind per-instance IPs instead of `0.0.0.0`, replug a wedged
Coral, and use `caffeinate` on a Mac. The exact commands are in
[docs/how-to/troubleshooting.md](docs/how-to/troubleshooting.md).

</details>

## Credits

See [CREDITS.md](CREDITS.md) for third-party code and model attribution.

<a name="legal"></a>

<details>
<summary><b>Legal</b></summary>

This project is not affiliated with, endorsed by, or connected to Ubiquiti Inc.
"UniFi", "UniFi Protect" and "AI Port" are trademarks of Ubiquiti Inc. No
Ubiquiti firmware, binaries or proprietary code are distributed here. The
software talks only to hardware and software the operator owns or administers.

</details>

<a name="disclaimer"></a>

<details>
<summary><b>Disclaimer</b></summary>

This software is provided as-is, without warranty of any kind, express or
implied. The authors are not liable for any damage, data loss, network outage or
other harm arising from its use. It performs invasive network operations; review
the code and test on a spare network before relying on it.

</details>

## Security

See [SECURITY.md](SECURITY.md) for private reporting and scope. The local web
console has no TLS. Bind it to loopback or put it behind a trusted proxy, keep
the access token at 0600, and treat the instance state and adoption token as
secrets.

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE).
