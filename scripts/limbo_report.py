#!/usr/bin/env python3
"""Wrapper de `red_pill.cli_limbo` para ejecutarlo desde `scripts/`."""

from red_pill.cli_limbo import main

if __name__ == "__main__":
	raise SystemExit(main())
