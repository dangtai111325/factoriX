"""Run one appliance HTTP or HTTPS listener and report its actual shutdown result."""
from __future__ import annotations

import argparse
import signal

import uvicorn


def serve(config: uvicorn.Config) -> int:
    server = uvicorn.Server(config)
    terminated = False

    def on_term(*_: object) -> None:
        nonlocal terminated
        # Uvicorn restores this handler and replays SIGTERM after ASGI shutdown.
        # Keep control until we have checked the lifespan result.
        terminated = True

    previous = signal.signal(signal.SIGTERM, on_term)
    try:
        server.run()
    finally:
        signal.signal(signal.SIGTERM, previous)

    if not terminated or not server.started or server.force_exit:
        return 1
    lifespan = server.lifespan
    return int(lifespan.error_occurred or lifespan.shutdown_failed)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--ssl-certfile")
    parser.add_argument("--ssl-keyfile")
    args = parser.parse_args()
    if bool(args.ssl_certfile) != bool(args.ssl_keyfile):
        parser.error("TLS requires both certificate and key")
    return serve(uvicorn.Config(
        "factorix.transport.app:app",
        host="0.0.0.0",
        port=args.port,
        ssl_certfile=args.ssl_certfile,
        ssl_keyfile=args.ssl_keyfile,
        lifespan="on",
        proxy_headers=False,  # Trust the appliance listener, never a client-supplied HTTPS scheme.
    ))


if __name__ == "__main__":
    raise SystemExit(main())
