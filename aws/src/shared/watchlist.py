"""Pin the existing owner-selected tickers. No screening decisions are made here.

Run this file from a checkout to print the validated SAM Watchlist value.
Whitespace and comments in watchlist.txt are excluded from the CSV digest.
"""
import datetime as dt
import hashlib
import json
from pathlib import Path
import re


REVIEW = Path(__file__).with_name("watchlist_review.json")


def validate(value, review=None):
    """Require the exact CSV and provenance from the packaged review."""
    if review is None:
        review = json.loads(REVIEW.read_text(encoding="utf-8"))
    screened = dt.date.fromisoformat(review.get("screened_on", ""))
    if (screened.isoformat() != review["screened_on"] or screened > dt.date.today()
            or not review.get("source", "").strip() or not review.get("review_record", "").strip()
            or not re.fullmatch("[0-9a-f]{40}", review.get("review_revision", ""))):
        raise ValueError("invalid watchlist review metadata")
    symbols = value.split(",")
    if (len(symbols) != review.get("count") or len(set(symbols)) != len(symbols)
            or any(not re.fullmatch(r"[A-Z][A-Z0-9.-]*", s) for s in symbols)
            or hashlib.sha256(value.encode()).hexdigest() != review.get("sha256")):
        raise ValueError("watchlist differs from the packaged review")
    return symbols


def approved_file(path):
    content = path.read_text(encoding="utf-8-sig")
    review = json.loads(REVIEW.read_text(encoding="utf-8"))
    screened = dt.date.fromisoformat(review["screened_on"])
    if f"{screened:%B} {screened.day}, {screened.year}" not in content:
        raise ValueError("watchlist source date differs from review")
    value = ",".join(s for line in content.splitlines() if (s := line.partition("#")[0].strip()))
    return ",".join(validate(value, review))


if __name__ == "__main__":
    print(approved_file(Path(__file__).resolve().parents[3] / "watchlist.txt"))
