"""CLI launcher for OpenPHE Web Studio (FastAPI + Browser Visualization)."""

from __future__ import annotations

import argparse
import threading
import time
import webbrowser

import uvicorn

from .server import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch OpenPHE Web Studio (Core Engine + Browser UI)")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser window")
    parser.add_argument(
        "--proxy-headers",
        action="store_true",
        help="Trust X-Forwarded-Proto/For headers from a reverse proxy (off by default)",
    )
    parser.add_argument(
        "--forwarded-allow-ips",
        default="",
        help="Comma-separated trusted proxy IPs (or '*') when --proxy-headers is enabled",
    )
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    if not args.no_browser:
        def _open_delayed() -> None:
            time.sleep(1.0)
            webbrowser.open(url)
        threading.Thread(target=_open_delayed, daemon=True).start()

    print(f"OpenPHE Web Studio running at {url} (Press Ctrl+C to stop)", flush=True)
    app = create_app()
    uvicorn_kwargs: dict[str, object] = {
        "host": args.host,
        "port": args.port,
        "log_level": "info",
    }
    if args.proxy_headers:
        uvicorn_kwargs["proxy_headers"] = True
        uvicorn_kwargs["forwarded_allow_ips"] = args.forwarded_allow_ips or "*"
    uvicorn.run(app, **uvicorn_kwargs)


if __name__ == "__main__":
    main()
