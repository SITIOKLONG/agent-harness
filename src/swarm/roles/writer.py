from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage

from .. import codex_llm
from ..config import settings
from ..llm import get_llm
from ..schemas import Manifest

SYSTEM = """You are the WRITER of an automated research harness.

Write a complete, self-contained LaTeX article that a human can read to
understand this run without opening the code.

Requirements:
- Use the same language as the GOAL (Chinese goals may use Chinese; include
  \\usepackage{ctex} only if you write Chinese).
- Sections: Executive Summary, Goal, Strategy, Candidates, Results, Red Team,
  Reproducibility, Next Steps.
- Use booktabs tables for candidates and metrics.
- Never invent numbers. Use only the JSON provided.
- Begin with \\documentclass and finish with \\end{document}. Output only the LaTeX source.
"""


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith(("latex", "tex")):
            text = text.split("\n", 1)[-1]
    return text.strip()


def _ensure_document(tex: str) -> str:
    if (start := tex.find(r"\documentclass")) >= 0:
        tex = tex[start:]
    if "\\documentclass" not in tex:
        return (
            "\\documentclass[11pt]{article}\n"
            "\\usepackage[margin=1in]{geometry}\n"
            "\\usepackage{booktabs}\n"
            "\\usepackage{hyperref}\n"
            "\\usepackage{ctex}\n"
            "\\begin{document}\n"
            f"{tex}\n"
            "\\end{document}\n"
        )
    # Safety net for Chinese reports: xelatex needs ctex even if the model
    # forgot it.
    if any("\u4e00" <= ch <= "\u9fff" for ch in tex) and "ctex" not in tex:
        tex = tex.replace(
            "\\begin{document}", "\\usepackage{ctex}\n\\begin{document}", 1
        )
    return tex


async def _compile(out_dir: Path) -> dict:
    engine = settings.pdf_engine
    candidates = [engine, "xelatex", "pdflatex", "tectonic"]
    for exe in candidates:
        if not shutil.which(exe):
            continue
        cmd = [exe, "-interaction=nonstopmode", "-halt-on-error", "report.tex"]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=out_dir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=180)
        except TimeoutError:
            proc.kill()
            return {"ok": False, "engine": exe, "error": "compile timed out"}
        pdf = out_dir / "report.pdf"
        if pdf.exists() and proc.returncode == 0:
            return {"ok": True, "engine": exe, "pdf": str(pdf)}
        # try the next engine only if this one is missing, not on a TeX error
        if proc.returncode != 0:
            log = (out + err).decode(errors="replace")[-3000:]
            return {"ok": False, "engine": exe, "error": log}
    return {"ok": False, "engine": None, "error": "no LaTeX engine installed"}


async def write_report(run_id: str, state: dict, manifest: Manifest) -> dict:
    out_dir = Path(settings.runs_dir).resolve() / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "run_id": run_id,
        "project": manifest.name,
        "goal": state.get("goal"),
        "task_spec": state.get("task_spec"),
        "candidates": state.get("candidates"),
        "winner": state.get("winner"),
        "smoke": state.get("m_smoke"),
        "medium": state.get("m_medium"),
        "full": state.get("m_full"),
        "red": state.get("red"),
        "red_verdicts": state.get("red_verdicts"),
        "diff": (state.get("winner") or {}).get("diff", "")[:12000],
    }
    prompt = (
        "Write the report for this run.\n\nDATA:\n"
        + json.dumps(payload, indent=2, default=str)
    )

    if settings.writer_backend == "codex":
        tex = await codex_llm.plain(
            f"{SYSTEM}\n\n{prompt}",
            model=settings.writer_codex_model,
            effort=settings.writer_effort,
        )
    else:
        llm = get_llm(0.3)
        resp = await llm.ainvoke(
            [SystemMessage(content=SYSTEM), HumanMessage(content=prompt)]
        )
        tex = resp.content if isinstance(resp.content, str) else str(resp.content)

    tex = _ensure_document(_strip_fences(tex))
    tex_path = out_dir / "report.tex"
    tex_path.write_text(tex, encoding="utf-8")

    compiled = await _compile(out_dir)
    info = {
        "run_id": run_id,
        "tex": str(tex_path),
        "pdf": compiled.get("pdf"),
        "engine": compiled.get("engine"),
        "ok": compiled.get("ok", False),
        "error": compiled.get("error"),
    }
    (out_dir / "report.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    return info
