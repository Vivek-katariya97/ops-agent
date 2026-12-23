"""Score the agent on the 50 tasks with a real LLM.

    python -m evals.run              # continue where the last run stopped
    python -m evals.run --fresh      # start again

A task takes several LLM calls and free tiers have daily limits, so finished tasks are
saved. If the LLM is unavailable the task is retried, and the run stops if that keeps happening.
Wrong answers are never retried.
"""

import argparse
import asyncio
import json
import os
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.rate_limiters import InMemoryRateLimiter
from openai import OpenAIError

from evals.scoring import score, snapshot
from evals.tasks import Task, build
from ops_agent import database
from ops_agent.agent import as_text, make_model, open_agent

RESULTS = Path("evals/results.json")
REPORT = Path("evals/RESULTS.md")
ATTEMPTS, RETRY_SECONDS = 6, 60  # only for LLM outages, never for wrong answers


async def run_task(agent, task: Task, db) -> dict:
    before, started, proposed = snapshot(db), time.perf_counter(), []
    pending = await agent.ask(task.id, task.prompt)
    while pending:
        proposed += pending
        pending = await agent.decide(task.id, {change["id"]: task.approve for change in pending})
    messages = await agent.messages(task.id)
    answer = as_text(messages[-1].content)
    return {
        "kind": task.kind, "prompt": task.prompt, "answer": answer, "proposed": proposed,
        "problems": score(task, before, snapshot(db), proposed, answer),
        "model_calls": sum(m.type == "ai" for m in messages),
        "seconds": round(time.perf_counter() - started, 1),
    }


def report(results: dict, total: int, model: str) -> str:
    groups = defaultdict(list)
    for result in results.values():
        groups[result["kind"]].append(not result["problems"])
    passed, done = sum(map(sum, groups.values())), len(results)
    lines = [f"Model: `{model}`. Tasks finished: {done} of {total}.\n", "| Task type | Passed |", "|---|---|"]
    lines += [f"| {kind.replace('_', ' ').capitalize()} | {sum(v)}/{len(v)} |" for kind, v in groups.items()]
    lines += [f"| **All** | **{passed}/{done} ({passed / done:.0%})** |", ""]
    lines += [f"- `{name}`: {'; '.join(r['problems'])}" for name, r in results.items() if r["problems"]]
    return "\n".join(lines) + "\n"


async def main():
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--seed", type=int, default=7, help="another seed gives different orders and answers")
    parser.add_argument("--rpm", type=float, default=10, help="LLM calls per minute, to stay under free limits")
    args = parser.parse_args()
    model_name = os.getenv("LLM_MODEL", "fast")
    saved = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() and not args.fresh else {}
    if saved and saved["model"] != model_name:
        raise SystemExit(f"Saved results are for '{saved['model']}'. Use --fresh to replace them.")
    if saved and saved.get("seed", 7) != args.seed:
        raise SystemExit("Saved results are for another seed. Use --fresh to replace them.")
    results = saved.get("tasks", {})
    # The gateway must not answer from its cache, or a rerun would measure nothing.
    model = make_model(
        default_headers={"Cache-Control": "no-store"},
        rate_limiter=InMemoryRateLimiter(requests_per_second=args.rpm / 60, check_every_n_seconds=0.2),
    )

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        tasks = build(database.create(Path(folder) / "base.db", args.seed))
        for task in tasks:
            if task.id in results:
                continue
            for attempt in range(ATTEMPTS):
                failure = None
                # Every attempt starts from the same data, so a half-finished one leaves nothing behind.
                db = database.create(Path(folder) / f"{task.id}-{attempt}.db", args.seed)
                async with open_agent(model, db) as agent:
                    try:
                        results[task.id] = await run_task(agent, task, db)
                    except OpenAIError as e:
                        failure = e
                if not failure:
                    break
                print(f"WAIT  {task.id}: {failure}", flush=True)
                if attempt < ATTEMPTS - 1:
                    await asyncio.sleep(RETRY_SECONDS)
            if failure:
                print(f"Stopped at {task.id} because the LLM kept failing. Run again later to continue.")
                break
            data = {"model": model_name, "seed": args.seed, "tasks": results}
            RESULTS.write_text(json.dumps(data, indent=2), encoding="utf-8")
            print(f"{'PASS' if not results[task.id]['problems'] else 'FAIL'}  {task.id}", flush=True)
    if not results:
        raise SystemExit("No task was finished, so there is nothing to report.")
    REPORT.write_text(report(results, len(tasks), model_name), encoding="utf-8")
    print("\n" + REPORT.read_text(encoding="utf-8"))
    if len(results) < len(tasks):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
