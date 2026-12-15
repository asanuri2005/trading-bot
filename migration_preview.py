"""Compare local quantity exports without reading credentials or changing state."""
import argparse
from decimal import Decimal
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "aws" / "src"))
from shared import state


def preview(snapshot, approved):
    # Only separately verified, scoped evidence may be supplied as confirmed.
    return state.compare_positions(snapshot.get("confirmed", {}), snapshot["broker"], approved)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="Local JSON with broker and optional confirmed quantities")
    args = parser.parse_args()
    data = json.loads(args.snapshot.read_text(encoding="utf-8-sig"), parse_float=Decimal)
    lines = (ROOT / "watchlist.txt").read_text(encoding="utf-8").splitlines()
    symbols = {line.partition("#")[0].strip().upper() for line in lines}
    print(json.dumps(preview(data, symbols - {""}), indent=2))
