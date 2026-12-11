"""Run the API:  python -m api [--host 0.0.0.0] [--port 8000]

psycopg's async driver needs a selector event loop; on Windows asyncio defaults to the Proactor loop,
so we start uvicorn on an explicit SelectorEventLoop (harmless on Linux/macOS).
"""
from __future__ import annotations

import argparse
import asyncio
import sys

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m api")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args()
    config = uvicorn.Config("api.main:app", host=args.host, port=args.port, log_level=args.log_level,
                            proxy_headers=True, forwarded_allow_ips="127.0.0.1")
    server = uvicorn.Server(config)
    if sys.platform == "win32":
        asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(server.serve())


if __name__ == "__main__":
    main()
