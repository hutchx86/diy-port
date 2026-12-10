# ONVIF cameras

Assigning a third-party ONVIF camera to the AI Port hands its video ingest to
diy-port. Protect sends the camera's RTSP URL and asks for each channel to be
pushed to `tcp://<console>:7550` as Ubiquiti `extendedFlv`. `onvif_push.py`
pushes it and diy-port runs detection on the camera stream.

## Modes

`AIPORT_ONVIF_MODE` selects the mode. A per-camera exception can be appended by
device ID, for example `isolated,AABBCCDDEEFF=copy`.

| Mode | What it does | Push runs in |
| --- | --- | --- |
| `copy` (default) | ffmpeg copies the camera's main and substreams | `avclient.py` |
| `transcode` | One GStreamer decode, one VideoToolbox encode per channel | `avclient.py` |
| `isolated` | As transcode, one process per camera | separate process |
| `go` | Go sidecar pulls and pushes the same channels | `go-restreamer/` |

`transcode` and `isolated` need macOS and GStreamer. `go` needs Go 1.27.4 and a
built `go-restreamer` binary, or the Docker image which builds it. The detailed
rationale and limits are in [ONVIF modes](../onvif-modes.md).

## Audio and timestamps

- `AIPORT_ONVIF_AUDIO_OFF` is a list of device IDs, `1` for all or `0` for
  none. It tells Protect audio is off while the push keeps the track.
- `AIPORT_ONVIF_CAMERA_TIMESTAMPS` keeps the listed cameras' own frame
  timestamps instead of stamping arrival time.
- Audio should be AAC or G.711. ffmpeg cannot copy G.722.1, G.726, PCM or MP2
  into FLV.
- H.264 is required. HEVC is muxed as Enhanced RTMP, which Protect does not
  ingest.

## Limits

- If the AI Port stops, the camera stops recording. Unassign it or remove the
  AI Port to hand ingest back to Protect.
- `video1` carries the main stream; `video2` and `video3` use the camera's
  substream when its ONVIF Media service offers a smaller H.264 profile.
- Audio playback in Protect is still incomplete. G.711 is accepted but the
  browser player has no audio; AAC plays intermittently.
- If profiles cannot be read, diy-port retries with backoff and temporarily uses
  the main stream for all channels.
- A camera that keeps closing the connection is logged after
  `AIPORT_REFUSED_WARN_S` seconds; diy-port does not clear adoption on its own.
