"""Replay the public Studio fixture against this checkout's Core math."""
from dataclasses import asdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from pulsecli.attendance import calculate_safety
from pulsecli.forecast import calculate_forecast, calculate_scenario

FUNCTIONS = {
    "safety": calculate_safety,
    "forecast": calculate_forecast,
    "scenario": calculate_scenario,
}


def main():
    fixture = ROOT / "studio" / "tests" / "parity.json"
    cases = json.loads(fixture.read_text(encoding="utf-8"))["cases"]
    if len(cases) != 1199:
        raise ValueError(f"Expected 1199 cases, found {len(cases)}")
    invalid = 0
    for index, row in enumerate(cases, 1):
        function = FUNCTIONS[row["fn"]]
        try:
            result = asdict(function(*row["args"]))
        except ValueError:
            if row.get("invalid") is not True:
                raise
            invalid += 1
        else:
            if "result" not in row or json.dumps(result, sort_keys=True) != json.dumps(
                row["result"], sort_keys=True
            ):
                raise AssertionError(f"Case {index} differs in {row['fn']}")
    print(f"{len(cases)} cases matched Core, including {invalid} expected rejections.")


if __name__ == "__main__":
    main()

