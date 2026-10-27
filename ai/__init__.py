"""
Supply-chain AI assistant.

Design:
    1. Intent + entity extraction is deterministic (ai/intents.py).
    2. Every tool is a call into core.services with the company_id
       taken from the caller's JWT, so a prompt can never reach
       another tenant's data.
    3. An optional LLM (ai/llm.py, adapters in ai/providers/) rewrites the
       computed facts into prose, or picks among the tenant-bound tools
       (ai/tools.py) for multi-step questions (ai/analyst.py). Facts are
       PII-redacted first (ai/redact.py) and every number in the answer must
       appear in them (ai/factcheck.py). If the LLM is disabled, fails or
       states an unverified number, the rule-based answer is returned.
"""
