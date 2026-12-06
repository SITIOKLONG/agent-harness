"""Call the Codex CLI as a plain, stateless LLM (gpt-6.2-sol, high effort).

This is deliberately not an agent loop from our side: each call is a fresh
``codex exec --ephemeral`` process with an optional JSON schema. It is used for
the strategist, the Codex half of the red team, and the writer.
"""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import tempfile
from pathlib import Path

from pydantic import BaseModel

from .config import settings


class CodexError(RuntimeError):
    pass


def _args(model: str, effort: str, schema_path: str | None, last_path: str) -> list[str]:
    args = [
        settings.codex_bin,
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        "-s",
        "read-only",
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "-o",
        last_path,
    ]
    if schema_path:
        args += ["--output-schema", schema_path]
    if settings.codex_extra_args:
        args[1:1] = shlex.split(settings.codex_extra_args)
    return args


async def _run(
    prompt: str,
    model: str,
    effort: str,
    schema_path: str | None,
    timeout: int,
) -> str:
    with tempfile.TemporaryDirectory(prefix="codex-llm-") as tmp:
        last = str(Path(tmp) / "last.txt")
        args = _args(model, effort, schema_path, last)
        env = os.environ.copy()
        if settings.codex_home:
            env["CODEX_HOME"] = settings.codex_home
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=tmp,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(prompt.encode()), timeout=timeout
            )
        except TimeoutError:
            proc.kill()
            raise CodexError("codex llm timed out") from None
        text = ""
        if Path(last).exists():
            text = Path(last).read_text(errors="replace").strip()
        if not text:
            text = out.decode(errors="replace").strip()
        if not text:
            raise CodexError(err.decode(errors="replace")[-2000:] or "empty codex output")
        return text


def _strict(node):
    """OpenAI strict structured outputs need additionalProperties:false and all
    properties required on every object."""
    if isinstance(node, dict):
        if node.get("type") == "object":
            node["additionalProperties"] = False
            props = node.get("properties")
            if isinstance(props, dict):
                node["required"] = list(props.keys())
        for value in node.values():
            _strict(value)
    elif isinstance(node, list):
        for value in node:
            _strict(value)
    return node


def _parse(schema: type[BaseModel], text: str):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.removeprefix("json")
    try:
        return schema.model_validate_json(text)
    except Exception:
        import re

        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            return schema.model_validate_json(match.group(0))
        raise


async def structured(
    schema: type[BaseModel],
    system: str,
    user: str,
    *,
    model: str | None = None,
    effort: str | None = None,
    timeout: int = 240,
):
    json_schema = _strict(schema.model_json_schema())
    with tempfile.NamedTemporaryFile(
        "w", suffix=".json", prefix="codex-schema-", delete=False
    ) as fh:
        json.dump(json_schema, fh)
        schema_path = fh.name
    try:
        prompt = (
            f"{system}\n\n{user}\n\n"
            "Return ONLY a JSON object that validates against the provided schema. "
            "No prose, no markdown fences."
        )
        try:
            text = await _run(
                prompt,
                model or settings.strategist_model,
                effort or settings.strategist_effort,
                schema_path,
                timeout,
            )
        except Exception:
            # Older servers (or strict-schema quirks) may reject the schema;
            # retry without it and parse the JSON locally.
            text = await _run(
                prompt + "\n\nJSON SCHEMA:\n" + json.dumps(json_schema),
                model or settings.strategist_model,
                effort or settings.strategist_effort,
                None,
                timeout,
            )
        return _parse(schema, text)
    finally:
        Path(schema_path).unlink(missing_ok=True)


async def plain(
    prompt: str,
    *,
    model: str | None = None,
    effort: str | None = None,
    timeout: int = 600,
) -> str:
    return await _run(prompt, model or settings.writer_codex_model, effort or settings.writer_effort, None, timeout)
