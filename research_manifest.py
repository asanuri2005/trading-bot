"""Local provenance for daily-close evaluations, including uncommitted source."""
import hashlib
import json
from pathlib import Path
import subprocess

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent


def strategy_settings(strategy):
    """Save actual defaults as well as CLI overrides, including ensemble members."""
    settings = {k: v for k, v in vars(strategy).items()
                if isinstance(v, (str, int, float, bool, type(None)))}
    settings["name"] = strategy.name
    if hasattr(strategy, "members"):
        settings["members"] = [strategy_settings(member) for member in strategy.members]
    if hasattr(strategy, "meta"):
        model = json.dumps(strategy.meta, sort_keys=True).encode()
        settings["model_sha256"] = hashlib.sha256(model).hexdigest()
        settings["feature_version"] = strategy.meta.get("feature_version", "rsi-v1")
    return settings


def write_manifest(out, prices, cost_bps, parameters, *, filename="manifest.json", **extra):
    """Fingerprint exact dated close series and code, without recording Git remotes."""
    from strategies import FEATURE_VERSION

    try:
        revision = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        revision = "unavailable"
    sources = ["strategies.py", "ml_rank.py", "ml_train.py", "portfolio_backtest.py",
               "combined_backtest.py", "aws/src/executor_handler.py", "backtest.py", "compare.py", "data_loader.py", "research_manifest.py",
               "aws/src/shared/portfolio.py"]
    windows, hashes = {}, {}
    for symbol, frame in sorted(prices.items()):
        windows[symbol] = dict(first=str(frame.index.min()), last=str(frame.index.max()), rows=len(frame))
        series = frame["close"].to_csv(lineterminator="\n", float_format="%.17g")
        hashes[symbol] = hashlib.sha256(series.encode()).hexdigest()
    record = dict(code_revision=revision, universe=sorted(prices), data_window=windows,
                  data_sha256=hashes, cost_bps=cost_bps, parameters=parameters,
                  feature_version=FEATURE_VERSION, pandas=pd.__version__, numpy=np.__version__,
                  source_sha256={name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                                 for name in sources},
                  calendar_policy="dated closes, union after common inception, reject gaps",
                  execution_timing="decision at close, trade next session close, earn subsequent moves")
    record.update(extra)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(record, sort_keys=True, allow_nan=False, indent=2, default=str)
    (out / filename).write_text(encoded + "\n", encoding="utf-8")
    return json.loads(encoded)
