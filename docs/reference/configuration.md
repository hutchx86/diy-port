# Configuration

Device identity, network mode, the console address and the detector live in
`diyport/aiport.cfg`. CLI flags override it, and `AIPORT_*` environment
variables override both for containers.

| Key | Default | Meaning |
| --- | --- | --- |
| `[identity] mac` | derived | 12 hex characters. Blank derives from the interface MAC |
| `[identity] name` | `AI Port` | Advertised name (`AIPORT_NAME`) |
| `[identity] platform` | `UVC AI Port` | Exact catalog model string |
| `[identity] discovery_platform` | `UP-AI-Port` | Discovery SKU; blank uses `platform` |
| `[identity] sysid` | `0xa5f1` | Hardware/model id |
| `[identity] guid` | fixed | AI Port SKU GUID, never random |
| `[identity] device_id` | generated | Persistent UUID; one per instance |
| `[network] iface` / `mode` / `ip` | auto / dhcp / - | Bind interface and addressing |
| `[console] host` / `port` | - / 7442 | Console to dial before adoption |
| `[hardware] detector` | auto | `auto`, `rknn`, `edgetpu`, `openvino`, `cpu` or `none` |
| `[hardware] detector_model` | per backend | Model path; blank uses `models/` |

## Common overrides

Detection: `AIPORT_DETECTOR`, `AIPORT_MODEL_PATH`, `AIPORT_OBJ_THRESH`,
`AIPORT_HWDEC`, `AIPORT_FRAME_JPEG_FPS`, `AIPORT_ORT_PROVIDER`,
`AIPORT_OV_DEVICE`, `AIPORT_OV_CACHE_DIR`, `AIPORT_TICK_S`,
`AIPORT_DETECT_FPS`, `AIPORT_MOTION_GATE`, `AIPORT_REGIONS`,
`AIPORT_TRACKER`, `AIPORT_LENS_FILTER`, `AIPORT_SNAPSHOT_URL_GUARD`.

Enrichment: `AIPORT_VEHICLE_ATTRS`, `AIPORT_LPR`, `AIPORT_FACE`,
`AIPORT_FACES_DIR`, `AIPORT_FACES_SEEN_DIR`.

Host and operations: `AIPORT_HOST_STATS`, `AIPORT_STREAM_STALL_S`,
`AIPORT_RTSP_TIMEOUT_S`, `AIPORT_ADVERTISE_IP`, `AIPORT_CAMERA_CLOCK`,
`AIPORT_CLOCK_WALL_SKEW_MS`, `AIPORT_REFUSED_WARN_S`.

The old `AIPORT_BACKEND=auto|rknn|onnx` name is accepted; `onnx` means `cpu`.
`AIPORT_ORT_PROVIDER` defaults to `auto` and uses Core ML when onnxruntime
offers it.

## Web UI

`sysinfo_server.py` serves Activity, Services, Modules, Models and Settings on
`127.0.0.1:8090`. Every POST and log read needs `X-UI-Token`; status and stats
do not. The installer creates `diyport/instances/webui-token` at 0600. The full
catalog and HTTP API are in [webui.md](../webui.md).

## Orchestrator

Reporter and control variables are in
[Orchestrator reporting and control](../how-to/orchestrator.md).
