"""Run: uv run python scripts/legacy/cli.py {manifest|extract|validate|dry-run|import|reconcile}."""

import sys

from procurement.legacy.cli import main

if __name__ == "__main__":
    sys.exit(main())
