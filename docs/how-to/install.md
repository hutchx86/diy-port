# Install

Tested hardware is listed in the README. Use a console you own and a spare
network first.

## Orange Pi 5 Plus (RK3588)

```sh
sudo scripts/install.sh --console <console-ip> [--parent-iface <iface>]
```

- Run from the checkout root as root. `--parent-iface` defaults to the
  default-route interface.
- `--accel auto|rknn|edgetpu|openvino|cpu|none` selects the detector backend.
  `auto` picks RKNN on RK3588, Edge TPU when a Coral is present, OpenVINO on an
  Intel GPU/NPU host, else CPU. `--no-npu` is `--accel none`.
- The NPU model is built on x86 with `scripts/fetch_models.py --convert`, or
  fetched with `--rknn-url`, `DIYPORT_RKNN_URL` or the default URL.
- The web UI listens on `127.0.0.1:8090` by default. The installer creates
  `diyport/instances/webui-token` at 0600 and passes `--token-file`; every
  change and log read needs it.

`run_all.py` needs root for UDP/10001 and TCP/443 and must send L2 broadcast on
the LAN. Run it on the host, not a NAT container. It resolves its interface IP
by default so instances do not collide on `:443`.

## Raspberry Pi 5 and Coral

```sh
sudo scripts/install.sh --console <console-ip> --accel edgetpu
```

The installer adds `ai-edge-litert`, the pinned `libedgetpu1-std` build and the
SSDLite MobileDet model. Only USB Coral is handled. The Pi 5 software-decodes
H.264 for detection. USB 2 works at about 33 ms per frame.

## Intel GPU or NPU

```sh
sudo scripts/install.sh --console <console-ip> --accel openvino
python3 scripts/detector_check.py --backend openvino --image bus.jpg --expect person
```

`AIPORT_OV_DEVICE` selects `auto`, `GPU`, `GPU.1`, `NPU`, `CPU` or a
comma-separated OpenVINO device list. A device that cannot compile the model
falls back to CPU. The first start builds an OpenVINO cache; later starts load
it quickly. The Core Ultra NPU also needs Intel's user-space driver and a kernel
with `intel_vpu`.

## Docker

```sh
docker build -f docker/Dockerfile -t diyport-cpu .
AIPORT_CONSOLE_HOST=<console-ip> docker compose up -d --build
./docker/run-smoke-test.sh
```

`ACCEL=cpu` is the default image; `ACCEL=edgetpu` builds Coral support and
`ACCEL=openvino` an Intel GPU image. `compose.yaml` uses host networking and is
the single-instance stack. `compose.macvlan.yaml` gives each container its own
LAN IP and MAC. See [docker/README.md](../../docker/README.md).

## Raspberry Pi bare metal

Use Docker first unless you need the Pi 4 hardware H.264 decoder. Bare metal:

```sh
sudo apt-get install -y ffmpeg python3-venv
python3 -m venv venv
venv/bin/pip install -r diyport/requirements.txt onnxruntime
python3 scripts/fetch_models.py --backend cpu
$EDITOR diyport/aiport.cfg
sudo venv/bin/python diyport/run_all.py --iface <iface>
```

## macOS

Verified on Apple silicon only. Docker Desktop cannot put a container on the LAN
as its own L2 device.

```sh
brew install ffmpeg
python3 -m venv venv
venv/bin/pip install -r diyport/requirements.txt onnxruntime
venv/bin/python scripts/fetch_models.py --backend cpu
$EDITOR diyport/aiport.cfg
caffeinate -is venv/bin/python diyport/run_all.py --iface en0 --state-dir ~/.diy-port/native/state
```

`scripts/macos_launchd.sh install` installs a login service. Each Mac needs its
own stable `device_id`. Without the optional enrichment packages only
person/vehicle/animal detection runs.

## Manual install

```sh
python3 scripts/fetch_models.py --backend cpu
pip install -r diyport/requirements.txt onnxruntime
$EDITOR diyport/aiport.cfg
sudo python3 diyport/run_all.py --iface <iface>
```

## Multiple instances

```sh
sudo python3 diyport/instance_manager.py create lab2 --parent-iface <iface>
python3 diyport/instance_manager.py list
sudo python3 diyport/instance_manager.py destroy lab2
```

Each instance gets its own macvlan interface, MAC and DHCP lease, so it is a
separate L2 device to Protect.
