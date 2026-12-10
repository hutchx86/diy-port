# First install

This takes a supported board or PC from a clean checkout to a device Protect can
adopt. Use hardware and a console you own.

## Orange Pi 5 Plus

```sh
git clone https://github.com/hutchx86/diy-port && cd diy-port
sudo scripts/install.sh --console <console-ip> [--parent-iface <iface>]
```

The installer adds system packages, a venv, model assets, the RKNN runtime, a
reboot-surviving systemd instance and the web UI. Run it as root from the
checkout root. The board needs `rknn-toolkit-lite2` and a working NPU runtime.

## Raspberry Pi or Docker host

```sh
AIPORT_CONSOLE_HOST=<console-ip> docker compose up -d --build
```

The default image is CPU. For a Coral build use `ACCEL=edgetpu`; for an Intel
GPU use `ACCEL=openvino`. Host networking is required so discovery and
`:443` behave like a real device.

## macOS

Docker Desktop cannot provide a LAN L2 device. Run bare metal:

```sh
brew install ffmpeg
python3 -m venv venv
venv/bin/pip install -r diyport/requirements.txt onnxruntime
venv/bin/python scripts/fetch_models.py --backend cpu
venv/bin/python diyport/run_all.py --iface en0 --state-dir ~/.diy-port/native/state
```

No sudo is needed on macOS for the privileged ports.

## Adopt and pair

In Protect, adopt the new **AI Port** like any camera, then pair a real camera
to it from the camera's settings. Detections arrive as dashboard events with
thumbnails.

The full platform matrix, options and recovery steps are in
[Install](../how-to/install.md).
