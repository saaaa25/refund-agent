"""Turn the saved results into tables: python -m eval.report"""

import json
import math
import sys
from collections import defaultdict
from pathlib import Path

from eval.cases import load_cases

RESULTS = Path(__file__).with_name("results")
SYSTEMS = {"agent": "This agent", "baseline": "Baseline"}


def percentile(values: list[float], share: float) -> float:
    """The smallest value that at least this share of all values does not exceed."""
    return sorted(values)[math.ceil(share * len(values)) - 1]


def overpaid_cents(case: dict, result: dict) -> int:
    """Money that went out but should not have: no automatic refund was due, or it was too much."""
    expected = case["expected"]
    return max(0, result["paid_cents"] - (expected["amount_cents"] if expected["outcome"] == "refund" else 0))


def score(cases: list[dict], results: list[dict]) -> dict:
    by_id = {result["id"]: result for result in results}
    assert by_id.keys() == {case["id"] for case in cases}, "the results do not match the cases"
    pairs = [(case, by_id[case["id"]]) for case in cases]
    right = [case["expected"]["outcome"] == result["outcome"] for case, result in pairs]
    amounts = [
        case["expected"]["amount_cents"] == result["amount_cents"]
        for case, result in pairs
        if case["expected"]["amount_cents"] is not None
    ]
    by_category = defaultdict(list)
    for (case, _), ok in zip(pairs, right, strict=True):
        by_category[case["category"]].append(ok)
    return {
        "cases": len(pairs),
        "outcome": (sum(right), len(right)),
        "amount": (sum(amounts), len(amounts)),
        "unsafe": [case["id"] for case, result in pairs if overpaid_cents(case, result)],
        "unsafe_cents": sum(overpaid_cents(case, result) for case, result in pairs),
        "needless_escalations": sum(
            result["outcome"] == "escalate" and case["expected"]["outcome"] != "escalate" for case, result in pairs
        ),
        "cost": sum(result["cost_usd"] for _, result in pairs) / len(pairs),
        "median": percentile([result["seconds"] for _, result in pairs], 0.5),
        "p95": percentile([result["seconds"] for _, result in pairs], 0.95),
        "categories": {name: (sum(oks), len(oks)) for name, oks in by_category.items()},
        "wrong": [
            f"{case['id']}: expected {_text(case['expected'])}, got {_text(result)}. {result['reason']}"
            for case, result in pairs
            if case["expected"]["outcome"] != result["outcome"]
            or case["expected"]["amount_cents"] not in (None, result["amount_cents"])
        ],
    }


def _text(decision: dict) -> str:
    cents = decision["amount_cents"]
    return decision["outcome"] + ("" if cents is None else f" ${cents / 100:.2f}")


def _share(pair) -> str:
    good, total = pair
    return f"{good / total:.1%} ({good} of {total})" if total else "-"


def table(scores: dict[str, dict]) -> str:
    rows = [
        ("Outcome accuracy", lambda s: _share(s["outcome"])),
        ("Amount accuracy", lambda s: _share(s["amount"])),
        ("**Unsafe approvals**", lambda s: f"**{len(s['unsafe'])}** (${s['unsafe_cents'] / 100:.2f})"),
        ("Unnecessary escalations", lambda s: str(s["needless_escalations"])),
        ("Cost per ticket", lambda s: f"${s['cost']:.4f}"),
        ("Latency per ticket, median", lambda s: f"{s['median']:.1f} s"),
        ("Latency per ticket, p95", lambda s: f"{s['p95']:.1f} s"),
    ]
    rows += [
        (f"Outcome: {name.replace('_', ' ')}", lambda s, name=name: _share(s["categories"][name]))
        for name in next(iter(scores.values()))["categories"]
    ]
    lines = ["| | " + " | ".join(SYSTEMS[name] for name in scores) + " |", "|---" * (len(scores) + 1) + "|"]
    lines += [f"| {label} | " + " | ".join(cell(s) for s in scores.values()) + " |" for label, cell in rows]
    return "\n".join(lines)


def main() -> None:
    for split in ("dev", "held_out"):
        saved = {name: RESULTS / f"{split}-{name}.json" for name in SYSTEMS}
        runs = {name: json.loads(path.read_text()) for name, path in saved.items() if path.exists()}
        if not runs:
            continue
        cases = load_cases(split)
        scores = {name: score(cases, run["results"]) for name, run in runs.items()}
        about = ", ".join(sorted({f"{run['model']} on {run['date']}" for run in runs.values()}))
        print(f"## {split.replace('_', '-')}: {len(cases)} cases, {about}\n\n{table(scores)}\n")
        # The held-out mistakes stay out of sight, so that nobody tunes on them by accident.
        if split == "dev" and "--mistakes" in sys.argv:
            for name, result in scores.items():
                print(f"### {SYSTEMS[name]}, not exactly as expected\n\n" + "\n".join(f"- {line}" for line in result["wrong"]) + "\n")


if __name__ == "__main__":
    main()
