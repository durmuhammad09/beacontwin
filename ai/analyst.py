"""
LLM orchestration for the AI analyst: narration, tool calling, streaming.

The deterministic answer (ai/assistant.py) is always computed first; it is
the fallback whenever the LLM path does not produce a verified answer.

    plan()   decides whether and how an LLM is used for this question:
             - company setting ai_narration_enabled off, provider "none",
               or a casual / empty question -> deterministic only
             - a company override naming a provider that is not configured
               on this server -> deterministic (never silently another
               provider: the company may have chosen for data residency)
             - multi-step questions ("how much P001 do we have and when will
               it run out?") or questions the rules did not understand ->
               tool calling (if the provider and the company allow it)
             - otherwise -> narration of the computed facts
    run()    executes the plan (streamed or not), post-checks the numbers and
             yields the final envelope. It never raises: every failure ends in
             the deterministic answer with llm.fallback_reason set.

Quota: the question was already counted once by assistant.answer()
(core.billing.consume_ai_query); LLM calls inside it are not counted again.
With billing on, their tokens are also added to the usage meter
(metric ai_llm_tokens, informational).
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Iterator, Optional

from ai import factcheck, intents, llm
from ai import config as ai_config
from ai.providers import LLMError, LLMProvider, get_provider
from ai.redact import redact, redact_text
from core import billing
from database.models import CompanySettings


logger = logging.getLogger("supply_chain_api")

METRIC_LLM_TOKENS = "ai_llm_tokens"

# Splits a question into clauses; two clauses with different intents = multi-step.
CLAUSES = re.compile(r"\band then\b|\bthen\b|\band\b|\balso\b|\bplus\b|[;?]|,")


def multi_step(query: str) -> bool:
    found = {intents.detect_intent(part) for part in CLAUSES.split(intents.normalize(query)) if part.strip()}
    found -= {"unknown", "casual"}
    return len(found) >= 2


@dataclass
class Plan:
    company_id: int
    query: str
    envelope: dict
    provider: LLMProvider
    config: ai_config.AIConfig
    mode: str  # narration | tools
    facts: Optional[dict] = None  # redacted deterministic facts (None: nothing computed)
    info: dict = field(default_factory=dict)
    viewer: Optional[object] = None  # 3.10: the asking user (core.scenarios.Viewer), for tools that depend on who asks


def _settings(db, company_id: int):
    settings = db.get(CompanySettings, company_id)
    enabled = getattr(settings, "ai_narration_enabled", None)
    tools = getattr(settings, "ai_tool_calling_enabled", None)
    return (
        getattr(settings, "ai_provider", None),
        True if enabled is None else bool(enabled),
        True if tools is None else bool(tools),
    )


def _deterministic_facts(envelope: dict) -> Optional[dict]:
    from ai.assistant import _compact

    results = envelope.get("results") or {}

    if not results:
        return None

    intent, result = next(iter(results.items()))
    return redact({"intent": intent, "summary": envelope.get("response"), "data": _compact(result)})


def plan(db, company_id: int, query: str, envelope: dict, use_llm: Optional[bool] = None, viewer=None) -> Optional[Plan]:
    """How to use an LLM for this answer, or None for the deterministic answer alone."""

    if use_llm is False or not query or envelope.get("intent") == "casual":
        return None

    config = ai_config.load()
    override, narration_enabled, tools_enabled = _settings(db, company_id)

    if not narration_enabled:
        return None  # the company switched LLM narration off: no provider is ever called

    name = override or config.provider

    if name == "none":
        return None

    provider = get_provider(name, config)

    if provider is None:
        llm.count("fallback:provider_not_configured")
        envelope["llm"] = {"provider": name, "fallback_reason": "provider_not_configured"}
        return None

    tools_enabled = tools_enabled and provider.supports_tools
    facts = _deterministic_facts(envelope)

    if facts is None:
        # Nothing computed (help text, no products): only tools could answer.
        if envelope.get("intent") != "unknown" or not tools_enabled:
            return None
        mode = "tools"
    else:
        mode = "tools" if tools_enabled and multi_step(query) else "narration"

    return Plan(company_id, query, envelope, provider, config, mode, facts, viewer=viewer)


# ============================================================
# RUN
# ============================================================

def _facts_block(facts: Optional[dict]) -> str:
    text = json.dumps(facts, default=str)[: llm.MAX_FACTS_CHARS]
    return f"<facts>\n{text}\n</facts>"


def _call(provider: LLMProvider, system: str, messages: list, tools, max_tokens: int, stream: bool):
    """One LLM request; yields ("delta", text) when streaming, returns the LLMResponse."""

    if not stream:
        return provider.complete(system, messages, tools, max_tokens)

    response = None

    for kind, data in provider.stream(system, messages, tools, max_tokens):
        if kind == "delta":
            yield "delta", data
        else:
            response = data

    if response is None:
        raise LLMError("malformed")

    return response


def _usage(p: Plan, response) -> None:
    p.info["input_tokens"] += response.input_tokens
    p.info["output_tokens"] += response.output_tokens
    p.info["steps"] += 1

    if p.info["input_tokens"] + p.info["output_tokens"] > p.config.max_total_tokens:
        raise LLMError("token_budget")


def _log_prompt(p: Plan, system: str, first: str) -> None:
    if p.config.log_prompts:
        # Redacted already (no emails, people, IPs); business data only, and only when asked for.
        logger.info("AI prompt (redacted) provider=%s mode=%s system=%r user=%r", p.provider.name, p.mode, system, first)


def _narrate(p: Plan, stream: bool):
    question = redact_text(p.query)
    content = f"Question:\n{question}\n\nFacts (JSON):\n{_facts_block(p.facts)}"
    _log_prompt(p, llm.SYSTEM_PROMPT, content)
    response = yield from _call(
        p.provider, llm.SYSTEM_PROMPT, [{"role": "user", "content": content}], None, p.config.max_output_tokens, stream,
    )
    _usage(p, response)
    return response.text, factcheck.collect(question, p.facts), {}


def _agent(p: Plan, db, stream: bool):
    from ai import tools

    question = redact_text(p.query)
    content = f"Question:\n{question}"

    if p.facts is not None:
        content += f"\n\nFacts already computed for this question (JSON):\n{_facts_block(p.facts)}"

    _log_prompt(p, llm.TOOLS_PROMPT, content)
    messages = [{"role": "user", "content": content}]
    facts = factcheck.collect(question, p.facts)
    results = {}
    steps = p.config.max_tool_steps

    for step in range(steps):
        response = yield from _call(
            p.provider, llm.TOOLS_PROMPT, messages, tools.SPECS, p.config.max_output_tokens, stream,
        )
        _usage(p, response)

        if not response.tool_calls:
            return response.text, facts, results

        if step == steps - 1:
            raise LLMError("step_limit")  # still calling tools after the final-step note

        messages.append({"role": "assistant", "content": response.text, "tool_calls": response.tool_calls})
        outcomes = []

        for call in response.tool_calls:
            # company_id from the JWT (the plan), never from the call's arguments.
            outcome = tools.execute(db, p.company_id, call, p.viewer)
            outcomes.append(outcome.result)
            p.info["tools_used"].append(call.name)

            if outcome.data is not None:
                facts.add_value(outcome.data)
                results.setdefault(call.name, outcome.raw)

            yield "tool", {"name": call.name, "ok": not outcome.result.is_error}

        turn = {"role": "tool", "results": outcomes}

        if step == steps - 2:
            turn["note"] = llm.FINAL_STEP_NOTE

        messages.append(turn)

    raise LLMError("step_limit")  # pragma: no cover - the loop returns or raises


def run(p: Plan, db, stream: bool = False) -> Iterator[tuple]:
    """
    Yields ("delta", text) while streaming, ("tool", {...}) per tool call
    and finally ("answer", envelope). Never raises.
    """

    started = time.monotonic()
    p.info.update({
        "provider": p.provider.name, "model": p.provider.model, "mode": p.mode,
        "steps": 0, "tools_used": [], "input_tokens": 0, "output_tokens": 0, "fallback_reason": None,
    })
    envelope = p.envelope
    text, results, reason = "", {}, None

    try:
        if p.mode == "narration":
            text, facts, results = yield from _narrate(p, stream)
        else:
            text, facts, results = yield from _agent(p, db, stream)

        if not text.strip():
            reason = "empty_answer"
        else:
            checked = factcheck.check(text, facts)
            p.info["numbers_checked"] = checked.checked

            if not checked.ok:
                reason = "number_check"
                p.info["unsupported_numbers"] = len(checked.unsupported)
    except LLMError as exc:
        reason = exc.reason
    except Exception as exc:
        # A bug or a database error inside a tool: still answer (type only, never data).
        logger.warning("AI analyst LLM path failed: %s", type(exc).__name__)
        reason = "error"

        try:
            db.rollback()
        except Exception as rollback_error:  # pragma: no cover - best effort
            logger.warning("AI analyst rollback failed: %s", type(rollback_error).__name__)

    p.info["latency_ms"] = int((time.monotonic() - started) * 1000)
    p.info["fallback_reason"] = reason

    if reason is None:
        envelope["rule_based_response"] = envelope["response"]
        envelope["response"] = text.strip()
        envelope["provider"] = p.provider.name

        for name, result in results.items():
            envelope["results"].setdefault(name, result)

        envelope["agents_used"] = list(envelope["results"].keys())
        llm.count(f"answered:{p.provider.name}")
    else:
        llm.count(f"fallback:{reason}")

    envelope["llm"] = dict(p.info)
    _log(p)
    _meter(db, p)
    yield "answer", envelope


def _log(p: Plan) -> None:
    i = p.info
    logger.info(
        "AI answer company=%s provider=%s model=%s mode=%s steps=%d tools=%s latency_ms=%d "
        "tokens_in=%d tokens_out=%d outcome=%s",
        p.company_id, i["provider"], i["model"], i["mode"], i["steps"], ",".join(i["tools_used"]) or "-",
        i["latency_ms"], i["input_tokens"], i["output_tokens"], i["fallback_reason"] or "answered",
    )


def _meter(db, p: Plan) -> None:
    tokens = p.info["input_tokens"] + p.info["output_tokens"]

    if not tokens:
        return

    try:
        if billing.enabled():
            billing.increment_usage(db, p.company_id, METRIC_LLM_TOKENS, tokens)
            db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("Failed to meter AI tokens: %s", type(exc).__name__)


def finish(db, company_id: int, query: str, envelope: dict, use_llm: Optional[bool] = None, viewer=None) -> dict:
    """The final envelope of a non-streamed question (LLM-enhanced when possible)."""

    p = plan(db, company_id, query, envelope, use_llm, viewer)

    if p is None:
        return envelope

    for kind, data in run(p, db, stream=False):
        if kind == "answer":
            return data

    return envelope  # pragma: no cover - run always ends with an answer


# ============================================================
# STREAMING (POST /multi-agent/stream)
# ============================================================

def sse(event: str, data) -> str:
    from fastapi.encoders import jsonable_encoder

    return f"event: {event}\ndata: {json.dumps(jsonable_encoder(data), default=str)}\n\n"


def stream_answer(db, company_id: int, query: str, session_factory, viewer=None) -> Iterator[str]:
    """
    Everything that can fail with an HTTP error (quota 402, read-only) runs
    now, before the response starts; the returned iterator only streams.

    Events: meta {intent, provider, mode}; delta {text} (unverified narration,
    as it arrives); tool {name, ok}; answer {result} (the final envelope, the
    same as POST /multi-agent; its response REPLACES the streamed text, which
    differs when the number check fell back to the deterministic answer).
    """

    from ai.assistant import answer

    envelope = answer(db, company_id, query, use_llm=False, viewer=viewer)
    p = plan(db, company_id, query, envelope, viewer=viewer)

    def events():
        yield sse("meta", {
            "intent": envelope.get("intent"),
            "provider": p.provider.name if p is not None else "rules",
            "mode": p.mode if p is not None else "rules",
        })

        if p is None:
            yield sse("answer", {"result": envelope})
            return

        with session_factory() as session:
            for kind, data in run(p, session, stream=True):
                if kind == "delta":
                    yield sse("delta", {"text": data})
                elif kind == "tool":
                    yield sse("tool", data)
                else:
                    yield sse("answer", {"result": data})

    return events()
