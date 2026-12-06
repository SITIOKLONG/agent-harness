from __future__ import annotations

from .. import codex_llm
from ..config import settings
from ..llm import llm_available, structured
from ..schemas import CooperativePlan, Manifest, TaskSpec

SYSTEM = """You are the STRATEGIST of an automated research harness.

You receive a goal, a short history of previous runs, and optional human
steering. Produce ONE compact task for the builder.

Rules:
- Prefer a single, falsifiable change over a broad rewrite.
- Never propose touching the verifier, evaluation code, protected files, or data.
- If recent runs are stuck, propose a different hypothesis, not a bigger change.
- Keep the summary under 120 words.
"""


def _heuristic(goal: str, manifest: Manifest) -> TaskSpec:
    return TaskSpec(
        goal=goal,
        summary="Make one minimal change that could improve the measured score.",
        hints=[
            "Keep the change small and explainable.",
            "Do not touch protected files or evaluation code.",
        ],
    )


async def strategize(
    goal: str,
    history: list[dict],
    steering: str,
    manifest: Manifest,
    search_feedback: str = "",
    alternative: bool = False,
    repair_brief: str = "",
) -> TaskSpec:
    lines = [f"PROJECT: {manifest.name}", f"GOAL: {goal}"]
    if steering:
        lines.append(f"HUMAN STEERING: {steering}")
    if search_feedback:
        lines.append(f"STRUCTURED SEARCH FEEDBACK: {search_feedback[:1000]}")
    if repair_brief:
        lines.append(repair_brief)
    if manifest.invariants:
        lines.append(f"INVARIANTS:\n{manifest.invariants}")
    lines.append("RECENT RUNS:")
    for r in history[:8]:
        lines.append(
            f"- {r.get('id')} status={r.get('status')} best_score={r.get('best_score')}"
        )
    lines.append("ALLOWED PATHS: " + (", ".join(manifest.allow) or "(not restricted)"))
    if alternative:
        lines.append("Independent challenger: propose an alternative small approach and a concrete acceptance check.")
        return await codex_llm.structured(
            TaskSpec, SYSTEM, "\n".join(lines), model="gpt-6.2-sol", effort="high",
        )
    user = "\n".join(lines)
    cooperative = manifest.builder_mode == "cooperative"
    schema = CooperativePlan if cooperative else TaskSpec
    system = SYSTEM
    if cooperative:
        system = SYSTEM.replace("Produce ONE compact task for the builder.", (
            "Produce a DAG of 1–8 independently smoke-verifiable work items. "
            "Give each a unique id, a summary, exact repo-relative file paths in scope "
            "(no directories or globs), prerequisite ids in depends_on, and a concrete "
            "acceptance check. Use dependencies when one change needs another to be "
            "present. Prefer disjoint file scopes for independent items."
        ))

    if settings.strategist_backend == "codex":
        try:
            return await codex_llm.structured(
                schema,
                system,
                user,
                model=settings.strategist_model,
                effort=settings.strategist_effort,
            )
        except Exception:
            pass

    if llm_available():
        try:
            return await structured(schema, system, user)
        except Exception:
            pass

    if cooperative:
        raise RuntimeError("cooperative mode requires a strategist-generated work plan")
    return _heuristic(goal, manifest)
