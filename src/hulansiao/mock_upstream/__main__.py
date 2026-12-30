"""``python -m hulansiao.mock_upstream``: serve the Local Mock Upstream on a local port."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from hulansiao.core.errors import HulansiaoError
from hulansiao.mock_upstream.server import DEFAULT_HOST, run

#: Exit status after Ctrl-C, as shells report a SIGINT.
INTERRUPTED = 130


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hulansiao.mock_upstream",
        description="Serve wire-compatible mock provider APIs for closed-loop tests and "
        "offline demos. Point hulansiao at it with HULANSIAO_MOCK_UPSTREAM=<printed URL>.",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="address to bind (%(default)s)")
    parser.add_argument("--port", type=int, default=0, help="port to bind; 0 picks a free one")
    parser.add_argument(
        "--data-dir", type=Path, default=None, help="fixture directory, e.g. llm/<model>.txt"
    )
    args = parser.parse_args(argv)
    try:
        run(args.host, args.port, data_dir=args.data_dir)
    except HulansiaoError as error:
        sys.stderr.write(f"error: {error.message}\n")
        if error.hint:
            sys.stderr.write(f"hint: {error.hint}\n")
        return error.exit_code
    except KeyboardInterrupt:  # uvicorn re-raises Ctrl-C after a graceful shutdown
        return INTERRUPTED
    return 0


if __name__ == "__main__":
    sys.exit(main())
