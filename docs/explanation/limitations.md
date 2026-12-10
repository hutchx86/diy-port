# Limitations

- Detection is a stock COCO model mapped to person, vehicle and animal. It is
  not Ubiquiti's classifier. Vehicle type, colour, plates and faces are optional
  enrichment; face matching uses Protect's known-faces database.
- Paired cameras get ordinary motion events from diy-port, not the camera's own
  events. diy-port sends no heatmap, so the live motion overlay has nothing to
  draw.
- Paired cameras get no audio detection. Protect drops the camera's own audio
  events while it is paired.
- An assigned ONVIF camera depends on the AI Port for its video. If the AI Port
  stops, the camera stops recording until it is unassigned. H.264 is required;
  HEVC is not ingested.
- ONVIF audio playback in Protect is incomplete. Video is copied in `copy` and
  `go`; `transcode` and `isolated` re-encode on macOS.
- In the same-host Docker setup the AI Port is only reachable from that host.
- Raspberry Pi 4 hardware H.264 decode is instance-limited and flaky; Pi 5 has
  no hardware decoder. The Pi 5 `install.sh` path is untested against a console;
  Docker is verified.
- macOS is verified on Apple silicon only, bare metal. Intel Macs are untested.
- x86_64 is verified for build, smoke test and still-image inference, not a live
  console.
