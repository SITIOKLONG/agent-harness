"""Create a small external experiment, without starting any harness or model."""

import json
import os
import subprocess
import sys
from pathlib import Path


def prepare(root):
    cpus = sorted(os.sched_getaffinity(0))
    if len(cpus) < 3:
        raise ValueError("The example needs two training CPUs and one evaluation CPU")
    root.mkdir(parents=True, exist_ok=False)
    repo = root / "project"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    (repo / "learning_rate.txt").write_text("0.01\n")
    git("add", "learning_rate.txt")
    git(
        "-c",
        "user.name=Operator",
        "-c",
        "user.email=example@localhost",
        "commit",
        "-qm",
        "Baseline learning rate",
    )
    for name, val in {
        "parent": 0.0,
        "reference": 0.5,
        "oracle": 1.0,
        "train.json": ["training-source-a", "training-source-b"],
        "eval.json": ["held-out-source-c", "held-out-source-d"],
    }.items():
        (root / name).write_text(json.dumps(val))
    adapter = [sys.executable, str(Path(__file__).with_name("cpu_adapter.py").resolve())]
    spec = {
        "goal": "Improve held-out negative MAE by changing only the scalar learning rate (0 < rate <= 0.5).",
        "repo": "project",
        "revision": git("rev-parse", "HEAD"),
        "checkpoint": "parent",
        "reference": "reference",
        "oracle": "oracle",
        "train_split": "train.json",
        "eval_split": "eval.json",
        "trainer": adapter,
        "evaluator": adapter,
        "slots": [f"cpu-{c}" for c in cpus[:2]],
        "hardware": "one-local-cpu",
        "milestones": [2, 8],
        "seeds": [13, 17, 19],
        "cases": [
            {"id": f"{group}-{seed}", "group": group, "seed": seed}
            for group in ("nominal", "stress", "diagnostic")
            for seed in (31, 47)
        ],
        "factors": {"learning-rate": "learning_rate.txt"},
        "primary": "negative_mae",
        "failure_score": -10,
        "min_gain": 0.001,
        "maxima": {"peak_error": 2.5},
        "evaluation_slots": [f"cpu-{cpus[2]}"],
    }
    path = root / "round-spec.json"
    path.write_text(json.dumps(spec, indent=2))
    return path


if __name__ == "__main__":
    print(prepare(Path(sys.argv[1]).resolve()))
