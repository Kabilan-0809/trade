"""Start the read-only API on the loopback interface only.

    python -m trader_api [--port 8765]

There is deliberately no --host option: the API must not be reachable from
other machines.
"""

import argparse

HOST = "127.0.0.1"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="trader_api", description=__doc__)
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    if not 1024 <= args.port <= 65535:
        ap.error("port must be 1024-65535")
    import uvicorn
    uvicorn.run("trader_api.app:app", host=HOST, port=args.port, log_level="warning",
                proxy_headers=False, server_header=False)


if __name__ == "__main__":
    main()
