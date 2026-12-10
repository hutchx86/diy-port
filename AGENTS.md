# diy-port repository

Python 3 emulator with a Go ONVIF restreamer sidecar. Tests run from
`diyport/`; the Go sidecar tests run from `go-restreamer/`.

- Keep runtime state, virtualenvs, model binaries and `__pycache__` outside the
  source tree.
- Do not commit adopted identities, console credentials, tokens or model
  assets.
- Match the surrounding Python style; add a regression test for every fix.
- Run `python3 -m unittest discover -s tests` and the Go tests before a PR.
