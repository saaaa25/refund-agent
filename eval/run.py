"""Run the evaluation with the real model. Costs money.

python -m eval.run --split dev --system agent baseline
"""

import argparse
import json
import os
from datetime import UTC, datetime

from eval import report
from eval.agent import run_agent
from eval.baseline import run_baseline
from eval.cases import load_cases, load_into
from refund_agent.app.worker import model_from_env
from world import open_world


def save(split: str, system: str, now: datetime, results: list[dict]) -> None:
    # The names the API reported, not the one we asked for.
    model_name = ", ".join(sorted({result["model"] for result in results if result["model"]}))
    run = {"model": model_name, "date": now.date().isoformat(), "results": results}
    report.RESULTS.mkdir(exist_ok=True)
    (report.RESULTS / f"{split}-{system}.json").write_text(json.dumps(run, indent=1) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "held_out"], required=True)
    parser.add_argument("--system", nargs="+", choices=list(report.SYSTEMS), default=list(report.SYSTEMS))
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    model = model_from_env(os.environ | {"MODEL_PROVIDER": "anthropic"})
    cases, now = load_cases(args.split), datetime.now(UTC)
    if (now.hour, now.minute) >= (23, 30):
        raise SystemExit("Some cases sit exactly on the return window, which moves at midnight UTC. Run this later.")
    for system in args.system:
        if system == "agent":
            with open_world(os.environ["APP_TEST_DATABASE_URL"], os.environ["PAYMENTS_TEST_DATABASE_URL"]) as world:
                load_into(world.app, world.payments, cases, now)
                results = run_agent(world, cases, model, args.workers)
                # Save first: a failed check must not throw away a run that was paid for.
                save(args.split, system, now, results)
                world.assert_invariants()
        else:
            results = run_baseline(cases, model.client, model.name, now, args.workers)
            save(args.split, system, now, results)
        print(f"{system}: {len(results)} cases, ${sum(result['cost_usd'] for result in results):.2f}")
    print()
    report.main()


if __name__ == "__main__":
    main()
