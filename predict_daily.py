"""Generate today's prediction workbook by running the production cells in MatchPredictor.ipynb.

The notebook remains the modeling source of truth; this checked-in CLI is the clean-runner entry point.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import warnings
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_DIR = Path(__file__).resolve().parent
NOTEBOOK_PATH = PROJECT_DIR / "MatchPredictor.ipynb"

# These are the notebook's code-cell indexes (zero-based). They load history, define the
# model and fixture/data helpers, and define the prediction output functions. Analysis,
# backtests, and the interactive daily cell are intentionally not executed.
PIPELINE_CELLS = (1, 2, 4, 5, 6, 7, 8, 10, 11)


def load_local_env() -> None:
    """Load KEY=VALUE lines from a local .env without requiring another dependency."""
    env_path = PROJECT_DIR / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("\"'")
        if key and value:
            os.environ.setdefault(key, value)


def notebook_code_cells() -> list[str]:
    """Read code cells from the notebook's standard JSON representation."""
    if not NOTEBOOK_PATH.exists():
        raise FileNotFoundError(f"Prediction notebook not found: {NOTEBOOK_PATH}")
    notebook = json.loads(NOTEBOOK_PATH.read_text(encoding="utf-8"))
    cells = notebook.get("cells", [])
    code = ["".join(cell.get("source", [])) for cell in cells if cell.get("cell_type") == "code"]
    if max(PIPELINE_CELLS) >= len(code):
        raise RuntimeError("Notebook structure changed; review PIPELINE_CELLS before running.")
    return code


def run_pipeline(target_date: date) -> Path:
    """Execute model definitions, fetch inputs, predict fixtures and write the XLSX."""
    import pandas as pd

    os.chdir(PROJECT_DIR)
    namespace: dict[str, Any] = {"__name__": "__prediction_job__"}
    code_cells = notebook_code_cells()
    for cell_index in PIPELINE_CELLS:
        source = code_cells[cell_index]
        exec(compile(source, f"{NOTEBOOK_PATH.name}:code-cell-{cell_index + 1}", "exec"), namespace)
    # Replace notebook-only absolute paths with portable checkout-relative locations.
    namespace["HL_DATA"] = PROJECT_DIR / "highlightly_data"

    history = namespace["load_data"](n_seasons=5)
    history = namespace["add_extra_leagues"](history)
    history = namespace["add_highlightly"](history)

    params = {"half_life": 240, "prior_k": 6, "train_days": 1100}
    models = namespace["fit_live_models"](history, params, asof=target_date)
    predictions = namespace["run_screener_v2"](
        history, models, target_date=target_date, days_ahead=0, calibrators=None
    )
    if predictions.empty:
        raise RuntimeError(f"No fixtures were predicted for UTC date {target_date}.")

    # Do not silently interpret football-data.co.uk's timezone-unspecified clock values.
    # Its documentation defines Time only as kickoff time; with no timezone, time is NULL.
    # Other sources must carry an explicit UTC offset before their clock is trusted.
    if "Time" in predictions:
        missing = predictions["Time"].isna() | predictions["Time"].astype(str).str.strip().isin(("", "nan", "NaT"))
        if missing.any():
            warnings.warn(
                f"{int(missing.sum())} fixture time(s) are unknown or timezone-unspecified; "
                "they will be blank in the workbook. Review the source timezone before loading.",
                RuntimeWarning,
            )
        predictions.loc[missing, "Time"] = pd.NA

    output = PROJECT_DIR / "predictions" / f"predictions_{target_date.isoformat()}.xlsx"
    output.parent.mkdir(exist_ok=True)
    namespace["save_xlsx"](predictions, output)
    print(f"Wrote {len(predictions)} predictions to {output.relative_to(PROJECT_DIR)}")
    print(f"Prediction run date (UTC): {target_date.isoformat()}")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--date",
        help="UTC date to predict (YYYY-MM-DD); defaults to today's UTC date.",
    )
    args = parser.parse_args()
    try:
        target_date = (
            datetime.strptime(args.date, "%Y-%m-%d").date()
            if args.date
            else datetime.now(timezone.utc).date()
        )
    except ValueError:
        parser.error("--date must use YYYY-MM-DD format")
    load_local_env()
    try:
        run_pipeline(target_date)
    except Exception as exc:
        print(f"Prediction run failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
