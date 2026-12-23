"""Score the agent on the 50 tasks with a real LLM.

    python -m evals.run              # continue where the last run stopped
    python -m evals.run --fresh      # start again

A task takes several LLM calls and free tiers have daily limits, so finished tasks are
saved and an LLM failure stops the run instead of being counted as a wrong answer.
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
from openai import OpenAIError

from evals.scoring import score, snapshot
from evals.tasks import Task, build
from ops_agent import database
from ops_agent.agent import as_text, make_model, open_agent

RESULTS = Path("evals/results.json")
REPORT = Path("evals/RESULTS.md")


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
    args = parser.parse_args()
    model_name = os.getenv("LLM_MODEL", "fast")
    saved = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() and not args.fresh else {}
    if saved and saved["model"] != model_name:
        raise SystemExit(f"Saved results are for '{saved['model']}'. Use --fresh to replace them.")
    results = saved.get("tasks", {})
    # The gateway must not answer from its cache, or a rerun would measure nothing.
    model = make_model(default_headers={"Cache-Control": "no-store"})

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        tasks = build(database.create(Path(folder) / "base.db"))
        for task in tasks:
            if task.id in results:
                continue
            db = database.create(Path(folder) / f"{task.id}.db")  # every task starts from the same data
            failure = None
            async with open_agent(model, db) as agent:
                try:
                    results[task.id] = await run_task(agent, task, db)
                except OpenAIError as e:
                    failure = e
            if failure:
                print(f"Stopped at {task.id}, the LLM failed: {failure}\nRun again later to continue.")
                break
            RESULTS.write_text(json.dumps({"model": model_name, "tasks": results}, indent=2), encoding="utf-8")
            print(f"{'PASS' if not results[task.id]['problems'] else 'FAIL'}  {task.id}", flush=True)
    if not results:
        raise SystemExit("No task was finished, so there is nothing to report.")
    REPORT.write_text(report(results, len(tasks), model_name), encoding="utf-8")
    print("\n" + REPORT.read_text(encoding="utf-8"))
    if len(results) < len(tasks):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
