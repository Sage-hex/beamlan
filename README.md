# BeamLAN

Local Wi-Fi file transfer between computers and phones with no drivers, no cloud account, and no mobile data usage.

Built and maintained by **Kosisochukwu Emmanuel Okoye** ([@sage-hex](https://github.com/Sage-hex)).

## Why I built this

I tried moving a 311 MB `.mp4` video from a Windows 11 laptop to an iPhone while connected to a phone hotspot. Installing an older standalone `AppleMobileDeviceSupport6464.msi` failed with `Error 1920` because it depended on missing `Apple Application Support` DLLs (`ASL.dll`, `CoreFoundation.dll`, `libdispatch.dll`, `pthreadVC2.dll`). Even with Microsoft Store's **Apple Devices** app installed, Windows still exposed the iPhone as a read-only MTP camera in File Explorer, so there was no direct way to drop a video file onto the phone.

Spinning up a quick Python HTTP server on port `8080` solved the whole problem in seconds over local Wi-Fi with 0 MB of mobile data used. I turned that script into BeamLAN so anyone on Windows, macOS, Linux, iOS, or Android can do two-way transfers over the same Wi-Fi or hotspot without fighting USB drivers, iTunes, or third-party upload limits.

## Features

- Two-way transfer: computer to phone and phone to computer
- Python standard library only (no `pip install` dependencies)
- Pure-Python offline QR code SVG generator (`beamlan/qr.py`, ISO/IEC 18004 Model 2, Versions 1-6, EC-M)
- HTTP `Range` (`206 Partial Content`) streaming for large video downloads and playback in iOS Safari
- Streaming multipart upload parser (handles large files in 256 KB chunks without using the removed `cgi` module)
- In-browser preview for video, images, and audio
- Optional 4-12 character session PIN lock and one-click link rotation
- Host admin routes restricted to loopback (`127.0.0.1` / `::1`) plus a random session key
- Installable as a home-screen web app (PWA) on iOS Safari and Android Chrome

## Quick start

Requires Python 3.9 or newer.

### Windows
Double-click `Start-BeamLAN.bat`, or run:
```powershell
python -m beamlan
```
Share specific files immediately without copying them:
```powershell
python -m beamlan "C:\path\to\video.mp4"
```
If Windows Firewall prompts on a hotspot or home network, allow Python on local networks so your phone can reach the server.

### macOS
```bash
chmod +x Start-BeamLAN.command
./Start-BeamLAN.command
```

### Linux
```bash
chmod +x start-beamlan.sh
./start-beamlan.sh
```

### iPhone (iOS) and Android
1. Connect your phone to the same Wi-Fi network or hotspot as your computer.
2. Scan the QR code shown in the BeamLAN host dashboard.
3. Tap **Download** on any shared file, or use the upload area to send photos and videos back to the computer.
4. On iPhone: after Safari finishes downloading a video, open **Files -> Downloads**, tap the video, then **Share -> Save Video** to move it into Photos.
5. Optional: tap **Share -> Add to Home Screen** (Safari) or **Install app** (Chrome) to keep BeamLAN accessible like a standalone app.

## CLI options

```text
beamlan [files ...] [--port 8080] [--receive-dir PATH] [--pin 4829] [--no-uploads] [--no-browser]
```

| Option | Purpose |
| --- | --- |
| `files` | File paths to share on startup (no copy made) |
| `--port` | Preferred port (default `8080`; falls back to another port if busy) |
| `--receive-dir` | Destination folder for incoming uploads (default `~/Downloads/BeamLAN`) |
| `--pin` | Require a 4-12 character PIN for guests |
| `--no-uploads` | Disable guest uploads (download only) |
| `--no-browser` | Skip opening the host dashboard automatically |

## Repository layout

```text
beamlan/
├── beamlan/
│   ├── __init__.py
│   ├── __main__.py        # CLI entry point
│   ├── network.py         # Local IPv4 interface discovery
│   ├── qr.py              # Offline ISO/IEC 18004 QR SVG encoder
│   ├── server.py          # HTTP server, Range streaming, multipart uploads, SSE
│   └── static/            # Host dashboard and mobile PWA assets
├── docs/
│   └── PACKAGING.md       # Packaging notes for desktop binaries and mobile wrappers
├── tests/
│   └── test_beamlan.py    # Unit and integration tests
├── Start-BeamLAN.bat
├── Start-BeamLAN.command
├── start-beamlan.sh
└── pyproject.toml
```

## Security model and trade-offs

- BeamLAN intentionally serves plain HTTP on the local LAN so phones do not hit self-signed TLS warnings on raw private IP addresses.
- Each session gets a random URL token (rotatable from the host dashboard), and you can require a PIN for shared Wi-Fi networks.
- Uploaded filenames are sanitized and written via temporary `.beamlan.tmp` files before renaming into place.
- Do not port-forward BeamLAN to the public internet. Stop the server when your transfer is done.

## Packaging

See [docs/PACKAGING.md](docs/PACKAGING.md) for building standalone Windows `.exe`, macOS `.app`/`.dmg`, Linux binaries, or wrapping the web client into native iOS/Android shells.

## Tests

```bash
python -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).
