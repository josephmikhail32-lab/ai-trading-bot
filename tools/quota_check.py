"""
One-shot headroom check across all three AI providers.
Run anytime to see what's burned and what's left.
"""
import os
import sys
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config


def _probe(name: str, url: str, headers: dict, body: dict) -> None:
    print(f"\n=== {name} ===")
    try:
        r = requests.post(url, headers=headers, json=body, timeout=15)
        print(f"  status: {r.status_code}")
        for k, v in r.headers.items():
            if "ratelimit" in k.lower() or "retry-after" in k.lower():
                print(f"  {k}: {v}")
        if r.status_code >= 400:
            print(f"  body: {r.text[:300]}")
    except Exception as e:
        print(f"  ERR: {e}")


def main() -> None:
    tiny = {"messages": [{"role": "user", "content": "ping"}], "max_tokens": 5}

    # Groq 70b
    if config.GROQ_API_KEY:
        _probe(
            "Groq llama-3.3-70b-versatile",
            "https://api.groq.com/openai/v1/chat/completions",
            {"Authorization": f"Bearer {config.GROQ_API_KEY}", "Content-Type": "application/json"},
            {**tiny, "model": "llama-3.3-70b-versatile"},
        )
        _probe(
            "Groq llama-3.1-8b-instant",
            "https://api.groq.com/openai/v1/chat/completions",
            {"Authorization": f"Bearer {config.GROQ_API_KEY}", "Content-Type": "application/json"},
            {**tiny, "model": "llama-3.1-8b-instant"},
        )

    # Cerebras
    cb = getattr(config, "CEREBRAS_API_KEY", "") or os.getenv("CEREBRAS_API_KEY", "")
    if cb:
        _probe(
            "Cerebras zai-glm-4.7",
            "https://api.cerebras.ai/v1/chat/completions",
            {"Authorization": f"Bearer {cb}", "Content-Type": "application/json"},
            {**tiny, "model": "zai-glm-4.7"},
        )
        _probe(
            "Cerebras gpt-oss-120b",
            "https://api.cerebras.ai/v1/chat/completions",
            {"Authorization": f"Bearer {cb}", "Content-Type": "application/json"},
            {**tiny, "model": "gpt-oss-120b"},
        )

    # Gemini doesn't expose rate-limit headers — check via models list
    if config.GEMINI_API_KEY:
        print("\n=== Gemini 2.5 Flash ===")
        try:
            r = requests.get(
                f"https://generativelanguage.googleapis.com/v1beta/models?key={config.GEMINI_API_KEY}",
                timeout=10,
            )
            print(f"  status: {r.status_code} (200 = key valid)")
            if r.status_code != 200:
                print(f"  body: {r.text[:200]}")
            else:
                print("  Gemini doesn't return per-request quota headers; check usage at")
                print("  https://aistudio.google.com/app/usage")
        except Exception as e:
            print(f"  ERR: {e}")


if __name__ == "__main__":
    main()
