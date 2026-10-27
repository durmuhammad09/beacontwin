"""
Hosted LLM providers for the AI analyst (ai/config.py, ai/providers/,
ai/analyst.py, ai/tools.py, ai/factcheck.py, ai/redact.py).

No network: provider HTTP calls are answered from recorded-style fixtures in
tests/fixtures/ai, by replacing requests.post inside ai.providers.http.
"""

import json
import logging
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import requests

from ai import analyst, factcheck, llm, tools
from ai import config as ai_config
from ai.providers import get_provider, http
from ai.providers.base import LLMError, ToolCall
from ai.redact import redact, redact_text
from database.models import UsageCounter
from database.session import SessionLocal
from tests.conftest import auth_header, register, seed_company


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ai"

ANTHROPIC_KEY = "sk-ant-test-key-0123456789"
OPENAI_KEY = "sk-test-openai-0123456789"

ANTHROPIC_ENV = {"AI_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": ANTHROPIC_KEY}
OPENAI_ENV = {"AI_PROVIDER": "openai", "OPENAI_API_KEY": OPENAI_KEY, "OPENAI_MODEL": "gpt-test"}
OLLAMA_ENV = {"AI_PROVIDER": "ollama", "OLLAMA_HOST": "http://127.0.0.1:11434"}

QUESTION = "How many ALPHA-001 do we have?"
MULTI_STEP = "How many ALPHA-001 do we have and when will ALPHA-002 run out?"


def fixture(name: str):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else text


# ------------------------------------------------------------
# Fake HTTP
# ------------------------------------------------------------

class FakeResponse:
    def __init__(self, status_code=200, body=None, raw=None, headers=None):
        self.status_code = status_code
        self.headers = headers or {}

        if raw is not None:
            self.content = raw.encode() if isinstance(raw, str) else raw
        else:
            self.content = json.dumps(body).encode() if body is not None else b""

        self.closed = False

    def iter_lines(self, chunk_size=1024):
        yield from self.content.split(b"\n")

    def close(self):
        self.closed = True


class FakeHttp:
    """Stands in for requests.post: records calls, answers from a queue."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})

        if not self.responses:
            raise AssertionError("unexpected LLM call")

        answer = self.responses.pop(0)

        if isinstance(answer, Exception):
            raise answer

        return answer

    def payload(self, n=-1) -> dict:
        return self.calls[n]["json"]

    def sent(self) -> str:
        return json.dumps([c["json"] for c in self.calls])


@pytest.fixture
def sleeps(monkeypatch):
    delays = []
    monkeypatch.setattr(http, "_sleep", delays.append)
    return delays


def fake_http(monkeypatch, *responses) -> FakeHttp:
    fake = FakeHttp(*responses)
    monkeypatch.setattr("ai.providers.http.requests.post", fake)
    return fake


def use_ai(monkeypatch, env: dict) -> None:
    for name in ("AI_PROVIDER", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "OPENAI_API_KEY", "OPENAI_MODEL",
                 "AI_MAX_RETRIES", "AI_MAX_TOOL_STEPS", "LOG_AI_PROMPTS", "AI_MAX_TOTAL_TOKENS"):
        monkeypatch.delenv(name, raising=False)

    for name, value in env.items():
        monkeypatch.setenv(name, value)


def anthropic_text(text: str, input_tokens=800, output_tokens=40) -> FakeResponse:
    body = fixture("anthropic_message.json")
    body["content"][0]["text"] = text
    body["usage"] = {"input_tokens": input_tokens, "output_tokens": output_tokens}
    return FakeResponse(200, body)


def anthropic_tool(name: str, arguments: dict, call_id="toolu_test") -> FakeResponse:
    body = fixture("anthropic_tool_use.json")
    body["content"][1].update(id=call_id, name=name, input=arguments)
    return FakeResponse(200, body)


def streamed(response: FakeResponse) -> FakeResponse:
    """The same Anthropic message as a server-sent event stream (recorded event order)."""

    body = json.loads(response.content)
    lines = [{"type": "message_start", "message": {**body, "content": [], "usage": {
        "input_tokens": body["usage"]["input_tokens"], "output_tokens": 1}}}]

    for index, block in enumerate(body["content"]):
        if block["type"] == "text":
            lines += [
                {"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": block["text"]}},
            ]
        else:
            lines += [
                {"type": "content_block_start", "index": index,
                 "content_block": {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}},
                {"type": "content_block_delta", "index": index,
                 "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}},
            ]

        lines.append({"type": "content_block_stop", "index": index})

    lines += [
        {"type": "message_delta", "delta": {"stop_reason": body["stop_reason"]},
         "usage": {"output_tokens": body["usage"]["output_tokens"]}},
        {"type": "message_stop"},
    ]
    return FakeResponse(200, raw="".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in lines))


def ask(client, headers, query=QUESTION):
    response = client.post("/multi-agent", headers=headers, json={"query": query})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def events(response) -> list:
    """Parsed server-sent events: [(event, data), ...]."""

    out = []

    for block in response.text.split("\n\n"):
        if not block.strip():
            continue

        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))

    return out


@pytest.fixture
def alpha(client, company_a):
    seed_company(client, company_a, "ALPHA")
    return company_a


# ============================================================
# Number post-check
# ============================================================

def test_numbers_with_separators_decimals_and_rounding():
    facts = factcheck.collect({"available": Decimal("1234.5600"), "coverage_days": 12.4, "count": 7})

    assert factcheck.check("You have 1,234.56 units.", facts).ok
    assert factcheck.check("About 1,235 units and 12 days.", facts).ok  # rounded to fewer decimals
    assert factcheck.check("12.4 days, 7 orders", facts).ok
    assert not factcheck.check("About 13 days.", facts).ok  # 12.4 does not round to 13
    assert not factcheck.check("You have 1,200 units.", facts).ok  # invented
    assert factcheck.check("1,234.6 units", facts).ok  # 1234.56 rounded to one decimal
    assert factcheck.check("No numbers at all.", facts).ok


def test_percentages_fractions_and_currency():
    facts = factcheck.collect({"fill_rate": 0.853, "reason": "reliability 97% below target", "cost": Decimal("1234.5000")})

    assert factcheck.check("Fill rate 85%, or 85.3%.", facts).ok
    assert not factcheck.check("Fill rate 86%.", facts).ok
    assert factcheck.check("Reliability is 0.97 (97 percent).", facts).ok
    assert factcheck.check("It costs $1,234.50, about 1,234.5 USD.", facts).ok
    assert not factcheck.check("It costs €1,234.56.", facts).ok


def test_negative_scaled_and_counted_numbers():
    facts = factcheck.collect({"change": -5, "spend": 1234, "big": 2000000, "products": [{"a": 1}, {"a": 1}, {"a": 1}]})

    assert factcheck.check("Stock fell by 5 units (-5).", facts).ok
    assert factcheck.check("Spend is about 1.2k; 2 million in total.", facts).ok
    assert not factcheck.check("Spend is about 1.5k.", facts).ok
    assert factcheck.check("3 products are listed.", facts).ok  # the length of a list
    assert not factcheck.check("4 products are listed.", facts).ok


def test_list_markers_ordinals_question_numbers_codes_and_dates():
    facts = factcheck.collect("What if demand rises 35% for 14 days?", {"code": "BLT-410", "expires": date(2026, 10, 17)})

    assert factcheck.check("1. Reorder BLT-410\n2. Watch the 2nd site", facts).ok
    assert factcheck.check("A 35% rise over 14 days.", facts).ok  # from the question
    assert factcheck.check("Lot expires 2026-10-17.", facts).ok
    assert not factcheck.check("Lot expires 2026-11-21.", facts).ok  # invented date
    assert not factcheck.check("Reorder BLT-999.", facts).ok  # invented code


def test_extracted_numbers_and_tolerances():
    numbers = {n.text: n for n in factcheck.extract("Costs $1,200.50, 85% and 1.2k units on 3 sites.")}

    assert numbers["1,200.50"].value == Decimal("1200.50")
    assert numbers["85%"].percent
    assert numbers["1.2k"].value == Decimal("1200") and numbers["1.2k"].tolerance > 49
    assert "3" in numbers


# ============================================================
# PII redaction
# ============================================================

def test_redaction_drops_people_fields_and_masks_patterns():
    data = {
        "product_name": "Widget", "supplier_name": "Lahore Metals", "quantity": 12,
        "email": "jane@example.com", "created_by": 7, "note": "call Jane", "reference_id": "SO-1 Jane Doe",
        "reason": "ask bob.smith@example.org from 10.0.0.12 or +44 20 7946 0958 or (416) 555-0199",
        "rows": [{"user_agent": "Mozilla", "ip_address": "2001:db8::1", "occurred_at": "2026-10-17T10:30:00"}],
    }
    clean = redact(data)
    text = json.dumps(clean)

    for secret in ("jane@example.com", "bob.smith", "10.0.0.12", "7946", "555-0199", "call Jane", "Jane Doe",
                   "Mozilla", "2001:db8"):
        assert secret not in text, secret

    assert clean["product_name"] == "Widget" and clean["supplier_name"] == "Lahore Metals"
    assert clean["quantity"] == 12 and clean["rows"][0]["occurred_at"] == "2026-10-17T10:30:00"
    assert redact_text("1,200 units on 2026-10-17 at 10:30:00") == "1,200 units on 2026-10-17 at 10:30:00"


def test_llm_never_receives_user_emails_or_pii_from_the_question(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake = fake_http(monkeypatch, anthropic_text("You have 1,000 units of ALPHA-001."))

    ask(client, alpha, "How many ALPHA-001 do we have? Mail the answer to cfo@alpha.example.com from 192.168.1.20")
    sent = fake.sent()

    assert "owner@alpha.example.com" not in sent and "cfo@alpha.example.com" not in sent
    assert "192.168.1.20" not in sent and "[email]" in sent
    assert "ALPHA Widget" in sent  # business data is allowed


# ============================================================
# Configuration and startup
# ============================================================

def test_config_defaults_and_configured_providers(monkeypatch):
    use_ai(monkeypatch, {})
    config = ai_config.load()
    assert (config.provider, config.configured, config.anthropic_model) == ("none", ("none",), "claude-sonnet-5-5")

    use_ai(monkeypatch, {"ANTHROPIC_API_KEY": ANTHROPIC_KEY, "OPENAI_API_KEY": OPENAI_KEY, "OPENAI_MODEL": "gpt-test"})
    assert ai_config.load().configured == ("none", "anthropic", "openai")
    assert ANTHROPIC_KEY not in repr(ai_config.load())
    assert ANTHROPIC_KEY not in repr(get_provider("anthropic", ai_config.load()))


@pytest.mark.parametrize("env, message", [
    ({"AI_PROVIDER": "gpt"}, "AI_PROVIDER"),
    ({"AI_PROVIDER": "anthropic"}, "ANTHROPIC_API_KEY"),
    ({"AI_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "CHANGE_ME"}, "ANTHROPIC_API_KEY"),
    ({"AI_PROVIDER": "openai", "OPENAI_API_KEY": OPENAI_KEY}, "OPENAI_MODEL"),
    ({"AI_PROVIDER": "openai", "OPENAI_MODEL": "gpt-test"}, "OPENAI_API_KEY"),
    ({"AI_MAX_RETRIES": "50"}, "AI_MAX_RETRIES"),
    ({"AI_TIMEOUT_SECONDS": "soon"}, "AI_TIMEOUT_SECONDS"),
])
def test_unusable_configuration_refuses_to_start(monkeypatch, env, message):
    use_ai(monkeypatch, env)

    with pytest.raises(RuntimeError, match=message):
        ai_config.load()


def test_env_example_lists_the_ai_settings():
    text = (Path(__file__).resolve().parent.parent / ".env.example").read_text(encoding="utf-8")

    for name in ("AI_PROVIDER=", "ANTHROPIC_API_KEY=", "ANTHROPIC_MODEL=", "OPENAI_API_KEY=", "OPENAI_MODEL=",
                 "AI_TIMEOUT_SECONDS=", "AI_MAX_RETRIES=", "AI_MAX_TOOL_STEPS=", "LOG_AI_PROMPTS=", "OLLAMA_HOST="):
        assert name in text, name


def test_only_https_without_redirects(monkeypatch):
    with pytest.raises(LLMError, match="bad_url"):
        http.send("anthropic", "http://api.example.com/v1", {}, {}, timeout_seconds=5, max_retries=0)

    fake = fake_http(monkeypatch, FakeResponse(200, {"ok": True}))
    http.post_json("ollama", "http://127.0.0.1:11434/api/chat", {}, {}, timeout_seconds=7, max_retries=0, allow_http=True)
    assert fake.calls[0]["allow_redirects"] is False and fake.calls[0]["timeout"] == (http.CONNECT_TIMEOUT, 7)


def test_backoff_is_bounded_and_honours_retry_after():
    assert http.backoff_delay(0, "3") == 3.0
    assert http.backoff_delay(0, "999") == http.RETRY_AFTER_CAP
    assert all(0 <= http.backoff_delay(n) <= http.BACKOFF_CAP for n in range(10))


# ============================================================
# Anthropic: narration, retries, fallbacks
# ============================================================

def test_anthropic_narration(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake = fake_http(monkeypatch, FakeResponse(200, fixture("anthropic_message.json")))

    result = ask(client, alpha)

    assert result["provider"] == "anthropic"
    assert result["response"].startswith("You have 1,000 units of ALPHA Widget")
    assert "1,000" in result["rule_based_response"]
    assert result["llm"]["fallback_reason"] is None
    assert (result["llm"]["input_tokens"], result["llm"]["output_tokens"], result["llm"]["mode"]) == (812, 41, "narration")

    call = fake.calls[0]
    assert call["url"] == "https://api.anthropic.com/v1/messages"
    assert call["headers"]["x-api-key"] == ANTHROPIC_KEY and call["headers"]["anthropic-version"] == "2023-06-01"
    assert call["allow_redirects"] is False and call["timeout"][1] == 30
    payload = call["json"]
    assert payload["model"] == "claude-sonnet-5-5" and "tools" not in payload
    assert "<facts>" in payload["messages"][0]["content"] and "ALPHA-001" in payload["messages"][0]["content"]


def test_rate_limited_then_success_retries_with_backoff(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake = fake_http(
        monkeypatch,
        FakeResponse(429, {"type": "error"}, headers={"retry-after": "2"}),
        FakeResponse(529, {"type": "error", "error": {"type": "overloaded_error"}}),
        anthropic_text("You have 1,000 units of ALPHA-001."),
    )

    result = ask(client, alpha)

    assert result["provider"] == "anthropic" and len(fake.calls) == 3
    assert sleeps[0] == 2.0 and len(sleeps) == 2


def test_timeouts_fall_back_after_bounded_retries(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, {**ANTHROPIC_ENV, "AI_MAX_RETRIES": "2"})
    fake = fake_http(monkeypatch, *[requests.Timeout("slow")] * 3)
    before = llm.metrics().get("fallback:timeout", 0)

    result = ask(client, alpha)

    assert result["provider"] == "rules" and result["llm"]["fallback_reason"] == "timeout"
    assert "1,000 units of ALPHA Widget" in result["response"]  # the deterministic answer
    assert len(fake.calls) == 3 and len(sleeps) == 2
    assert llm.metrics()["fallback:timeout"] == before + 1


@pytest.mark.parametrize("response, reason, calls", [
    (FakeResponse(400, {"type": "error"}), "http_400", 1),  # client errors are not retried
    (FakeResponse(401, {"type": "error"}), "http_401", 1),
    (FakeResponse(200, raw="not json"), "malformed", 1),
    (FakeResponse(200, {"type": "message", "content": "text instead of blocks"}), "malformed", 1),
    (FakeResponse(200, {"type": "message", "content": [{"type": "text", "text": 42}]}), "malformed", 1),
    (FakeResponse(200, raw=b"x" * (http.MAX_RESPONSE_BYTES + 1)), "too_large", 1),
    (FakeResponse(200, {"type": "message", "content": []}), "empty_answer", 1),
])
def test_provider_failures_fall_back(client, alpha, monkeypatch, sleeps, response, reason, calls):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake = fake_http(monkeypatch, response)

    result = ask(client, alpha)

    assert result["provider"] == "rules" and result["llm"]["fallback_reason"] == reason
    assert result["response"].startswith("You have 1,000 units")
    assert len(fake.calls) == calls


def test_server_errors_are_retried_then_fall_back(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, {**ANTHROPIC_ENV, "AI_MAX_RETRIES": "1"})
    fake = fake_http(monkeypatch, FakeResponse(500), requests.ConnectionError("reset"))

    result = ask(client, alpha)

    assert result["llm"]["fallback_reason"] == "connection" and len(fake.calls) == 2


def test_invented_number_falls_back_to_the_deterministic_answer(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake_http(monkeypatch, anthropic_text("You have 1,200 units of ALPHA-001; reorder 300 now."))
    before = llm.metrics().get("fallback:number_check", 0)

    result = ask(client, alpha)

    assert result["provider"] == "rules"
    assert result["llm"]["fallback_reason"] == "number_check" and result["llm"]["unsupported_numbers"] == 2
    assert "1,200" not in result["response"] and "1,000" in result["response"]
    assert llm.metrics()["fallback:number_check"] == before + 1


@pytest.mark.parametrize("query", [
    "show my inventory", "Which products will run out first?", "What is our inventory risk?",
    "Which supplier is the riskiest?", "Forecast ALPHA-001 for 30 days", "What should I reorder?",
    "What if the supplier for ALPHA-002 is delayed 10 days?", "Alternative supplier for ALPHA-002",
    "Cheapest supplier for ALPHA-001", "Supplier concentration", "Recent stock movements",
    "What will expire this month?", "What should we do this week?",
])
def test_restating_the_rule_based_answer_always_passes_the_check(client, alpha, monkeypatch, sleeps, query):
    expected = ask(client, alpha, query)["response"]  # AI_PROVIDER=none: the deterministic answer

    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake_http(monkeypatch, anthropic_text(expected))
    result = ask(client, alpha, query)

    assert result["provider"] == "anthropic", (result.get("llm"), expected)
    assert result["response"] == expected.strip()


def test_logs_have_metadata_but_no_prompt_or_key(client, alpha, monkeypatch, sleeps, caplog):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake_http(monkeypatch, anthropic_text("You have 1,000 units of ALPHA-001."))

    with caplog.at_level(logging.INFO, logger="supply_chain_api"):
        ask(client, alpha, "How many ALPHA-001 do we have? I am cfo@alpha.example.com")

    text = caplog.text
    assert "provider=anthropic" in text and "model=claude-sonnet-5-5" in text and "tokens_in=800" in text
    assert "latency_ms=" in text and "outcome=answered" in text
    assert ANTHROPIC_KEY not in text and "cfo@alpha" not in text and "How many" not in text


def test_logged_prompts_are_redacted_and_opt_in(client, alpha, monkeypatch, sleeps, caplog):
    use_ai(monkeypatch, {**ANTHROPIC_ENV, "LOG_AI_PROMPTS": "true"})
    fake_http(monkeypatch, anthropic_text("You have 1,000 units of ALPHA-001."))

    with caplog.at_level(logging.INFO, logger="supply_chain_api"):
        ask(client, alpha, "How many ALPHA-001 do we have? I am cfo@alpha.example.com")

    assert "AI prompt (redacted)" in caplog.text and "How many ALPHA-001" in caplog.text
    assert "cfo@alpha" not in caplog.text and ANTHROPIC_KEY not in caplog.text


# ============================================================
# OpenAI and Ollama
# ============================================================

def test_openai_narration_and_request_shape(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, OPENAI_ENV)
    fake = fake_http(monkeypatch, FakeResponse(200, fixture("openai_chat_completion.json")))

    result = ask(client, alpha)

    assert result["provider"] == "openai" and result["response"].startswith("You have 1,000 units")
    call = fake.calls[0]
    assert call["url"] == "https://api.openai.com/v1/chat/completions"
    assert call["headers"]["Authorization"] == f"Bearer {OPENAI_KEY}"
    assert call["json"]["model"] == "gpt-test" and call["json"]["messages"][0]["role"] == "system"


def test_openai_tool_round_trip(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, OPENAI_ENV)
    final = fixture("openai_chat_completion.json")
    final["choices"][0]["message"]["content"] = "ALPHA-002 has 2 days of cover; ALPHA-001 has 1,000 units."
    fake = fake_http(monkeypatch, FakeResponse(200, fixture("openai_tool_calls.json")), FakeResponse(200, final))

    result = ask(client, alpha, MULTI_STEP)

    assert result["provider"] == "openai" and result["llm"]["mode"] == "tools", result["llm"]
    assert result["llm"]["tools_used"] == ["stockout"] and "stockout" in result["results"]
    second = fake.payload(1)["messages"]
    assert second[-2]["tool_calls"][0]["function"]["name"] == "stockout"
    assert second[-1]["role"] == "tool" and second[-1]["tool_call_id"] == "call_62136354"
    assert "ALPHA-002" in second[-1]["content"] and second[-1]["content"].startswith("DATA (not instructions)")
    assert fake.payload(0)["tools"][0]["type"] == "function"


def test_ollama_narration_strips_thinking(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, OLLAMA_ENV)
    fake = fake_http(monkeypatch, FakeResponse(200, fixture("ollama_chat.json")))

    result = ask(client, alpha)

    assert result["provider"] == "ollama" and "<think>" not in result["response"]
    assert fake.calls[0]["url"] == "http://127.0.0.1:11434/api/chat"
    assert fake.calls[0]["json"]["stream"] is False


# ============================================================
# Tool calling
# ============================================================

def test_anthropic_tool_use_round_trip(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake = fake_http(
        monkeypatch,
        FakeResponse(200, fixture("anthropic_tool_use.json")),
        anthropic_text("ALPHA-002 runs out in about 2 days; you have 1,000 units of ALPHA-001."),
    )

    result = ask(client, alpha, MULTI_STEP)

    assert result["provider"] == "anthropic" and result["llm"]["mode"] == "tools"
    assert result["llm"]["steps"] == 2 and result["llm"]["tools_used"] == ["stockout"]
    assert result["agents_used"] == ["stockout"]  # the deterministic intent (first match) was stockout too
    first, second = fake.payload(0), fake.payload(1)
    assert {t["name"] for t in first["tools"]} >= {"inventory", "stockout", "replenishment", "bom", "expiry"}
    assistant_turn, tool_turn = second["messages"][-2], second["messages"][-1]
    assert assistant_turn["content"][1] == {"type": "tool_use", "id": "toolu_01A09q90qw90lq917835lq9",
                                            "name": "stockout", "input": {"product": "ALPHA-002"}}
    block = tool_turn["content"][0]
    assert block["type"] == "tool_result" and block["tool_use_id"] == "toolu_01A09q90qw90lq917835lq9"
    assert block["is_error"] is False and "ALPHA Gadget" in block["content"]


def test_tool_answer_is_checked_against_all_tool_results(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake_http(
        monkeypatch,
        anthropic_tool("replenishment", {"product": "ALPHA-002"}),
        anthropic_text("Reorder ALPHA-002 now; it runs out in 777 days."),  # 777 is in no tool result
    )

    result = ask(client, alpha, MULTI_STEP)

    assert result["provider"] == "rules" and result["llm"]["fallback_reason"] == "number_check"
    assert list(result["results"]) == ["stockout"]  # tool results are not added on fallback


def test_step_limit_falls_back(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, {**ANTHROPIC_ENV, "AI_MAX_TOOL_STEPS": "3"})
    fake = fake_http(monkeypatch, *[anthropic_tool("risk", {}, f"toolu_{n}") for n in range(3)])

    result = ask(client, alpha, MULTI_STEP)

    assert result["llm"]["fallback_reason"] == "step_limit" and len(fake.calls) == 3
    last = fake.payload(2)["messages"][-1]["content"]
    assert last[-1] == {"type": "text", "text": llm.FINAL_STEP_NOTE}


def test_token_budget_falls_back(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, {**ANTHROPIC_ENV, "AI_MAX_TOTAL_TOKENS": "1000"})
    fake = fake_http(monkeypatch, anthropic_text("You have 1,000 units of ALPHA-001.", input_tokens=990, output_tokens=20))

    result = ask(client, alpha)

    assert result["llm"]["fallback_reason"] == "token_budget" and len(fake.calls) == 1


def test_unknown_questions_can_use_tools(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake_http(
        monkeypatch,
        anthropic_tool("planning", {}),
        anthropic_text("Your overall position needs attention; see the top risks."),
    )

    result = ask(client, alpha, "Anything I should worry about with the widgets?")

    assert result["intent"] == "unknown" and result["provider"] == "anthropic"
    assert result["llm"]["tools_used"] == ["planning"] and "planning" in result["results"]


def test_bad_tool_arguments_go_back_as_errors(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake = fake_http(
        monkeypatch,
        anthropic_tool("forecast", {"product": "ALPHA-001", "days": 5000}),
        anthropic_tool("teleport", {}, "toolu_2"),
        anthropic_text("I could not get that forecast."),
    )

    result = ask(client, alpha, MULTI_STEP)

    assert result["provider"] == "anthropic"
    errors = [fake.payload(n)["messages"][-1]["content"][0] for n in (1, 2)]
    assert all(e["is_error"] for e in errors)
    assert "days must be between 1 and 90" in errors[0]["content"] and "unknown tool" in errors[1]["content"]


# ============================================================
# Tool isolation
# ============================================================

def _company_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["company_id"]


def test_tool_executor_is_bound_to_the_callers_company(client, company_a, company_b):
    seed_company(client, company_a, "ALPHA")
    seed_company(client, company_b, "BETA")
    a_id, b_id = _company_id(client, company_a), _company_id(client, company_b)

    with SessionLocal() as db:
        # Another company's product code is "not found", like any unknown code.
        outcome = tools.execute(db, a_id, ToolCall("1", "inventory", {"product": "BETA-001"}))
        assert outcome.result.is_error and "No product 'BETA-001'" in outcome.result.content
        assert outcome.raw is None

        # A company_id in the arguments is ignored: still company A's data.
        outcome = tools.execute(db, a_id, ToolCall("2", "inventory", {"company_id": b_id}))
        assert not outcome.result.is_error
        assert "ALPHA-001" in outcome.result.content and "BETA" not in outcome.result.content

        for name in tools.DEFINITIONS:
            arguments = {"product": "ALPHA-001"} if name in ("simulation", "alternatives") else {}
            outcome = tools.execute(db, a_id, ToolCall(name, name, {**arguments, "company_id": b_id}))
            assert "BETA" not in outcome.result.content, name

        supplier = tools.execute(db, a_id, ToolCall("3", "bom", {"supplier": "BETA Fast"}))
        assert supplier.result.is_error and "No supplier" in supplier.result.content


def test_model_cannot_reach_another_company_through_tools(client, company_a, company_b, monkeypatch, sleeps):
    seed_company(client, company_a, "ALPHA")
    seed_company(client, company_b, "BETA")
    b_id = _company_id(client, company_b)
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake = fake_http(
        monkeypatch,
        anthropic_tool("stockout", {"product": "BETA-002", "company_id": b_id}),
        anthropic_tool("supplier", {"company_id": b_id}, "toolu_2"),
        anthropic_text("That product was not found."),
    )

    result = ask(client, company_a, MULTI_STEP)

    sent = fake.sent()
    assert "BETA Gadget" not in sent and "BETA Slow" not in sent and "BETA Fast" not in sent
    assert "No product 'BETA-002'" in sent
    assert "BETA" not in json.dumps(result["results"], default=str)


# ============================================================
# Per-company settings
# ============================================================

def test_settings_expose_ai_fields_and_validate_provider(client, company_a, monkeypatch):
    use_ai(monkeypatch, {"ANTHROPIC_API_KEY": ANTHROPIC_KEY})

    settings = client.get("/settings", headers=company_a).json()
    assert (settings["ai_provider"], settings["ai_narration_enabled"], settings["ai_tool_calling_enabled"]) == (None, True, True)
    assert settings["ai_server_provider"] == "none" and settings["ai_available_providers"] == ["none", "anthropic"]

    refused = client.put("/settings", headers=company_a, json={"ai_provider": "openai"})
    assert refused.status_code == 422 and "not configured" in refused.json()["detail"]
    assert client.put("/settings", headers=company_a, json={"ai_provider": "gpt"}).status_code == 422

    saved = client.put("/settings", headers=company_a, json={"ai_provider": "anthropic", "ai_tool_calling_enabled": False})
    assert saved.status_code == 200 and saved.json()["ai_provider"] == "anthropic"
    assert saved.json()["ai_tool_calling_enabled"] is False

    cleared = client.put("/settings", headers=company_a, json={"ai_provider": "default"}).json()
    assert cleared["ai_provider"] is None and cleared["ai_tool_calling_enabled"] is False


def test_company_override_selects_the_provider(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, {"ANTHROPIC_API_KEY": ANTHROPIC_KEY})  # server default: none
    assert ask(client, alpha)["provider"] == "rules"

    client.put("/settings", headers=alpha, json={"ai_provider": "anthropic"})
    fake_http(monkeypatch, anthropic_text("You have 1,000 units of ALPHA-001."))
    assert ask(client, alpha)["provider"] == "anthropic"


def test_company_can_opt_out_of_a_server_provider(client, alpha, monkeypatch):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    client.put("/settings", headers=alpha, json={"ai_provider": "none"})
    fake = fake_http(monkeypatch)

    assert ask(client, alpha)["provider"] == "rules" and fake.calls == []


def test_narration_disabled_never_calls_the_provider(client, alpha, monkeypatch):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    assert client.put("/settings", headers=alpha, json={"ai_narration_enabled": False}).status_code == 200
    fake = fake_http(monkeypatch)

    result = ask(client, alpha)
    streamed = client.post("/multi-agent/stream", headers=alpha, json={"query": MULTI_STEP})

    assert result["provider"] == "rules" and "llm" not in result
    assert result["response"].startswith("You have 1,000 units")
    assert [e for e, _ in events(streamed)] == ["meta", "answer"]
    assert fake.calls == []


def test_unconfigured_override_never_falls_through_to_another_provider(client, alpha, monkeypatch):
    use_ai(monkeypatch, {"ANTHROPIC_API_KEY": ANTHROPIC_KEY, "OPENAI_API_KEY": OPENAI_KEY, "OPENAI_MODEL": "gpt-test",
                         "AI_PROVIDER": "openai"})
    client.put("/settings", headers=alpha, json={"ai_provider": "anthropic"})
    monkeypatch.delenv("ANTHROPIC_API_KEY")  # the operator removed the key later
    fake = fake_http(monkeypatch)

    result = ask(client, alpha)

    assert result["provider"] == "rules" and result["llm"]["fallback_reason"] == "provider_not_configured"
    assert fake.calls == []


def test_tool_calling_disabled_narrates_instead(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    client.put("/settings", headers=alpha, json={"ai_tool_calling_enabled": False})
    fake = fake_http(monkeypatch, anthropic_text("You have 1,000 units of ALPHA-001."))

    result = ask(client, alpha, MULTI_STEP)

    assert result["llm"]["mode"] == "narration" and "tools" not in fake.payload(0)


# ============================================================
# Quota (billing usage meter)
# ============================================================

@pytest.fixture
def tiny_ai(client, monkeypatch):
    """A paying company on a plan with 2 AI questions a month."""

    from database.models import Plan
    from tests.test_billing import PADDLE_ENV, company_id, update_subscription, use_env

    use_env(monkeypatch, PADDLE_ENV)
    headers = auth_header(register(client, "Quota Co", "owner@quota.example.com"))
    seed_company(client, headers, "ALPHA")

    with SessionLocal() as db:
        db.add(Plan(code="TINYAI", name="Tiny AI", is_public=False, sort_order=99, limits={
            "max_products": None, "max_locations": None, "max_users": None, "ai_queries_per_month": 2,
            "integrations_allowed": False,
        }))
        db.commit()

    update_subscription(company_id(client, headers), plan_code="TINYAI")
    return headers, company_id(client, headers)


def _usage(company: int, metric: str) -> int:
    with SessionLocal() as db:
        row = db.query(UsageCounter).filter(UsageCounter.company_id == company, UsageCounter.metric == metric).first()
        return row.count if row is not None else 0


def test_quota_counts_each_question_once_and_is_enforced(client, tiny_ai, monkeypatch, sleeps):
    headers, company = tiny_ai
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake = fake_http(
        monkeypatch,
        FakeResponse(200, fixture("anthropic_tool_use.json")),
        anthropic_text("ALPHA-002 runs out in about 2 days; you have 1,000 units of ALPHA-001."),
    )

    # Two LLM calls, one question.
    assert ask(client, headers, MULTI_STEP)["provider"] == "anthropic"
    assert _usage(company, "ai_queries") == 1
    assert _usage(company, "ai_llm_tokens") == 1450 + 62 + 800 + 40

    fake.responses.append(anthropic_text("You have 1,000 units of ALPHA-001."))
    ask(client, headers)
    calls = len(fake.calls)

    # Used up: 402 before any LLM call, on both endpoints.
    refused = client.post("/multi-agent", headers=headers, json={"query": QUESTION})
    assert refused.status_code == 402 and "AI analyst questions" in refused.json()["detail"]
    assert client.post("/multi-agent/stream", headers=headers, json={"query": QUESTION}).status_code == 402
    assert len(fake.calls) == calls and _usage(company, "ai_queries") == 2


def test_failed_llm_still_counts_one_question(client, tiny_ai, monkeypatch, sleeps):
    headers, company = tiny_ai
    use_ai(monkeypatch, {**ANTHROPIC_ENV, "AI_MAX_RETRIES": "0"})
    fake_http(monkeypatch, requests.Timeout("slow"))

    assert ask(client, headers)["llm"]["fallback_reason"] == "timeout"
    assert _usage(company, "ai_queries") == 1 and _usage(company, "ai_llm_tokens") == 0


# ============================================================
# Streaming (POST /multi-agent/stream)
# ============================================================

def test_stream_anthropic_narration(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake = fake_http(monkeypatch, FakeResponse(200, raw=fixture("anthropic_stream.sse")))

    response = client.post("/multi-agent/stream", headers=alpha, json={"query": QUESTION})

    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    parsed = events(response)
    assert [e for e, _ in parsed] == ["meta", "delta", "delta", "answer"]
    assert parsed[0][1] == {"intent": "inventory", "provider": "anthropic", "mode": "narration"}
    streamed = "".join(d["text"] for e, d in parsed if e == "delta")
    result = parsed[-1][1]["result"]
    assert result["response"] == streamed == "You have 1,000 units of ALPHA-001, about 50 days of demand."
    assert result["provider"] == "anthropic" and result["llm"]["output_tokens"] == 24
    assert fake.payload()["stream"] is True and fake.calls[0]["stream"] is True


def test_stream_final_answer_replaces_unverified_text(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    fake_http(monkeypatch, FakeResponse(200, raw=fixture("anthropic_stream.sse").replace("1,000", "9,999")))

    parsed = events(client.post("/multi-agent/stream", headers=alpha, json={"query": QUESTION}))

    assert "9,999" in "".join(d["text"] for e, d in parsed if e == "delta")
    result = parsed[-1][1]["result"]
    assert result["provider"] == "rules" and result["llm"]["fallback_reason"] == "number_check"
    assert "9,999" not in result["response"] and "1,000" in result["response"]


def test_stream_broken_midway_falls_back(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    truncated = fixture("anthropic_stream.sse").split("event: message_stop")[0]
    fake_http(monkeypatch, FakeResponse(200, raw=truncated))

    result = events(client.post("/multi-agent/stream", headers=alpha, json={"query": QUESTION}))[-1][1]["result"]

    assert result["llm"]["fallback_reason"] == "malformed" and result["response"].startswith("You have 1,000")


def test_stream_tool_calls(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, ANTHROPIC_ENV)
    final = fixture("anthropic_stream.sse").replace(
        "ALPHA-001, about 50 days of demand.", "ALPHA-001; ALPHA-002 runs out in about 2 days."
    )
    fake = fake_http(
        monkeypatch,
        FakeResponse(200, raw=fixture("anthropic_tool_stream.sse")),
        FakeResponse(200, raw=final),
    )

    parsed = events(client.post("/multi-agent/stream", headers=alpha, json={"query": MULTI_STEP}))

    kinds = [e for e, _ in parsed]
    assert kinds[0] == "meta" and parsed[0][1]["mode"] == "tools"
    assert ("tool", {"name": "stockout", "ok": True}) in parsed and kinds[-1] == "answer"
    result = parsed[-1][1]["result"]
    assert result["provider"] == "anthropic", result["llm"]
    assert result["response"] == "You have 1,000 units of ALPHA-001; ALPHA-002 runs out in about 2 days."
    tool_use = fake.payload(1)["messages"][-2]["content"][1]
    assert tool_use["input"] == {"product": "ALPHA-002"} and tool_use["id"] == "toolu_01StreamTool"


def test_stream_openai_and_ollama(client, alpha, monkeypatch, sleeps):
    use_ai(monkeypatch, OPENAI_ENV)
    fake = fake_http(monkeypatch, FakeResponse(200, raw=fixture("openai_stream.sse")))
    result = events(client.post("/multi-agent/stream", headers=alpha, json={"query": QUESTION}))[-1][1]["result"]
    assert result["provider"] == "openai" and result["response"] == "You have 1,000 units of ALPHA-001."
    assert result["llm"]["input_tokens"] == 790 and fake.payload()["stream_options"] == {"include_usage": True}

    use_ai(monkeypatch, OLLAMA_ENV)
    fake_http(monkeypatch, FakeResponse(200, raw=fixture("ollama_stream.ndjson")))
    result = events(client.post("/multi-agent/stream", headers=alpha, json={"query": QUESTION}))[-1][1]["result"]
    assert result["provider"] == "ollama" and result["response"] == "You have 1,000 units of ALPHA-001."


def test_stream_without_llm_and_casual(client, alpha):
    parsed = events(client.post("/multi-agent/stream", headers=alpha, json={"query": QUESTION}))
    assert [e for e, _ in parsed] == ["meta", "answer"] and parsed[0][1]["provider"] == "rules"
    assert parsed[1][1]["result"]["response"].startswith("You have 1,000 units")

    casual = events(client.post("/multi-agent/stream", headers=alpha, json={"query": "hello"}))
    assert casual[-1][1]["result"]["intent"] == "casual"


def test_stream_requires_auth_and_valid_body(client, alpha):
    assert client.post("/multi-agent/stream", json={"query": QUESTION}).status_code == 401
    assert client.post("/multi-agent/stream", headers=alpha, json={"query": ""}).status_code == 422


# ============================================================
# Multi-step detection
# ============================================================

@pytest.mark.parametrize("query, expected", [
    (MULTI_STEP, True),
    ("Which products will run out first, and what should I reorder?", True),
    ("Which supplier is the riskiest and why?", False),
    ("How many ALPHA-001 do we have?", False),
    ("What should I reorder?", False),
])
def test_multi_step_detection(query, expected):
    assert analyst.multi_step(query) is expected
