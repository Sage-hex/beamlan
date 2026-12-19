"""Core zero-dependency HTTP/SSE/streaming transfer server for BeamLAN."""

from __future__ import annotations

import hashlib
import hmac
import http.cookies
import http.server
import json
import mimetypes
import os
import platform
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

from . import __version__
from .network import list_local_ips
from .qr import qr_to_svg

STATIC_DIR = Path(__file__).parent / "static"
CHUNK_SIZE = 256 * 1024  # 256 KB streaming chunks
MAX_EVENTS = 60

_WIN_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(name: str) -> str:
    """Safely normalize an uploaded filename across Windows, macOS, and Linux."""
    base = os.path.basename(name.replace("\\", "/")).strip()
    base = _WIN_BAD_CHARS.sub("_", base).strip(". ")
    if not base:
        base = f"upload_{int(time.time())}.bin"
    # Prevent reserved Windows names
    stem, ext = os.path.splitext(base)
    if stem.upper() in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        base = f"_{stem}{ext}"
    return base[:200]


def unique_dest_path(folder: Path, filename: str) -> Path:
    candidate = folder / filename
    if not candidate.exists():
        return candidate
    stem, ext = os.path.splitext(filename)
    for i in range(1, 10000):
        cand = folder / f"{stem} ({i}){ext}"
        if not cand.exists():
            return cand
    return folder / f"{stem}_{uuid.uuid4().hex[:6]}{ext}"


def format_bytes(num: int) -> str:
    n = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024
    return f"{num} B"


def guess_media_kind(filename: str) -> str:
    ctype, _ = mimetypes.guess_type(filename)
    if not ctype:
        return "file"
    if ctype.startswith("video/"):
        return "video"
    if ctype.startswith("image/"):
        return "image"
    if ctype.startswith("audio/"):
        return "audio"
    if ctype == "application/pdf":
        return "pdf"
    if ctype.startswith("text/"):
        return "text"
    return "file"


def open_folder_native(path: Path) -> bool:
    """Open a directory in the OS file manager."""
    system = platform.system()
    try:
        if system == "Windows":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif system == "Darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True
    except OSError:
        return False


def pick_files_native() -> List[str]:
    """Optional native OS file picker (falls back gracefully if Tk is unavailable)."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        paths = filedialog.askopenfilenames(title="Select files to share with BeamLAN")
        root.destroy()
        return [p for p in paths if os.path.isfile(p)]
    except Exception:
        return []


@dataclass
class SharedFile:
    id: str
    path: Path
    name: str
    size: int
    mime: str
    kind: str
    added_at: float = field(default_factory=time.time)
    direction: str = "outbound"  # "outbound" (host->device) or "inbound" (device->host)
    downloads: int = 0

    def to_dict(self, include_path: bool = False) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "size": self.size,
            "size_human": format_bytes(self.size),
            "mime": self.mime,
            "kind": self.kind,
            "added_at": self.added_at,
            "direction": self.direction,
            "downloads": self.downloads,
        }
        if include_path:
            d["path"] = str(self.path)
        return d


class StreamMultipartParser:
    """Constant-memory streaming parser for multipart/form-data file uploads.

    Python 3.13 removed the legacy `cgi` module, so we parse multipart boundaries
    directly off `rfile` in chunks to support multi-GB videos without RAM spikes.
    """

    def __init__(self, stream: BinaryIO, content_type: str, content_length: int):
        self.stream = stream
        self.remaining = content_length
        m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, re.IGNORECASE)
        if not m:
            raise ValueError("Missing multipart boundary.")
        self.boundary = (m.group(1) or m.group(2)).encode("latin-1")

    def _read_chunk(self, size: int = CHUNK_SIZE) -> bytes:
        if self.remaining <= 0:
            return b""
        data = self.stream.read(min(size, self.remaining))
        self.remaining -= len(data)
        return data

    def iter_files(self, on_file):
        """Invoke `on_file(filename, read_iter)` for every uploaded file part."""
        delim = b"--" + self.boundary
        buf = b""

        def fill(min_len: int) -> bool:
            nonlocal buf
            while len(buf) < min_len and self.remaining > 0:
                chunk = self._read_chunk()
                if not chunk:
                    break
                buf += chunk
            return len(buf) >= min_len

        # Find opening boundary
        while True:
            idx = buf.find(delim)
            if idx != -1:
                buf = buf[idx + len(delim):]
                break
            if not fill(len(buf) + 1):
                return
            if len(buf) > 1024 * 1024:
                buf = buf[-(len(delim) + 4):]

        while True:
            fill(4)
            if buf.startswith(b"--"):
                return
            if buf.startswith(b"\r\n"):
                buf = buf[2:]
            elif buf.startswith(b"\n"):
                buf = buf[1:]

            # Read part headers
            while b"\r\n\r\n" not in buf and b"\n\n" not in buf:
                if not fill(len(buf) + 1):
                    return
                if len(buf) > 64 * 1024:
                    raise ValueError("Multipart header too large.")

            sep_idx = buf.find(b"\r\n\r\n")
            sep_len = 4
            if sep_idx == -1:
                sep_idx = buf.find(b"\n\n")
                sep_len = 2
            header_bytes = buf[:sep_idx]
            buf = buf[sep_idx + sep_len:]

            header_text = header_bytes.decode("utf-8", errors="replace")
            disp_match = re.search(
                r'Content-Disposition:[^\r\n]*filename\*=UTF-8\'\'([^\r\n;]+)',
                header_text,
                re.IGNORECASE,
            )
            filename = None
            if disp_match:
                filename = urllib.parse.unquote(disp_match.group(1).strip().strip('"'))
            else:
                disp_match = re.search(
                    r'Content-Disposition:[^\r\n]*filename="([^"]*)"',
                    header_text,
                    re.IGNORECASE,
                )
                if disp_match:
                    filename = disp_match.group(1)

            marker = b"\r\n" + delim
            alt_marker = b"\n" + delim
            keep_tail = len(marker) + 4

            def part_chunks():
                nonlocal buf
                while True:
                    idx_r = buf.find(marker)
                    idx_n = buf.find(alt_marker)
                    if idx_r != -1 and (idx_n == -1 or idx_r < idx_n):
                        if idx_r > 0:
                            yield buf[:idx_r]
                        buf = buf[idx_r + len(marker):]
                        return
                    if idx_n != -1:
                        if idx_n > 0:
                            yield buf[:idx_n]
                        buf = buf[idx_n + len(alt_marker):]
                        return
                    if self.remaining > 0:
                        safe = len(buf) - keep_tail
                        if safe > 0:
                            yield buf[:safe]
                            buf = buf[safe:]
                        chunk = self._read_chunk()
                        if chunk:
                            buf += chunk
                            continue
                    # EOF fallback
                    if buf:
                        yield buf
                        buf = b""
                    return

            if filename:
                on_file(filename, part_chunks())
            else:
                for _ in part_chunks():
                    pass


class BeamState:
    """Thread-safe shared state for a running BeamLAN server."""

    def __init__(
        self,
        receive_dir: Path,
        initial_files: Optional[List[str]] = None,
        pin: Optional[str] = None,
        allow_uploads: bool = True,
        port: int = 8080,
    ):
        self.lock = threading.RLock()
        self.receive_dir = receive_dir.resolve()
        self.receive_dir.mkdir(parents=True, exist_ok=True)
        self.token = self._gen_token()
        self.host_key = secrets.token_urlsafe(18)
        self.cookie_secret = secrets.token_bytes(32)
        self.pin: Optional[str] = pin.strip() if pin else None
        self.allow_uploads = allow_uploads
        self.port = port
        self.files: Dict[str, SharedFile] = {}
        self.events: List[Dict[str, Any]] = []
        self.subscribers: List[queue.Queue[str]] = []
        self.started_at = time.time()
        self.bytes_sent = 0
        self.bytes_received = 0
        self.shutdown_event = threading.Event()
        self._server: Optional[http.server.ThreadingHTTPServer] = None

        ips = list_local_ips()
        self.selected_ip = ips[0]["ip"]

        for p in initial_files or []:
            self.add_file(p, direction="outbound", quiet=True)

        self.emit("ready", f"BeamLAN v{__version__} ready on local Wi-Fi")

    @staticmethod
    def _gen_token() -> str:
        raw = secrets.token_urlsafe(6).lower().replace("-", "a").replace("_", "b")
        return raw[:6]

    def rotate_token(self) -> str:
        with self.lock:
            self.token = self._gen_token()
        self.emit("token_rotated", "Share link rotated — old link expired")
        return self.token

    def set_pin(self, pin: Optional[str]) -> Optional[str]:
        cleaned = (pin or "").strip()
        if cleaned and (len(cleaned) < 4 or len(cleaned) > 12):
            raise ValueError("PIN must be 4–12 characters.")
        with self.lock:
            self.pin = cleaned or None
            # Rotate cookie secret so old sessions must re-enter PIN
            self.cookie_secret = secrets.token_bytes(32)
        self.emit("pin_changed", "PIN protection enabled" if cleaned else "PIN protection turned off")
        return self.pin

    def set_selected_ip(self, ip: str) -> str:
        allowed = {item["ip"] for item in list_local_ips()}
        if ip not in allowed:
            raise ValueError("Unknown local network interface.")
        with self.lock:
            self.selected_ip = ip
        self.emit("interface_changed", f"Share link switched to {ip}")
        return ip

    def add_file(self, path_str: str, direction: str = "outbound", quiet: bool = False) -> SharedFile:
        p = Path(path_str).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {path_str}")
        with self.lock:
            for existing in self.files.values():
                if existing.path == p and existing.direction == direction:
                    return existing
            ctype, _ = mimetypes.guess_type(p.name)
            sf = SharedFile(
                id=secrets.token_hex(5),
                path=p,
                name=p.name,
                size=p.stat().st_size,
                mime=ctype or "application/octet-stream",
                kind=guess_media_kind(p.name),
                direction=direction,
            )
            self.files[sf.id] = sf
        if not quiet:
            kind_label = "Received" if direction == "inbound" else "Shared"
            self.emit("files_changed", f"{kind_label}: {sf.name} ({format_bytes(sf.size)})")
        return sf

    def remove_file(self, file_id: str) -> bool:
        with self.lock:
            sf = self.files.pop(file_id, None)
        if sf:
            self.emit("files_changed", f"Removed from list: {sf.name}")
            return True
        return False

    def list_files(self, include_paths: bool = False) -> List[Dict[str, Any]]:
        with self.lock:
            items = sorted(self.files.values(), key=lambda f: f.added_at, reverse=True)
            return [f.to_dict(include_path=include_paths) for f in items]

    def share_url(self) -> str:
        with self.lock:
            return f"http://{self.selected_ip}:{self.port}/{self.token}"

    def host_url(self) -> str:
        with self.lock:
            return f"http://127.0.0.1:{self.port}/host?key={self.host_key}"

    def sign_pin_cookie(self, token: str) -> str:
        msg = f"{token}:{self.pin or ''}".encode("utf-8")
        return hmac.new(self.cookie_secret, msg, hashlib.sha256).hexdigest()[:32]

    def verify_pin_cookie(self, cookie_val: str) -> bool:
        with self.lock:
            if not self.pin:
                return True
            expected = self.sign_pin_cookie(self.token)
            return hmac.compare_digest(cookie_val, expected)

    def emit(self, event_type: str, message: str, extra: Optional[Dict[str, Any]] = None) -> None:
        entry: Dict[str, Any] = {
            "id": secrets.token_hex(4),
            "type": event_type,
            "message": message,
            "time": time.time(),
        }
        if extra:
            entry.update(extra)
        payload = f"event: message\ndata: {json.dumps(entry)}\n\n"
        with self.lock:
            self.events.append(entry)
            if len(self.events) > MAX_EVENTS:
                self.events = self.events[-MAX_EVENTS:]
            dead: List[queue.Queue[str]] = []
            for q in self.subscribers:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                if q in self.subscribers:
                    self.subscribers.remove(q)

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=50)
        with self.lock:
            self.subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self.lock:
            if q in self.subscribers:
                self.subscribers.remove(q)

    def snapshot(self, role: str) -> Dict[str, Any]:
        with self.lock:
            is_host = role == "host"
            disk_free = 0
            try:
                disk_free = shutil.disk_usage(self.receive_dir).free
            except OSError:
                pass
            data: Dict[str, Any] = {
                "version": __version__,
                "role": role,
                "token": self.token,
                "share_url": self.share_url(),
                "pin_required": bool(self.pin),
                "allow_uploads": self.allow_uploads,
                "files": self.list_files(include_paths=is_host),
                "bytes_sent": self.bytes_sent,
                "bytes_sent_human": format_bytes(self.bytes_sent),
                "bytes_received": self.bytes_received,
                "bytes_received_human": format_bytes(self.bytes_received),
                "events": list(reversed(self.events[-20:])),
                "host_name": platform.node() or "Desktop",
                "platform": platform.system(),
            }
            if is_host:
                data["interfaces"] = list_local_ips()
                data["selected_ip"] = self.selected_ip
                data["port"] = self.port
                data["receive_dir"] = str(self.receive_dir)
                data["disk_free_human"] = format_bytes(disk_free)
            return data


def _make_handler(state: BeamState):
    class BeamHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = f"BeamLAN/{__version__}"

        def log_message(self, fmt: str, *args: Any) -> None:
            # Keep terminal output quiet unless debugging
            pass

        def _security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")

        def _send_json(self, data: Any, status: int = 200, extra_headers: Optional[List[Tuple[str, str]]] = None) -> None:
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._security_headers()
            if extra_headers:
                for k, v in extra_headers:
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(
            self,
            body: bytes,
            content_type: str,
            status: int = 200,
            cache: bool = False,
            extra_headers: Optional[List[Tuple[str, str]]] = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if cache:
                self.send_header("Cache-Control", "public, max-age=3600")
            else:
                self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers:
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _parse_cookies(self) -> Dict[str, str]:
            raw = self.headers.get("Cookie", "")
            c = http.cookies.SimpleCookie()
            try:
                c.load(raw)
            except http.cookies.CookieError:
                return {}
            return {k: v.value for k, v in c.items()}

        def _is_loopback(self) -> bool:
            return self.client_address[0] in ("127.0.0.1", "::1")

        def _auth_role(self, query: Dict[str, List[str]]) -> Optional[str]:
            cookies = self._parse_cookies()
            header_host = self.headers.get("X-Beam-Host", "")
            query_host = query.get("key", [""])[0]
            if self._is_loopback() and (
                hmac.compare_digest(header_host, state.host_key)
                or hmac.compare_digest(query_host, state.host_key)
                or hmac.compare_digest(cookies.get("beam_host", ""), state.host_key)
            ):
                return "host"

            header_tok = self.headers.get("X-Beam-Token", "")
            query_tok = query.get("t", [""])[0]
            cookie_tok = cookies.get("beam_tok", "")
            if any(hmac.compare_digest(t, state.token) for t in (header_tok, query_tok, cookie_tok) if t):
                if state.verify_pin_cookie(cookies.get("beam_pin", "")):
                    return "guest"
                return "guest_locked"
            return None

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 2 * 1024 * 1024:
                raise ValueError("Request body too large.")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def _serve_static(self, rel_name: str, cache: bool = True) -> None:
            safe_name = os.path.basename(rel_name)
            fpath = (STATIC_DIR / safe_name).resolve()
            if not str(fpath).startswith(str(STATIC_DIR.resolve())) or not fpath.is_file():
                self.send_error(404)
                return
            ctype, _ = mimetypes.guess_type(fpath.name)
            if fpath.suffix == ".webmanifest":
                ctype = "application/manifest+json; charset=utf-8"
            elif fpath.suffix == ".js":
                ctype = "application/javascript; charset=utf-8"
            elif fpath.suffix == ".css":
                ctype = "text/css; charset=utf-8"
            elif fpath.suffix == ".html":
                ctype = "text/html; charset=utf-8"
            elif fpath.suffix == ".svg":
                ctype = "image/svg+xml"
            self._send_bytes(fpath.read_bytes(), ctype or "application/octet-stream", cache=cache)

        def _serve_file_stream(self, sf: SharedFile, inline: bool, send_body: bool) -> None:
            if not sf.path.is_file():
                self._send_json({"error": "File is no longer available on host."}, 404)
                return
            file_size = sf.path.stat().st_size
            range_hdr = self.headers.get("Range")
            start, end = 0, file_size - 1
            status = 200

            if range_hdr and file_size > 0:
                m = re.match(r"bytes=(\d*)-(\d*)", range_hdr.strip())
                if m:
                    s_str, e_str = m.groups()
                    if s_str:
                        start = int(s_str)
                    if e_str:
                        end = int(e_str)
                    if start >= file_size or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        return
                    end = min(end, file_size - 1)
                    status = 206

            length = 0 if file_size == 0 else (end - start + 1)
            ascii_fallback = sf.name.encode("ascii", errors="ignore").decode("ascii").replace('"', "_") or "file"
            quoted_utf8 = urllib.parse.quote(sf.name)
            disp_type = "inline" if inline else "attachment"

            self.send_response(status)
            self.send_header("Content-Type", sf.mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header(
                "Content-Disposition",
                f'{disp_type}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{quoted_utf8}',
            )
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()

            if not send_body or length == 0:
                return

            client_ip = self.client_address[0]
            if not inline and start == 0:
                state.emit("download_start", f"{client_ip} started downloading {sf.name}")

            sent = 0
            try:
                with sf.path.open("rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(CHUNK_SIZE, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        sent += len(chunk)
                        remaining -= len(chunk)
                with state.lock:
                    state.bytes_sent += sent
                    if not inline and (start + sent) >= file_size:
                        sf.downloads += 1
                if not inline and (start + sent) >= file_size:
                    state.emit("download_done", f"{client_ip} downloaded {sf.name} ({format_bytes(file_size)})")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _handle_sse(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            q = state.subscribe()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while not state.shutdown_event.is_set():
                    try:
                        msg = q.get(timeout=15)
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                state.unsubscribe(q)

        def _handle_upload(self, direction: str) -> None:
            ctype = self.headers.get("Content-Type", "")
            clen = int(self.headers.get("Content-Length", "0") or "0")
            if clen <= 0 or "multipart/form-data" not in ctype.lower():
                self._send_json({"error": "Expected multipart file upload."}, 400)
                return

            client_ip = self.client_address[0]
            saved: List[Dict[str, Any]] = []
            parser = StreamMultipartParser(self.rfile, ctype, clen)

            def save_part(raw_name: str, chunk_iter):
                clean = sanitize_filename(raw_name)
                dest = unique_dest_path(state.receive_dir, clean)
                tmp = dest.with_name(dest.name + ".beamlan.tmp")
                written = 0
                if direction == "inbound":
                    state.emit("upload_start", f"{client_ip} is sending {clean}")
                try:
                    with tmp.open("wb") as out:
                        for chunk in chunk_iter:
                            out.write(chunk)
                            written += len(chunk)
                    os.replace(tmp, dest)
                    sf = state.add_file(str(dest), direction=direction, quiet=True)
                    with state.lock:
                        state.bytes_received += written
                    saved.append(sf.to_dict(include_path=(direction == "outbound")))
                    verb = "Added" if direction == "outbound" else "Received"
                    state.emit("files_changed", f"{verb} {sf.name} ({format_bytes(written)})")
                except Exception:
                    if tmp.exists():
                        try:
                            tmp.unlink()
                        except OSError:
                            pass
                    raise

            try:
                parser.iter_files(save_part)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, 400)
                return
            except OSError as exc:
                self._send_json({"error": f"Disk write failed: {exc}"}, 500)
                return

            if not saved:
                self._send_json({"error": "No file received."}, 400)
                return
            self._send_json({"ok": True, "files": saved}, 201)

        def do_HEAD(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            if path.startswith("/api/files/"):
                parts = path.split("/")
                if len(parts) == 5 and parts[4] in ("download", "preview"):
                    role = self._auth_role(query)
                    if role not in ("host", "guest"):
                        self.send_error(403)
                        return
                    sf = state.files.get(parts[3])
                    if not sf:
                        self.send_error(404)
                        return
                    self._serve_file_stream(sf, inline=(parts[4] == "preview"), send_body=False)
                    return
            self.send_error(404)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            # Public static assets (manifest, icons, CSS, JS, service worker)
            if path.startswith("/static/"):
                self._serve_static(path[len("/static/"):], cache=True)
                return
            if path == "/manifest.webmanifest":
                self._serve_static("manifest.webmanifest", cache=False)
                return
            if path == "/sw.js":
                self._serve_static("sw.js", cache=False)
                return

            # Host dashboard entry
            if path == "/host":
                key = query.get("key", [""])[0]
                if not self._is_loopback():
                    self.send_error(403)
                    return
                cookies = self._parse_cookies()
                if not (
                    hmac.compare_digest(key, state.host_key)
                    or hmac.compare_digest(cookies.get("beam_host", ""), state.host_key)
                ):
                    self.send_error(403)
                    return
                html = (STATIC_DIR / "index.html").read_bytes()
                hdrs = [("Set-Cookie", f"beam_host={state.host_key}; HttpOnly; SameSite=Strict; Path=/")]
                self._send_bytes(html, "text/html; charset=utf-8", cache=False, extra_headers=hdrs)
                return

            # Guest token entry (e.g. /a7k29x)
            if re.fullmatch(r"/[a-z0-9]{4,16}/?", path):
                tok = path.strip("/")
                if hmac.compare_digest(tok, state.token):
                    html = (STATIC_DIR / "index.html").read_bytes()
                    hdrs = [("Set-Cookie", f"beam_tok={state.token}; HttpOnly; SameSite=Lax; Path=/")]
                    self._send_bytes(html, "text/html; charset=utf-8", cache=False, extra_headers=hdrs)
                    return
                self._send_bytes(
                    b"<!doctype html><meta name='viewport' content='width=device-width,initial-scale=1'>"
                    b"<body style='font-family:sans-serif;background:#0b1120;color:#e2e8f0;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center;padding:24px'>"
                    b"<div><h2>Link Expired</h2><p style='color:#94a3b8'>Scan the latest QR code on the sender's BeamLAN screen.</p></div></body>",
                    "text/html; charset=utf-8",
                    status=404,
                )
                return

            # Root path redirect for localhost convenience vs guest landing
            if path == "/":
                self._send_bytes(
                    b"<!doctype html><meta name='viewport' content='width=device-width,initial-scale=1'>"
                    b"<body style='font-family:sans-serif;background:#0b1120;color:#e2e8f0;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center;padding:24px'>"
                    b"<div><h2>BeamLAN</h2><p style='color:#94a3b8'>Scan the QR code on the host computer to connect securely over local Wi-Fi.</p></div></body>",
                    "text/html; charset=utf-8",
                )
                return

            # Authenticated APIs
            role = self._auth_role(query)

            if path == "/api/state":
                if role == "guest_locked":
                    self._send_json({"role": "guest_locked", "pin_required": True, "host_name": platform.node() or "Desktop"})
                    return
                if role not in ("host", "guest"):
                    self._send_json({"error": "Unauthorized. Scan the QR code to connect."}, 401)
                    return
                self._send_json(state.snapshot(role))
                return

            if path == "/api/qr.svg":
                if role not in ("host", "guest"):
                    self.send_error(403)
                    return
                svg = qr_to_svg(state.share_url()).encode("utf-8")
                self._send_bytes(svg, "image/svg+xml", cache=False)
                return

            if path == "/api/events":
                if role not in ("host", "guest"):
                    self.send_error(403)
                    return
                self._handle_sse()
                return

            if path.startswith("/api/files/"):
                parts = path.split("/")
                if len(parts) == 5 and parts[4] in ("download", "preview"):
                    if role not in ("host", "guest"):
                        self._send_json({"error": "Unauthorized"}, 403)
                        return
                    sf = state.files.get(parts[3])
                    if not sf:
                        self._send_json({"error": "File not found"}, 404)
                        return
                    self._serve_file_stream(sf, inline=(parts[4] == "preview"), send_body=True)
                    return

            self.send_error(404)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            role = self._auth_role(query)

            if path == "/api/auth/pin":
                if role not in ("guest_locked", "guest", "host"):
                    self._send_json({"error": "Invalid session link."}, 401)
                    return
                try:
                    data = self._read_json()
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, 400)
                    return
                pin = str(data.get("pin", "")).strip()
                with state.lock:
                    ok = (state.pin is None) or hmac.compare_digest(pin, state.pin)
                    sig = state.sign_pin_cookie(state.token)
                if not ok:
                    self._send_json({"error": "Incorrect PIN."}, 403)
                    return
                self._send_json(
                    {"ok": True},
                    extra_headers=[("Set-Cookie", f"beam_pin={sig}; HttpOnly; SameSite=Lax; Path=/")],
                )
                return

            if path == "/api/upload":
                if role == "host":
                    self._handle_upload(direction="outbound")
                    return
                if role == "guest":
                    if not state.allow_uploads:
                        self._send_json({"error": "Uploads are disabled by the host."}, 403)
                        return
                    self._handle_upload(direction="inbound")
                    return
                self._send_json({"error": "Unauthorized"}, 403)
                return

            # Host-only control APIs
            if role != "host":
                self._send_json({"error": "Host access required."}, 403)
                return

            if path == "/api/host/add-path":
                try:
                    data = self._read_json()
                    raw_path = str(data.get("path", "")).strip().strip('"')
                    sf = state.add_file(raw_path, direction="outbound")
                    self._send_json({"ok": True, "file": sf.to_dict(include_path=True)}, 201)
                except (FileNotFoundError, ValueError) as exc:
                    self._send_json({"error": str(exc)}, 400)
                return

            if path == "/api/host/pick-files":
                picked = pick_files_native()
                added = []
                for p in picked:
                    try:
                        added.append(state.add_file(p, direction="outbound").to_dict(include_path=True))
                    except OSError:
                        pass
                self._send_json({"ok": True, "added": added})
                return

            if path == "/api/host/rotate":
                tok = state.rotate_token()
                self._send_json({"ok": True, "token": tok, "share_url": state.share_url()})
                return

            if path == "/api/host/pin":
                try:
                    data = self._read_json()
                    pin = state.set_pin(data.get("pin"))
                    self._send_json({"ok": True, "pin_required": bool(pin)})
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, 400)
                return

            if path == "/api/host/interface":
                try:
                    data = self._read_json()
                    ip = state.set_selected_ip(str(data.get("ip", "")))
                    self._send_json({"ok": True, "selected_ip": ip, "share_url": state.share_url()})
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, 400)
                return

            if path == "/api/host/open-received":
                ok = open_folder_native(state.receive_dir)
                self._send_json({"ok": ok, "path": str(state.receive_dir)})
                return

            if path == "/api/host/shutdown":
                self._send_json({"ok": True})
                state.shutdown_event.set()
                if state._server is not None:
                    threading.Thread(target=state._server.shutdown, daemon=True).start()
                return

            self.send_error(404)

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            if self._auth_role(query) != "host":
                self._send_json({"error": "Host access required."}, 403)
                return
            if path.startswith("/api/files/"):
                file_id = path.split("/")[3]
                ok = state.remove_file(file_id)
                self._send_json({"ok": ok}, 200 if ok else 404)
                return
            self.send_error(404)

    return BeamHandler


class _BeamHTTPServer(http.server.ThreadingHTTPServer):
    """ThreadingHTTPServer that avoids Windows SO_REUSEADDR port hijacking."""

    # On Windows, SO_REUSEADDR allows binding to a port already in use by another
    # listener, which causes ERR_EMPTY_RESPONSE when connections hit the other process.
    allow_reuse_address = platform.system() != "Windows"


def create_server(state: BeamState, host: str = "0.0.0.0", preferred_ports: Optional[List[int]] = None) -> http.server.ThreadingHTTPServer:
    ports = preferred_ports if preferred_ports is not None else [state.port, 8081, 8888, 9000, 0]
    handler = _make_handler(state)
    last_err: Optional[OSError] = None
    for p in ports:
        try:
            srv = _BeamHTTPServer((host, p), handler)
            srv.daemon_threads = True
            state.port = srv.server_address[1]
            state._server = srv
            return srv
        except OSError as exc:
            last_err = exc
    raise RuntimeError(f"Could not bind local server port: {last_err}")
