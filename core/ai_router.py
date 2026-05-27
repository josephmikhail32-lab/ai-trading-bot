"""
Multi-provider AI router with tiered models and graceful cascade fallback.

Providers wired (free tiers):
  - Cerebras llama-3.3-70b      — 14,400 RPD, hardware-accelerated, very fast
  - Gemini 2.5 Flash             — 1M TPD, fresh cutoff ~early 2025
  - Groq llama-3.3-70b-versatile — 100k TPD (quick to exhaust)
  - Groq llama-3.1-8b-instant    — 500k TPD

Cascade: if the primary fails (429, network, 5xx) we fall through.
Cerebras goes first because it has the highest free RPD of the bunch.
"""
import json
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.retry import with_retry
from core.time_context import context_block_for_prompt

# Lazy clients
_groq_client = None
_gemini_client = None
_cerebras_client = None


def _groq():
    global _groq_client
    if _groq_client is None:
        from groq import Groq
        _groq_client = Groq(api_key=config.GROQ_API_KEY)
    return _groq_client


def _gemini():
    global _gemini_client
    if _gemini_client is None:
        from google import genai
        _gemini_client = genai.Client(api_key=config.GEMINI_API_KEY)
    return _gemini_client


def _cerebras():
    global _cerebras_client
    if _cerebras_client is None:
        from cerebras.cloud.sdk import Cerebras
        _cerebras_client = Cerebras(api_key=config.CEREBRAS_API_KEY)
    return _cerebras_client


# ---------- Provider primitives ----------

def _call_groq(model: str, system: str, user: str, max_tokens: int, temperature: float) -> str:
    resp = _groq().chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
        temperature=temperature,
    )
    return resp.choices[0].message.content.strip()


def _call_cerebras(model: str, system: str, user: str, max_tokens: int, temperature: float) -> str:
    if not config.CEREBRAS_API_KEY:
        raise RuntimeError("CEREBRAS_API_KEY not set")
    # Cerebras max output cap is 16384 — clamp to be safe.
    capped = min(int(max_tokens), 8192)
    resp = _cerebras().chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_completion_tokens=capped,
        temperature=temperature,
    )
    return resp.choices[0].message.content.strip()


def _call_gemini(model: str, system: str, user: str, max_tokens: int, temperature: float) -> str:
    if not config.GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY not set")
    from google.genai import types
    client = _gemini()
    cfg_kwargs = {
        "system_instruction": system,
        "max_output_tokens": max_tokens,
        "temperature": temperature,
    }
    # Switch Gemini to JSON mode when the system prompt clearly wants JSON.
    if "ONLY valid JSON" in system or "ONLY JSON" in system or '\"action\"' in system or '\"enter\"' in system:
        cfg_kwargs["response_mime_type"] = "application/json"
    resp = client.models.generate_content(
        model=model,
        contents=user,
        config=types.GenerateContentConfig(**cfg_kwargs),
    )
    try:
        return resp.text.strip()
    except Exception:
        return resp.candidates[0].content.parts[0].text.strip()


# ---------- Tiered cascades ----------

TIER_SMART = [
    ("cerebras", "zai-glm-4.7"),
    ("cerebras", "gpt-oss-120b"),
    ("gemini",   "gemini-2.5-flash"),
    ("groq",     "llama-3.3-70b-versatile"),
    ("groq",     "llama-3.1-8b-instant"),
]

TIER_LIGHT = [
    ("cerebras", "gpt-oss-120b"),
    ("cerebras", "zai-glm-4.7"),
    ("gemini",   "gemini-2.5-flash"),
    ("groq",     "llama-3.1-8b-instant"),
    ("groq",     "llama-3.3-70b-versatile"),
]


def _cascade(tier: list, system: str, user: str, max_tokens: int, temperature: float) -> tuple[str, str]:
    """Try each provider in the tier in order. Returns (response_text, provider_used).
    Raises only if every provider fails."""
    last_err = None
    for provider, model in tier:
        try:
            if provider == "groq":
                out = _call_groq(model, system, user, max_tokens, temperature)
            elif provider == "gemini":
                out = _call_gemini(model, system, user, max_tokens, temperature)
            elif provider == "cerebras":
                out = _call_cerebras(model, system, user, max_tokens, temperature)
            else:
                continue
            return out, f"{provider}:{model}"
        except Exception as e:
            last_err = e
            try:
                from core.state import log
                log("ai_router", f"{provider}:{model} failed ({type(e).__name__}: {str(e)[:140]}) — trying next provider", "WARN")
            except Exception:
                pass
            continue
    raise RuntimeError(f"All providers in tier failed. Last error: {last_err}")


@with_retry(max_attempts=2, base_delay=1.0)
def ask_smart(system: str, user: str, max_tokens: int = 1024, temperature: float = 0.15) -> str:
    """Smart tier for real-money decisions. Prepends current-time context."""
    full_system = f"{context_block_for_prompt()}\n\n{system}"
    out, _ = _cascade(TIER_SMART, full_system, user, max_tokens, temperature)
    return out


@with_retry(max_attempts=2, base_delay=1.0)
def ask_light(system: str, user: str, max_tokens: int = 400, temperature: float = 0.3) -> str:
    """Light tier for routine scans, chat, narration. Prepends current-time context."""
    full_system = f"{context_block_for_prompt()}\n\n{system}"
    out, _ = _cascade(TIER_LIGHT, full_system, user, max_tokens, temperature)
    return out


def parse_json(raw: str) -> dict:
    """Best-effort JSON parser — handles models that wrap JSON in code fences,
    add prose around it, or return empty content."""
    if not raw or not raw.strip():
        return {}
    raw = raw.strip()
    # Strip markdown code fences (```json ... ``` or ``` ... ```)
    if raw.startswith("```"):
        lines = raw.split("\n")
        # Drop first line (```json or ```) and any trailing closing fence
        body = lines[1:]
        if body and body[-1].strip().startswith("```"):
            body = body[:-1]
        raw = "\n".join(body)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        s = raw.find("{")
        e = raw.rfind("}") + 1
        if s < 0 or e <= s:
            try:
                from core.state import log
                log("ai_router", f"Could not parse JSON from response: {raw[:200]!r}", "WARN")
            except Exception:
                pass
            return {}
        try:
            return json.loads(raw[s:e])
        except json.JSONDecodeError:
            return {}
