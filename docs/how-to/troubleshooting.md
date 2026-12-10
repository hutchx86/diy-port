# Troubleshooting

**A partial restart leaves stale connections.** Restart the full stack:
discovery, adopt HTTP, ucp4, avclient and the orchestrator reporter. `run_all.py`
starts them together.

**`pkill -f 'run_all.py'` kills itself.** Use the bracket trick and kill orphaned
ffmpeg children:

```sh
pkill -9 -f '[r]un_all.py'
pkill -9 -f '[f]fmpeg.*split=2'
pkill -9 -f '[f]fmpeg.*streamName='
```

**Starting detached over SSH hangs.** Use
`setsid -f <command> >log 2>&1 </dev/null`.

**Multiple instances collide on `:443`.** Bind each instance to its own
interface's real IP, not `0.0.0.0`.

**The Coral stops answering.** A failed open can wedge the USB stick until it
is replugged. Unplug and replug it.

**The Mac drops off when it sleeps.** Run under `caffeinate -is`.

**Protect shows no detections.** Confirm the detector backend initialized in
the log, the camera is paired, and the model file exists. `detector_check.py`
can test a still image without Protect.

**ONVIF live view resets.** Confirm the camera is H.264, not HEVC, and that its
audio codec is AAC or G.711. See [ONVIF](onvif.md).
