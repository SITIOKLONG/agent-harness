"""Trusted CPU example: fit y=x on grouped synthetic signals, score held-out signals."""

import ast
import json
import math
import os
import random
import sys
import time
from pathlib import Path


def samples(group, seed):
    rng = random.Random(f"{group}:{seed}")
    return [rng.uniform(-2, 2) for _ in range(24)]


def run(job):
    cpu = int(job["slot"].removeprefix("cpu-"))
    os.sched_setaffinity(0, {cpu})
    if job["action"] == "evaluate":
        gain = float(Path(job["checkpoint"]).read_text())
        held_out = json.loads(Path(job["split"]).read_text())
        cases = []
        for case in job["cases"]:
            noise = {"nominal": 0, "stress": 0.05, "diagnostic": 0.2}[case["group"]]
            oracle = job["channel"] == "ideal-information"
            errors = [
                abs(gain * (x if oracle else x + noise * math.sin(i)) - x)
                for group in held_out
                for i, x in enumerate(samples(group, case["seed"]))
            ]
            cases.append(
                {
                    "id": case["id"],
                    "completed": True,
                    "cause": "",
                    "metrics": {
                        "negative_mae": -sum(errors) / len(errors),
                        "peak_error": max(errors),
                    },
                }
            )
        return {"cases": cases}
    if job["action"] in ("preflight", "release"):
        return {"idle": True, "hardware": "one-local-cpu", "inference_parity": True}
    if job["action"] != "train":
        raise ValueError("Unexpected action")
    # Accept a numeric learning rate, never execute candidate code in the evaluator.
    rate = ast.literal_eval((Path(job["repo"]) / "learning_rate.txt").read_text())
    if not isinstance(rate, (int, float)) or not 0 < rate <= 0.5:
        raise ValueError("Learning rate must be in (0, 0.5]")
    gain = float(Path(job["checkpoint"]).read_text())
    train_groups = json.loads(Path(job["train_split"]).read_text())
    start = time.monotonic()
    for step in range(job["start_step"], job["end_step"]):
        batch = samples(
            train_groups[step % len(train_groups)], job["seeds"][step % len(job["seeds"])] + step
        )
        gain -= rate * sum(2 * x * (gain * x - x) for x in batch) / len(batch)
    Path(job["output"]).write_text(str(gain))
    steps = job["end_step"] - job["start_step"]
    return {"steps": steps, "steps_per_second": steps / (time.monotonic() - start)}


if __name__ == "__main__":
    print(json.dumps(run(json.load(sys.stdin)), allow_nan=False))
