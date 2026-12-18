"""CLI entry point for BeamLAN (`beamlan` or `python -m beamlan`)."""

from __future__ import annotations

import argparse
import sys
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__
from .server import BeamState, create_server


def default_receive_dir() -> Path:
    downloads = Path.home() / "Downloads"
    if downloads.is_dir():
        return downloads / "BeamLAN"
    return Path.cwd() / "BeamLAN_Received"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="beamlan",
        description="BeamLAN — local Wi-Fi file transfer for Windows, macOS, Linux, iOS, and Android.",
    )
    parser.add_argument("files", nargs="*", help="Optional files to share immediately.")
    parser.add_argument("--port", type=int, default=8080, help="Preferred port (default: 8080).")
    parser.add_argument("--receive-dir", type=Path, default=default_receive_dir(), help="Folder where uploaded files are saved.")
    parser.add_argument("--pin", type=str, default=None, help="Optional 4–12 character PIN lock for guests.")
    parser.add_argument("--no-uploads", action="store_true", help="Read-only mode: guests can download but not upload.")
    parser.add_argument("--no-browser", action="store_true", help="Do not automatically open the Host Dashboard.")
    parser.add_argument("--version", action="version", version=f"BeamLAN {__version__}")
    args = parser.parse_args(argv)

    state = BeamState(
        receive_dir=args.receive_dir,
        initial_files=args.files,
        pin=args.pin,
        allow_uploads=not args.no_uploads,
        port=args.port,
    )
    ports = [args.port] if args.port == 0 else [args.port, 8081, 8888, 9000, 0]
    server = create_server(state, preferred_ports=ports)

    print(f"\n  BeamLAN v{__version__} is running (0 MB mobile data — local Wi-Fi only)")
    print(f"  ---------------------------------------------------------------")
    print(f"  Host Dashboard : {state.host_url()}")
    print(f"  Phone / Guest  : {state.share_url()}")
    print(f"  Received Folder: {state.receive_dir}")
    if state.pin:
        print(f"  PIN Protection : ENABLED")
    print(f"  Press Ctrl+C to stop.\n", flush=True)

    if not args.no_browser:
        def _open():
            time.sleep(0.35)
            try:
                webbrowser.open(state.host_url())
            except Exception:
                pass
        threading.Thread(target=_open, daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopping BeamLAN...", flush=True)
    finally:
        state.shutdown_event.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
