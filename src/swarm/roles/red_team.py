from __future__ import annotations

from pathlib import Path

from langchain_core.tools import StructuredTool

from ..llm import llm_available, react
from ..schemas import Manifest, Metrics, RedVerdict

SYSTEM = """You are the RED TEAM. Your only job is to prove that a claimed
improvement is fake, unsafe, or not reproducible.

You receive a diff, a metrics object, and the project invariants. Use the tools
if you need to read a file or the metrics again. Then return a verdict.

Block if ANY of these is true:
- The verifier, evaluation code, protected files, or data were modified.
- Metrics did not actually improve over the parent (or there is no parent baseline).
- The change only games the reported metric (e.g. hard-coding, leakage, caching).
- Hard constraints failed or are missing.
- The diff is empty or unrelated to the goal.
- The result is within noise and no seed/uncertainty information is provided.

If PARENT SCORE is None, this is the baseline run: approve a real, relevant diff that passes,
but say explicitly that no comparison exists yet.

Approve only if the change is minimal, explainable, and the evidence is real.
Be adversarial, specific, and cite the diff or metric you are attacking.
"""


def _heuristic(
    metrics: Metrics, parent_score: float | None, diff: str
) -> RedVerdict:
    reasons: list[str] = []
    if not metrics.passed:
        return RedVerdict(decision="block", reasons=["verifier did not pass"], confidence=0.9)
    if metrics.score is None:
        return RedVerdict(decision="block", reasons=["no score reported"], confidence=0.9)
    if not diff.strip():
        return RedVerdict(decision="block", reasons=["empty diff"], confidence=0.9)
    if parent_score is not None and metrics.score >= parent_score:
        return RedVerdict(
            decision="block",
            reasons=[f"no improvement: {metrics.score} >= parent {parent_score}"],
            confidence=0.8,
        )
    reasons.append(f"score {metrics.score} is better than parent {parent_score}")
    return RedVerdict(decision="approve", reasons=reasons, confidence=0.6)


async def review(
    manifest: Manifest,
    diff: str,
    metrics: Metrics,
    parent_score: float | None,
    worktree: str,
) -> RedVerdict:
    if not llm_available():
        return _heuristic(metrics, parent_score, diff)

    root = Path(worktree)

    async def read_file(path: str) -> str:
        target = (root / path).resolve()
        if root.resolve() not in target.parents and target != root.resolve():
            return "path outside worktree"
        if not target.exists() or not target.is_file():
            return "not found"
        try:
            return target.read_text(errors="replace")[:8000]
        except Exception as exc:
            return f"error: {exc}"

    async def read_metrics() -> str:
        return metrics.model_dump_json()

    tools = [
        StructuredTool.from_function(
            coroutine=read_file,
            name="read_file",
            description="Read a file from the worktree. Input: relative path.",
        ),
        StructuredTool.from_function(
            coroutine=read_metrics,
            name="read_metrics",
            description="Return the verifier metrics JSON for this run.",
        ),
    ]

    user = (
        f"PROJECT: {manifest.name}\n"
        f"INVARIANTS:\n{manifest.invariants or '(none)'}\n"
        f"PARENT SCORE: {parent_score}\n"
        f"METRICS:\n{metrics.model_dump_json()}\n"
        f"DIFF:\n{diff[:12000]}\n"
    )
    return await react(RedVerdict, SYSTEM, user, tools)
