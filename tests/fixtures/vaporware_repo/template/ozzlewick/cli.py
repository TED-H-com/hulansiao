"""Command line entry point for Ozzlewick."""

import sys

from ozzlewick.engine import Engine
from ozzlewick.market import analyze_market


def main() -> None:
    ticker = sys.argv[1] if len(sys.argv) > 1 else "BRMB"
    signal = analyze_market(ticker)
    print(Engine().run_task(f"rebalance {signal['ticker']}"))


if __name__ == "__main__":
    main()
