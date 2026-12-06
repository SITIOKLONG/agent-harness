"""One operator-invoked research round. No scheduler, deployment, or self-target."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import math
import os
import re
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import codex_llm, llm
from .config import settings
from .tools import worktree
from .tools.process import communicate


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Case(Contract):
    id: str
    group: Literal["nominal", "stress", "diagnostic"]
    seed: int


class Round(Contract):
    goal: str = Field(min_length=1)
    repo: Path
    revision: str = Field(pattern=r"^[a-f0-9]{40}$")
    checkpoint: Path
    reference: Path
    oracle: Path
    train_split: Path
    eval_split: Path
    placement: dict[str, list[str]] = Field(default_factory=dict)
    trainer: list[str] = Field(min_length=1)
    evaluator: list[str] = Field(min_length=1)
    slots: list[str] = Field(min_length=2)
    hardware: str = Field(min_length=1)
    visual_reporter: list[str] | None = Field(default=None, min_length=1)
    milestones: list[int] = Field(min_length=2)
    interim_evaluation: Literal["external", "training-only"] = "external"
    seeds: list[int] = Field(min_length=1)
    cases: list[Case] = Field(min_length=2)
    # Each pre-authorized factor names one editable implementation file.
    factors: dict[str, str] = Field(min_length=1)
    # Primary score is maximized; external evaluator reports per-case measurements.
    primary: str
    failure_score: float
    min_gain: float = Field(ge=0)
    maxima: dict[str, float] = Field(min_length=1)
    evaluation_slots: list[str] = Field(min_length=1, max_length=32)
    min_steps_per_second: float = Field(default=0.0, ge=0)
    timeout_s: int = Field(default=600, ge=1)

    @model_validator(mode="after")
    def validate_protocol(self):
        if self.milestones != sorted(set(self.milestones)) or self.milestones[0] <= 0:
            raise ValueError(
                "Milestones must be positive, strictly increasing cumulative training steps"
            )
        for items in (self.seeds, self.slots + self.evaluation_slots, [c.id for c in self.cases]):
            if len(items) != len(set(items)):
                raise ValueError("Seeds, slots and case IDs must each be unique")
        if not {"nominal", "stress"} <= {c.group for c in self.cases}:
            raise ValueError("Declare both nominal and stress cases")
        if any(
            slot not in self.slots + self.evaluation_slots or not argv
            for slot, argv in self.placement.items()
        ):
            raise ValueError("Placement requires a known slot and a launcher command")
        for name in self.slots + self.evaluation_slots + list(self.factors):
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) or name in {
                "CTRL",
                "reference",
                "oracle",
                "retain-parent",
                "parent",
            }:
                raise ValueError("Invalid slot or factor name")
        for rel in self.factors.values():
            path = Path(rel)
            if path.is_absolute() or ".." in path.parts or ".git" in path.parts or not path.parts:
                raise ValueError("Each factor requires one authorized repository-relative file")
        return self


class Advice(Contract):
    diagnosis: str
    hypothesis: str
    falsification: str


class Arm(Contract):
    factor: str
    specification: str


class Matrix(Contract):
    reason: str
    arms: list[Arm] = Field(min_length=1)


class Review(Contract):
    approved: bool
    reason: str


class Edit(Contract):
    summary: str
    original: str = Field(min_length=1)
    replacement: str


class Outcome(Contract):
    id: str
    completed: bool
    cause: str
    metrics: dict[str, float]


class Evaluation(Contract):
    cases: list[Outcome]


class Decision(Contract):
    selection: str
    reason: str


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False))
    temp.replace(path)


def write_report(path, state):
    template = Path(__file__).with_name("rsi-architecture.html")
    if not template.is_file():
        template = Path(__file__).resolve().parents[2] / "web/public/rsi-architecture.html"
    encoded = json.dumps(state, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    marker = '<script id="embedded-round" type="application/json">null</script>'
    path.write_text(
        template.read_text().replace(marker, marker.replace(">null<", ">" + encoded + "<"), 1)
    )


async def model(role, schema, instruction, data):
    body = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if role == "Lead":
        if not llm.llm_available():
            raise ValueError("DeepSeek Lead requires DEEPSEEK_API_KEY")
        async with asyncio.timeout(120):
            return await llm.structured(schema, instruction, body, model=settings.lead_model)
    return await codex_llm.structured(
        schema,
        instruction,
        body,
        effort="high",
        model="gpt-6.2-astra" if role == "Astra" else "gpt-6.2-sol",
    )


async def adapter(argv, payload, timeout):
    # Only operator-authored adapters execute. Models cannot choose commands.
    env = {k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR") if k in os.environ}
    proc = await asyncio.create_subprocess_exec(
        *argv,
        env=env,
        start_new_session=True,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await communicate(proc, timeout, json.dumps(payload).encode())
    if proc.returncode:
        raise RuntimeError(
            f"{payload['action']} exited {proc.returncode}: {err.decode(errors='replace')[-400:]}"
        )
    return json.loads(out)


async def opus_summary(state):
    if not settings.visual_opus_model.startswith("claude-opus-") or not settings.anthropic_api_key:
        raise ValueError("Configure an Opus model ID and its reporting credential")
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        response = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": settings.anthropic_api_key, "anthropic-version": "2023-06-01"},
            json={
                "model": settings.visual_opus_model,
                "max_tokens": 500,
                "system": "Describe the measured trajectory and trade-offs in plain text for the dashboard. Use only the supplied figures.",
                "messages": [
                    {
                        "role": "user",
                        "content": json.dumps(
                            {"arms": state["arms"], "admissible": state["admissible"]}
                        ),
                    }
                ],
            },
        )
        response.raise_for_status()
    return " ".join(
        part["text"] for part in response.json()["content"] if part.get("type") == "text"
    )


def scores(spec, evidence):
    rows = Evaluation.model_validate(evidence).cases
    if len(rows) != len(spec.cases) or {r.id for r in rows} != {c.id for c in spec.cases}:
        raise ValueError("Evaluator must account for every case exactly once")
    cases = {c.id: c for c in spec.cases}
    groups = {"nominal": [], "stress": [], "diagnostic": []}
    violations = []
    for r in rows:
        group = cases[r.id].group
        if r.completed:
            if not {spec.primary, *spec.maxima} <= r.metrics.keys():
                raise ValueError(f"Missing external measurement for {r.id}")
            value = r.metrics[spec.primary]
            if group != "diagnostic":
                violations.extend(
                    f"{r.id}/{k}" for k, limit in spec.maxima.items() if r.metrics[k] > limit
                )
        else:
            if not r.cause.strip():
                raise ValueError(f"Missing failure cause for {r.id}")
            value = spec.failure_score
            if group != "diagnostic":
                violations.append(f"{r.id}/incomplete")
        groups[group].append(value)
    return {
        g: {"mean": sum(v) / len(v), "worst": min(v)} for g, v in groups.items() if v
    }, violations


def aggregate_results(state):
    return {
        name: {
            step: {"metrics": result["metrics"], "guardrail_failures": len(result["violations"])}
            for step, result in steps.items()
        }
        for name, steps in state["arms"].items()
    }


def failure_text(exc):
    if isinstance(exc, BaseExceptionGroup):
        return " | ".join(failure_text(e) for e in exc.exceptions)
    return str(exc) or type(exc).__name__


def load_round(protocol: Path, continue_from: Path | None = None, *, project_repo: Path | None = None):
    spec = Round.model_validate_json(protocol.read_text())
    directory = protocol.resolve().parent
    for key in ("repo", "checkpoint", "reference", "oracle", "train_split", "eval_split"):
        setattr(spec, key, (directory / getattr(spec, key)).resolve())
    if project_repo is not None and spec.repo != project_repo.resolve():
        raise ValueError("Protocol repository differs from the owning project")
    previous = None
    if continue_from:
        prior = json.loads(continue_from.read_text())
        if prior.get("status") != "completed" or prior.get(
            "origin", prior["project"]
        ) != str(spec.repo):
            raise ValueError(
                "Continuation must come from a completed round of this project"
            )
        handoff = prior["handoff"]
        if digest(Path(handoff["checkpoint"])) != handoff["sha256"]:
            raise ValueError("Previous winning checkpoint changed")
        spec.repo, spec.revision, spec.checkpoint = (
            Path(handoff["repo"]),
            handoff["revision"],
            Path(handoff["checkpoint"]),
        )
        previous = {
            key: prior.get(key)
            for key in ("project", "origin", "goal", "base", "decision", "errors")
        }
        previous["measurements"] = aggregate_results(prior)
    return spec, previous


async def execute(spec: Round, out: Path, *, previous: dict | None = None, invoke=None, observe=None):
    invoke = invoke or model
    repo = spec.repo.resolve(strict=True)
    tree = await worktree._run(
        ["git", "-C", str(repo), "ls-tree", "--name-only", spec.revision, "src/swarm/rsi.py"]
    )
    if tree.strip() or (repo / "src/swarm/rsi.py").is_file():
        raise ValueError(
            "Choose an external research project. Harness self-experiments are disabled."
        )
    if await worktree.resolve_commit(str(repo), spec.revision) != spec.revision:
        raise ValueError("Parent revision mismatch")
    inputs = {
        n: getattr(spec, n).resolve(strict=True)
        for n in ("checkpoint", "reference", "oracle", "train_split", "eval_split")
    }
    if any(inputs[k].is_relative_to(repo) for k in ("eval_split", "reference", "oracle")):
        raise ValueError("Private evaluation inputs must be outside the candidate repository")
    hashes = {k: digest(v) for k, v in inputs.items()}
    # Split manifests are JSON arrays of original source group IDs.
    splits = []
    for k in ("train_split", "eval_split"):
        ids = json.loads(inputs[k].read_text())
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
            raise ValueError("Split manifest must contain nonempty source group IDs")
        splits.append(set(ids))
    if splits[0] & splits[1]:
        raise ValueError("Training and evaluation share source groups")
    out = out.resolve()
    if out.is_relative_to(repo):
        raise ValueError("Round output must be outside the project checkout")
    out.mkdir(parents=True, exist_ok=False)
    state = {
        "project": str(repo),
        "goal": spec.goal,
        "primary": spec.primary,
        "min_gain": spec.min_gain,
        "guardrails": spec.maxima,
        "base": spec.revision,
        "inputs": hashes,
        "status": "running",
        "events": [],
        "arms": {},
        "decision": None,
    }
    state["origin"] = (previous.get("origin") or previous["project"]) if previous else str(repo)

    async def event(role, message):
        state["events"].append({"time": time.time(), "role": role, "message": message})
        write_json(out / "round.json", state)
        if observe:
            await observe(role, message)

    write_json(out / "protocol.json", spec.model_dump(mode="json"))
    await event("Operator", "Protocol locked")
    write_report(out / "round.html", state)
    workers = asyncio.Queue()
    for slot in spec.evaluation_slots:
        workers.put_nowait(slot)

    revisions = {}

    async def evaluate(label, step, checkpoint):
        checksum = digest(checkpoint)
        slot = await workers.get()
        try:
            evidence = await adapter(
                spec.placement.get(slot, spec.evaluator),
                {
                    "action": "evaluate",
                    "slot": slot,
                    "checkpoint": str(checkpoint),
                    "checkpoint_sha256": checksum,
                    "channel": "ideal-information" if label == "oracle" else "deployment",
                    "split": str(inputs["eval_split"]),
                    "cases": [c.model_dump() for c in spec.cases],
                },
                spec.timeout_s,
            )
        finally:
            workers.put_nowait(slot)
        if digest(checkpoint) != checksum or digest(inputs["eval_split"]) != hashes["eval_split"]:
            raise ValueError("Evaluator inputs changed")
        metrics, violations = scores(spec, evidence)
        state["arms"][label][str(step)] = {
            "sha256": checksum,
            "metrics": metrics,
            "violations": violations,
            "cases": evidence["cases"],
        }
        await event("Verifier", f"{label} evaluated at {step}")

    async def arm(label, slot, assignment):
        dest = out / label
        # An isolated clone pins every arm to the same immutable parent.
        await worktree._run(
            ["git", "clone", "--quiet", "--no-local", "--no-checkout", str(repo), str(dest)]
        )
        await worktree._run(
            ["git", "-C", str(dest), "checkout", "--quiet", "--detach", spec.revision]
        )
        if assignment:
            target = dest / spec.factors[label]
            if target.resolve() != target or not target.is_file():
                raise ValueError("Factor must address a regular tracked source file")
            await worktree._run(
                ["git", "-C", str(dest), "ls-files", "--error-unmatch", "--", spec.factors[label]]
            )
            source = target.read_text()
            edit = await invoke(
                "Sol",
                Edit,
                "Implement only the specified single factor. Return one unique literal replacement in the supplied source.",
                {"task": assignment.specification, "path": spec.factors[label], "source": source},
            )
            if source.count(edit.original) != 1 or edit.original == edit.replacement:
                raise ValueError("Sol edit must match exactly once and change the source")
            target.write_text(source.replace(edit.original, edit.replacement, 1))
            (out / f"{label}.patch").write_text(
                await worktree._run(["git", "-C", str(dest), "diff", "--no-ext-diff"])
            )
            await worktree._run(["git", "-C", str(dest), "add", "--", spec.factors[label]])
            await worktree._run(
                [
                    "git",
                    "-C",
                    str(dest),
                    "-c",
                    "user.name=Research operator",
                    "-c",
                    "user.email=research@localhost",
                    "commit",
                    "-qm",
                    f"Trial: {label}",
                ]
            )
        revisions[label] = await worktree.resolve_commit(str(dest))
        args = {
            "slot": slot,
            "hardware": spec.hardware,
            "repo": str(dest),
            "train_split": str(inputs["train_split"]),
            "seeds": spec.seeds,
        }
        trainer = spec.placement.get(slot, spec.trainer)
        ready = await adapter(trainer, {**args, "action": "preflight"}, spec.timeout_s)
        if (
            ready.get("idle") is not True
            or ready.get("hardware") != spec.hardware
            or ready.get("inference_parity") is not True
        ):
            raise ValueError(f"Slot {slot} failed hardware/idle check")
        previous_step, checkpoint = 0, inputs["checkpoint"]
        try:
            async with asyncio.TaskGroup() as evaluations:
                for step in spec.milestones:
                    artifact = out / f"{label}-{step}.checkpoint"
                    parent_digest = digest(checkpoint)
                    result = await adapter(
                        trainer,
                        {
                            **args,
                            "action": "train",
                            "checkpoint": str(checkpoint),
                            "output": str(artifact),
                            "start_step": previous_step,
                            "end_step": step,
                        },
                        spec.timeout_s,
                    )
                    if (
                        result.get("steps") != step - previous_step
                        or not artifact.is_file()
                        or artifact.is_symlink()
                        or digest(checkpoint) != parent_digest
                        or digest(inputs["train_split"]) != hashes["train_split"]
                    ):
                        raise ValueError(
                            f"{label} did not produce the required same-step checkpoint"
                        )
                    if (
                        await worktree.resolve_commit(str(dest)) != revisions[label]
                        or (
                            await worktree._run(["git", "-C", str(dest), "status", "--porcelain"])
                        ).strip()
                    ):
                        raise ValueError("Training modified its pinned source checkout")
                    speed = result.get("steps_per_second")
                    if (
                        not isinstance(speed, (float, int))
                        or not math.isfinite(speed)
                        or speed <= 0
                        or speed < spec.min_steps_per_second
                    ):
                        raise ValueError("Training throughput missing or below the locked minimum")
                    await event("Worker", f"{label} step {step} on {slot}, {speed:g} steps/s")
                    if step == spec.milestones[-1] or spec.interim_evaluation == "external":
                        evaluations.create_task(evaluate(label, step, artifact))
                    elif diagnostics := result.get("training_diagnostics"):
                        await event("Worker", {"arm": label, "step": step, "training_only": diagnostics})
                    checkpoint, previous_step = artifact, step
        finally:
            released = await adapter(trainer, {**args, "action": "release"}, spec.timeout_s)
            if released.get("idle") is not True:
                raise RuntimeError(f"Slot {slot} did not confirm release")

    try:
        evidence = {
            "goal": spec.goal,
            "primary": spec.primary,
            "min_gain": spec.min_gain,
            "guardrails": spec.maxima,
            "milestones": spec.milestones,
            "interim_evaluation": spec.interim_evaluation,
            "success_step": spec.milestones[-1],
            "seeds": spec.seeds,
            "hardware": spec.hardware,
            "available_arms": len(spec.slots) - 1,
            "case_counts": {
                g: sum(c.group == g for c in spec.cases)
                for g in ("nominal", "stress", "diagnostic")
            },
            "train_eval_source_groups_disjoint": True,
            "input_digests": hashes,
            "factors": {},
        }
        for factor, rel in spec.factors.items():
            source = await worktree._run(["git", "-C", str(repo), "show", f"{spec.revision}:{rel}"])
            evidence["factors"][factor] = {"path": rel, "current_source": source[:6000]}
        advice = await invoke(
            "Astra",
            Advice,
            "Read-only diagnosis. Ground the falsifiable hypothesis in the frozen CTRL source and propose a cheap probe.",
            {**evidence, "previous": previous},
        )
        await event("Astra", advice.model_dump())
        review = None
        for _ in range(2):
            matrix = await invoke(
                "Lead",
                Matrix,
                "The harness adds the unchanged CTRL automatically. Put only candidate interventions in arms, one per unique key from factors, up to available_arms. Explain the comparison with CTRL and terminal acceptance in reason. Address previous_review.",
                {
                    **evidence,
                    "advice": advice.model_dump(),
                    "previous_review": review.model_dump() if review else None,
                },
            )
            labels = [a.factor for a in matrix.arms]
            if (
                len(set(labels)) != len(labels)
                or not set(labels) <= spec.factors.keys()
                or len(labels) >= len(spec.slots)
            ):
                review = Review(approved=False, reason=(
                    f"Return at most {len(spec.slots)-1} candidate arms. Valid factors: "
                    f"{list(spec.factors)}. List each factor once. CTRL is added automatically."
                ))
                await event("Operator", review.reason)
                continue
            await event("Lead", matrix.model_dump())
            review = await invoke(
                "Astra",
                Review,
                "Review the proposed experiment against the locked baseline, fairness, leakage, confounders and feasibility.",
                {**evidence, "matrix": matrix.model_dump(), "advice": advice.model_dump()},
            )
            await event("Astra", review.model_dump())
            if review.approved:
                break
        if not review.approved:
            raise ValueError("Preflight review blocked: " + review.reason)
        state["arms"] = {name: {} for name in ["reference", "oracle", "parent", "CTRL", *labels]}
        lockdir = Path.home() / ".local/state/agent-harness/experiment-slots"
        lockdir.mkdir(parents=True, exist_ok=True)
        with ExitStack() as locks:
            for slot in sorted(spec.slots[: len(labels) + 1] + spec.evaluation_slots):
                handle = locks.enter_context((lockdir / slot).open("a"))
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Keep all sibling outcomes, including failed candidate jobs.
            jobs = [
                evaluate("reference", 0, inputs["reference"]),
                evaluate("oracle", 0, inputs["oracle"]),
                evaluate("parent", 0, inputs["checkpoint"]),
                arm("CTRL", spec.slots[0], None),
            ]
            jobs.extend(arm(a.factor, slot, a) for a, slot in zip(matrix.arms, spec.slots[1:]))
            results = await asyncio.gather(*jobs, return_exceptions=True)
        errors = {
            n: failure_text(e)
            for n, e in zip(state["arms"], results)
            if isinstance(e, BaseException)
        }
        state["errors"] = errors
        if any(n in errors for n in ("CTRL", "reference", "oracle", "parent")):
            raise ValueError("Required control or anchor failed")
        if any(digest(path) != hashes[k] for k, path in inputs.items()):
            raise ValueError("Frozen round input changed")
        step = str(spec.milestones[-1])
        ctrl = state["arms"]["CTRL"][step]
        eligible = []
        for name in labels:
            if name in errors:
                continue
            final = state["arms"][name][step]
            if not final["violations"] and all(
                final["metrics"][g][m] - ctrl["metrics"][g][m] > spec.min_gain
                for g in ("nominal", "stress")
                for m in ("mean", "worst")
            ):
                eligible.append(name)
        state["eligible"] = eligible
        allowed = ["retain-parent", *eligible]
        if not ctrl["violations"]:
            allowed.append("CTRL")
        # All ranked values use "higher is better". Never hand a dominated
        # option to the model, including when the scores happen to be negative.
        measures = {
            name: (
                state["arms"]["parent"]["0"]
                if name == "retain-parent"
                else state["arms"][name][step]
            )
            for name in allowed
        }

        def vector(label):
            return tuple(
                measures[label]["metrics"][g][m]
                for g in ("nominal", "stress")
                for m in ("mean", "worst")
            )

        safe = [name for name in allowed if not measures[name]["violations"]]
        allowed = [
            name
            for name in safe
            if not any(
                all(y >= x for x, y in zip(vector(name), vector(other)))
                and vector(name) != vector(other)
                for other in safe
            )
        ]
        if not allowed:
            raise ValueError("No continuation or parent satisfies the locked guardrails")
        state["admissible"] = allowed
        terminal = {
            n: rows.get(step)
            for n, rows in aggregate_results(state).items()
            if n in ["CTRL", *labels]
        }
        if spec.visual_reporter or settings.visual_opus_model:
            try:
                if spec.visual_reporter:
                    report = await adapter(
                        spec.visual_reporter,
                        {
                            "action": "visual-report",
                            "results": state["arms"],
                            "admissible": allowed,
                        },
                        spec.timeout_s,
                    )
                else:
                    report = {"summary": await opus_summary(state)}
                if not isinstance(report.get("summary"), str):
                    raise TypeError("Visual report requires a text summary")
                state["visual_summary"] = report["summary"][:4000]
            except Exception as exc:
                await event("Visualization", f"Report unavailable: {exc}")
        await event("Visualization", "Final comparison ready")
        decision = await invoke(
            "Lead",
            Decision,
            "Select exactly one admissible name. A higher (less negative) score is better. "
            "The deterministic gate already excluded dominated branches. Explain any remaining trade-off.",
            {
                "allowed": allowed,
                "final_training_step": int(step),
                "primary_metric": spec.primary,
                "final_measurements": terminal,
                "starting_parent": state["arms"]["parent"]["0"]["metrics"],
                "errors": errors,
            },
        )
        if decision.selection not in allowed:
            raise ValueError("Lead selected an ineligible branch")
        choice = decision.selection
        if choice == "retain-parent":
            handoff = {
                "repo": str(repo),
                "revision": spec.revision,
                "checkpoint": str(inputs["checkpoint"]),
            }
        else:
            handoff = {
                "repo": str(out / choice),
                "revision": revisions[choice],
                "checkpoint": str(out / f"{choice}-{step}.checkpoint"),
            }
        handoff["sha256"] = digest(Path(handoff["checkpoint"]))
        verified = (
            hashes["checkpoint"]
            if choice == "retain-parent"
            else state["arms"][choice][step]["sha256"]
        )
        if (
            handoff["sha256"] != verified
            or await worktree.resolve_commit(handoff["repo"], handoff["revision"])
            != handoff["revision"]
        ):
            raise ValueError("Selected artifact or revision differs from evaluated evidence")
        state["handoff"] = handoff
        state["decision"] = decision.model_dump()
        state["status"] = "completed"
        await event("Lead", decision.model_dump())
        write_report(out / "round.html", state)
        return state
    except BaseException as exc:
        state["status"] = "blocked"
        await event("Operator", failure_text(exc))
        write_report(out / "round.html", state)
        raise
