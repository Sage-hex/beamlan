# Packaging

BeamLAN runs directly with Python 3.9+ and no extra dependencies. If you want distributable binaries or mobile app wrappers, use the steps below.

## Windows (`.exe`)
```powershell
pip install pyinstaller
pyinstaller --onefile --name BeamLAN --add-data "beamlan/static;beamlan/static" beamlan/__main__.py
```
Output: `dist/BeamLAN.exe`

## macOS (`.app` / `.dmg`)
Run on macOS:
```bash
pip3 install pyinstaller
pyinstaller --windowed --onefile --name BeamLAN --add-data "beamlan/static:beamlan/static" beamlan/__main__.py
```

## Linux
Run on Linux:
```bash
pip3 install pyinstaller
pyinstaller --onefile --name beamlan --add-data "beamlan/static:beamlan/static" beamlan/__main__.py
```

## iOS and Android

### Web app / PWA
1. Scan the QR code shown by the host machine.
2. On iOS Safari: **Share -> Add to Home Screen**.
3. On Android Chrome: **Menu -> Install app** or **Add to Home screen**.

### Native shell wrapper
If you want a store-distributed iOS or Android app with a built-in QR scanner and share sheet:
1. Scan the host URL (`http://<lan-ip>:<port>/<token>`) and load it inside the app webview or browser.
2. Wire iOS Share Extension / Android `ACTION_SEND` to `POST /api/upload` (`multipart/form-data`).
3. Configure local-network permissions:
   - **iOS (`Info.plist`):** `NSLocalNetworkUsageDescription`, `NSAllowsLocalNetworking = true` under `NSAppTransportSecurity`, and `NSCameraUsageDescription`.
   - **Android (`AndroidManifest.xml`):** `INTERNET`, `CAMERA`, and `usesCleartextTraffic="true"` for LAN HTTP.
