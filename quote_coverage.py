"""Measure the quote-driven fallback rate on a local export of pre-cutoff IEX prints."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "aws" / "src"))
from shared import experiment as exp, portfolio, watchlist
from signal_handler import print_window


def measure(rows, symbols):
    """Require one explicit last print or null per symbol on every session."""
    days, unusable = set(), Counter()
    missing = stale = fallback = 0
    for row in rows:
        date, prints = row["date"], row["trades"]
        if date in days or set(prints) != set(symbols):
            raise ValueError("duplicate session or incomplete universe")
        days.add(date)
        session = exp.session(row)
        start, cutoff = print_window(session)
        if session.opening >= cutoff:
            raise ValueError("invalid session window")
        affected = False
        for symbol, trade in prints.items():
            if trade is None:
                missing += 1
            else:
                stamp = exp.print_time(trade)
                if stamp > cutoff or not portfolio.positive(trade["p"]):
                    raise ValueError(f"{date} {symbol}: need last valid trade at or before cutoff")
                if stamp >= start:
                    continue
                stale += 1
            unusable[symbol] += 1
            affected = True
        fallback += int(affected)
    if not days:
        raise ValueError("empty coverage export")
    return dict(first=min(days), last=max(days), sessions=len(days), symbols=len(symbols),
                quote_fallback_sessions=fallback, quote_fallback_fraction=fallback / len(days),
                stale=stale, missing=missing, unusable_by_symbol=dict(unusable.most_common()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    data = json.loads(parser.parse_args().export.read_text(encoding="utf-8"))
    if data.get("feed") != "iex":
        parser.error("expected an IEX export")
    symbols = watchlist.approved_file(ROOT / "watchlist.txt").split(",")
    print(json.dumps(measure(data["sessions"], symbols), indent=2))


if __name__ == "__main__":
    main()
