# Contributing

BeamLAN uses only the Python 3.9+ standard library and plain HTML, CSS, and JavaScript. No runtime dependencies, no external CDNs, and no telemetry.

## Local development

```bash
git clone https://github.com/Sage-hex/beamlan.git
cd beamlan
python -m unittest discover -s tests -v
python -m beamlan
```

## Pull request guidelines

- Keep uploads and downloads streaming in chunks rather than buffering entire files in memory.
- Keep offline assets local (do not pull fonts or scripts from external CDNs).
- Test changes on both desktop and mobile viewports when touching `beamlan/static/`.
- Add or update tests in `tests/test_beamlan.py` for server, auth, upload, or QR encoder changes.
