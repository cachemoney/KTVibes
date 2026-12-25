"""Run a temporary Cloudflare Tunnel (Quick Tunnel or Named Tunnel) for KTVibes.

Writes the active public `/remote` URL into `<cache>/remote-url` (or `KTVIBES_REMOTE_URL_FILE`)
so the running KTVibes server broadcasts the new QR code live without a restart, and clears it
on shutdown. Uses only the Python standard library.
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
REMOTE_URL_FILE = "remote-url"
TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com\b", re.IGNORECASE)
REGISTERED_RE = re.compile(r"registered tunnel connection", re.IGNORECASE)


def normalize_public_url(raw: str) -> str:
    url = raw.strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return url if url.endswith("/remote") else url + "/remote"


def resolve_url_file(override: str | None = None) -> Path:
    if override and override.strip():
        return Path(override.strip())
    configured = os.environ.get("KTVIBES_REMOTE_URL_FILE", "").strip()
    if configured:
        return Path(configured)
    cache = Path(os.environ.get("KTVIBES_CACHE", ROOT / "cache"))
    return cache / REMOTE_URL_FILE


def write_url_file(path: Path, url: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".remote-url-", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"{url}\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def clear_url_file(path: Path, expected: str | None = None) -> None:
    try:
        if expected is not None:
            current = path.read_text(encoding="utf-8").strip()
            if current != expected:
                return
        path.unlink()
    except OSError:
        pass


def build_command(
    cloudflared_bin: str,
    port: int,
    token: str | None,
    protocol: str | None,
) -> tuple[list[str], dict[str, str]]:
    cmd = [cloudflared_bin, "tunnel", "--no-autoupdate"]
    if protocol:
        cmd.extend(["--protocol", protocol])
    if token:
        # Pass the tunnel token via environment so it does not appear in process argv / ps.
        cmd.append("run")
        env = {**os.environ, "TUNNEL_TOKEN": token}
    else:
        cmd.extend(["--url", f"http://127.0.0.1:{port}"])
        env = dict(os.environ)
    return cmd, env


def _resolve_binary(cloudflared_bin: str) -> str | None:
    candidate = Path(cloudflared_bin)
    if candidate.parent != Path(".") and candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return shutil.which(cloudflared_bin)


def run_tunnel(
    port: int,
    url_file: Path,
    *,
    token: str | None = None,
    public_url: str | None = None,
    protocol: str | None = None,
    cloudflared_bin: str = "cloudflared",
) -> int:
    binary = _resolve_binary(cloudflared_bin)
    if not binary:
        print(
            f"ERROR: '{cloudflared_bin}' not found on PATH.\n"
            "Install cloudflared first:\n"
            "  Ubuntu/Debian (or LXC): run deploy/tunnel/install-tunnel.sh as root\n"
            "  macOS: brew install cloudflared\n"
            "  Arch Linux: sudo pacman -S cloudflared",
            file=sys.stderr,
            flush=True,
        )
        return 127

    token = token.strip() if token else None
    normalized_public = ""
    if token:
        normalized_public = normalize_public_url(public_url or "")
        if not normalized_public:
            print(
                "ERROR: Named tunnel mode (--token / CLOUDFLARED_TUNNEL_TOKEN) requires "
                "a valid public URL via --public-url or KTVIBES_TUNNEL_URL "
                "(e.g. https://ktv.example.com).",
                file=sys.stderr,
                flush=True,
            )
            return 2

    cmd, env = build_command(binary, port, token, protocol.strip() if protocol else None)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
    )

    stopping = False
    active_url = ""

    def handle_signal(signum, frame):
        nonlocal stopping
        stopping = True
        if proc.poll() is None:
            proc.terminate()

    old_int = signal.signal(signal.SIGINT, handle_signal)
    old_term = signal.signal(signal.SIGTERM, handle_signal)

    try:
        if proc.stdout is not None:
            for line in proc.stdout:
                print(line, end="", flush=True)
                if active_url:
                    continue
                if token:
                    if REGISTERED_RE.search(line):
                        active_url = normalized_public
                        write_url_file(url_file, active_url)
                        print(f"Tunnel active: {active_url} (wrote {url_file})", flush=True)
                else:
                    match = TRYCLOUDFLARE_RE.search(line)
                    if match:
                        candidate_url = normalize_public_url(match.group(0))
                        if candidate_url:
                            active_url = candidate_url
                            write_url_file(url_file, active_url)
                            print(f"Tunnel active: {active_url} (wrote {url_file})", flush=True)
        proc.wait()
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if active_url:
            clear_url_file(url_file, expected=active_url)
            print(f"Tunnel stopped: cleared {url_file}", flush=True)

    return 0 if stopping else (proc.returncode or 0)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="ktvibes tunnel",
        description="Expose KTVibes over HTTPS via cloudflared and update the TV QR code live.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("KTVIBES_PORT", "8765")),
        help="Local KTVibes port (default: KTVIBES_PORT or 8765).",
    )
    parser.add_argument(
        "--url-file",
        default=None,
        help="File storing the active remote URL (default: KTVIBES_REMOTE_URL_FILE or <cache>/remote-url).",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("CLOUDFLARED_TUNNEL_TOKEN") or os.environ.get("TUNNEL_TOKEN"),
        help="Optional Cloudflare Named Tunnel token (default: CLOUDFLARED_TUNNEL_TOKEN or TUNNEL_TOKEN).",
    )
    parser.add_argument(
        "--public-url",
        default=os.environ.get("KTVIBES_TUNNEL_URL"),
        help="Public HTTPS URL for Named Tunnel mode (default: KTVIBES_TUNNEL_URL).",
    )
    parser.add_argument(
        "--protocol",
        default=os.environ.get("KTVIBES_TUNNEL_PROTOCOL"),
        help="Optional cloudflared transport protocol, e.g. http2 or quic (default: KTVIBES_TUNNEL_PROTOCOL).",
    )
    parser.add_argument(
        "--cloudflared",
        default="cloudflared",
        help="Path or name of the cloudflared binary (default: cloudflared).",
    )
    args = parser.parse_args(argv)
    code = run_tunnel(
        port=args.port,
        url_file=resolve_url_file(args.url_file),
        token=args.token,
        public_url=args.public_url,
        protocol=args.protocol,
        cloudflared_bin=args.cloudflared,
    )
    if code != 0:
        sys.exit(code)


if __name__ == "__main__":
    main()
