"""Check whether the AI proofreader settings in .env work.

Works with any OpenAI-compatible API: Ollama (local), Gemini, Groq, ...
Reads these from .env:
    LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, LLM_FALLBACK_MODELS, LLM_TIMEOUT_SECONDS
(the old QWEN_* names are also accepted)

Run from the project folder (venv active):
    python check_llm.py
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request


# ---------- read .env (no extra packages needed) ----------
def load_env(path=".env"):
    if not os.path.exists(path):
        print(f"❌ No .env file in {os.getcwd()}")
        sys.exit(1)
    with open(path, encoding="utf-8-sig") as f:  # utf-8-sig removes a Windows BOM
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key.strip(), value)
    print("✅ .env loaded")


def setting(name, default=""):
    """Read LLM_<name>, falling back to the old QWEN_<name>."""
    return os.getenv(f"LLM_{name}") or os.getenv(f"QWEN_{name}") or default


def split(value):
    return [m.strip() for m in (value or "").split(",") if m.strip()]


def call(url, api_key, body=None, timeout=30):
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST" if body is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def explain(code, base_url):
    if "11434" in base_url and code is None:
        return "Ollama is not running - start it with:  ollama serve"
    return {
        None: "could not connect - check LLM_BASE_URL and your internet",
        400: "bad request - check the model name / key",
        401: "API key rejected - check LLM_API_KEY",
        403: "key not allowed to use this model",
        404: "model not found - use a name from the list above (Ollama: `ollama list`)",
        429: "rate limit / free quota used up - wait and try again",
    }.get(code, "server error - try again later")


def main():
    load_env()

    base_url = setting("BASE_URL").rstrip("/")
    api_key = setting("API_KEY")
    timeout = int(setting("TIMEOUT_SECONDS", "60") or 60)
    models = list(dict.fromkeys(split(setting("MODEL")) + split(setting("FALLBACK_MODELS"))))

    # ---- 1. settings present? ----
    missing = [n for n, v in [("LLM_BASE_URL", base_url), ("LLM_API_KEY", api_key), ("LLM_MODEL", models)] if not v]
    if missing:
        print("❌ Missing in .env:", ", ".join(missing))
        sys.exit(1)
    print(f"✅ Base URL : {base_url}")
    print(f"✅ API key  : starts with {api_key[:4]}... (length {len(api_key)})")
    print(f"✅ Models   : {', '.join(models)}")
    print(f"✅ Timeout  : {timeout}s")

    # ---- 2. can we reach the server, and which models does it have? ----
    try:
        data = call(f"{base_url}/models", api_key, timeout=15)
        names = sorted(m.get("id", "").replace("models/", "") for m in data.get("data", []))
        print(f"\n✅ Server reachable. {len(names)} models available:")
        for n in names[:40]:
            print("    -", n)
        if len(names) > 40:
            print(f"    ... and {len(names) - 40} more")
    except urllib.error.HTTPError as e:
        print(f"\n⚠️  Could not list models ({e.code}: {explain(e.code, base_url)}). Testing anyway...")
    except Exception:
        print(f"\n❌ Cannot reach {base_url}: {explain(None, base_url)}")
        sys.exit(1)

    # ---- 3. send a real proofreading test to each model ----
    print("\nTesting each model (first reply from Ollama can be slow while the model loads):")
    prompt = "Fix the spelling and reply with only the corrected words: Febuary, Freinds, आमंत्रीत"
    working = []
    for model in models:
        start = time.time()
        try:
            r = call(
                f"{base_url}/chat/completions",
                api_key,
                {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0},
                timeout=timeout,
            )
            answer = r["choices"][0]["message"]["content"].strip().replace("\n", " ")
            print(f"  ✅ {model:30} {time.time() - start:5.1f}s -> {answer[:80]}")
            working.append(model)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="ignore")[:200]
            print(f"  ❌ {model:30} {e.code}: {explain(e.code, base_url)}")
            print(f"      {detail}")
        except TimeoutError:
            print(f"  ❌ {model:30} timed out after {timeout}s - raise LLM_TIMEOUT_SECONDS")
        except Exception as e:
            print(f"  ❌ {model:30} {explain(None, base_url)} ({e})")

    # ---- summary ----
    print()
    if working:
        print(f"🎉 Working: {', '.join(working)}")
        print("   Expected corrections: February, Friends, आमंत्रित")
    else:
        print("❌ No model worked. Fix the reason shown above, then run this again.")
        sys.exit(1)


if __name__ == "__main__":

    main()
