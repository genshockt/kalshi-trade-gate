#!/usr/bin/env python3
"""Entry point: python3 order_gate.py --ticker T --side yes --count 5 --price 80 ..."""
import sys

from trade_gate.cli import main

if __name__ == "__main__":
    sys.exit(main())
