from __future__ import annotations

import json
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from .config import settings


def llm_available() -> bool:
    return bool(settings.deepseek_api_key)


def get_llm(temperature: float = 0.2, *, model: str | None = None) -> ChatOpenAI:
    return ChatOpenAI(
        model=model or settings.deepseek_model,
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        temperature=temperature,
        timeout=180,
        max_retries=2,
    )


async def structured(schema: type[BaseModel], system: str, user: str, temperature: float = 0.2, *, model: str | None = None):
    llm = get_llm(temperature, model=model) if model else get_llm(temperature)
    return await llm.with_structured_output(schema).ainvoke(
        [SystemMessage(content=system), HumanMessage(content=user)]
    )


async def react(
    schema: type[BaseModel],
    system: str,
    user: str,
    tools: list[StructuredTool],
    max_steps: int = 4,
    temperature: float = 0.2,
):
    """A small, dependency-light ReAct loop (bind_tools + tool messages).

    We deliberately do not use ``create_react_agent`` here: this keeps the loop
    explicit, easy to log, and stable across LangGraph releases.
    """
    bound = get_llm(temperature).bind_tools(tools)
    by_name = {t.name: t for t in tools}
    messages: list = [SystemMessage(content=system), HumanMessage(content=user)]

    for _ in range(max_steps):
        ai = await bound.ainvoke(messages)
        messages.append(ai)
        calls = getattr(ai, "tool_calls", None) or []
        if not calls:
            break
        for tc in calls:
            tool = by_name.get(tc["name"])
            if tool is None:
                messages.append(ToolMessage(content=f"unknown tool: {tc['name']}", tool_call_id=tc["id"]))
                continue
            try:
                result = await tool.ainvoke(tc.get("args", {}))
            except Exception as exc:
                result = f"tool error: {exc}"
            messages.append(ToolMessage(content=str(result)[:6000], tool_call_id=tc["id"]))

    messages.append(HumanMessage(content="Return the required JSON object now, no prose."))
    return await get_llm(temperature).with_structured_output(schema).ainvoke(messages)


def read_json(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}
