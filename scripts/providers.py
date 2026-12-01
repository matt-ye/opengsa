"""Provider identity and cost boundaries; keys never cross provider endpoints."""
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]

# Free-tier safe micro-chunking capabilities across all 8 providers:
# input_limit=2200 (effective cap=2000 after safety_tokens=200), output_reserve=600
MICRO_CHUNK_INPUT_LIMIT = 2200
MICRO_CHUNK_OUTPUT_RESERVE = 600
MICRO_CHUNK_SAFETY_TOKENS = 200

VERIFIED_PROVIDER_CAPABILITIES = {
    "groq": {
        "host": "api.groq.com",
        "model": "qwen/qwen3.8-27b",
        "context_limit": 131042,
        "output_limit": 16384,
        "min_interval": 8.0,
        "uses_qwen_tokenizer": True,
    },
    "gemini": {
        "host": "generativelanguage.googleapis.com",
        "model": "gemini-3.5-flash-lite",
        "context_limit": 128000,
        "output_limit": 8192,
        "min_interval": 4.0,
        "uses_qwen_tokenizer": False,
    },
    "cerebras": {
        "host": "api.cerebras.ai",
        "model": "gpt-oss-120b",
        "context_limit": 65536,
        "output_limit": 8192,
        "min_interval": 2.0,
        "uses_qwen_tokenizer": False,
    },
    "mistral": {
        "host": "api.mistral.ai",
        "model": "mistral-small-latest",
        "context_limit": 32768,
        "output_limit": 8192,
        "min_interval": 2.0,
        "uses_qwen_tokenizer": False,
    },
    "sambanova": {
        "host": "api.sambanova.ai",
        "model": "Meta-Llama-3.3-70B-Instruct",
        "context_limit": 16384,
        "output_limit": 4096,
        "min_interval": 3.0,
        "uses_qwen_tokenizer": False,
    },
    "openrouter": {
        "host": "openrouter.ai",
        "model": "google/gemma-4-26b-a4b-it:free",
        "context_limit": 32768,
        "output_limit": 4096,
        "min_interval": 3.0,
        "uses_qwen_tokenizer": False,
    },
    "siliconflow": {
        "host": "api.siliconflow.com",
        "model": "Qwen/Qwen2.5-7B-Instruct",
        "context_limit": 32768,
        "output_limit": 4096,
        "min_interval": 2.0,
        "uses_qwen_tokenizer": False,
    },
    "nvidia": {
        "host": "integrate.api.nvidia.com",
        "model": "openai/gpt-oss-20b",
        "context_limit": 32768,
        "output_limit": 4096,
        "min_interval": 2.5,
        "uses_qwen_tokenizer": False,
    },
}

VERIFIED_MODELS_BY_HOST = {
    (spec["host"], spec["model"]): name
    for name, spec in VERIFIED_PROVIDER_CAPABILITIES.items()
}


def load_providers():
    return json.loads((ROOT / "data/model-providers.json").read_text(encoding="utf-8"))["providers"]


PROVIDERS = load_providers()


def build_model_limits(
    model_name,
    context_limit=131042,
    output_limit=16384,
    input_limit=MICRO_CHUNK_INPUT_LIMIT,
    output_reserve=MICRO_CHUNK_OUTPUT_RESERVE,
    safety_tokens=MICRO_CHUNK_SAFETY_TOKENS,
):
    """Build reviewed model capability bounds for request packing."""
    return {
        "model": model_name,
        "reviewed": True,
        "checked_on": "2026-11-03",
        "input_limit": int(input_limit),
        "context_limit": int(context_limit),
        "output_limit": int(output_limit),
        "output_reserve": int(output_reserve),
        "shared_context": True,
        "thinking_reserve": 0,
        "safety_tokens": int(safety_tokens),
        "max_request_bytes": 120000,
    }


def verified_model_limits(base_url, model_name):
    """Return reviewed model_limits for a verified (host, model), or None (fail-closed)."""
    host = urlsplit(base_url or "").hostname
    provider_name = VERIFIED_MODELS_BY_HOST.get((host, model_name))
    if not provider_name:
        return None
    spec = VERIFIED_PROVIDER_CAPABILITIES[provider_name]
    return build_model_limits(
        model_name,
        context_limit=spec["context_limit"],
        output_limit=spec["output_limit"],
    )


def conservative_token_estimate(payload):
    """Deterministic upper-bound token estimator for CJK + JSON envelopes across providers."""
    total = 128
    messages = payload.get("messages", []) if isinstance(payload, dict) else []
    for msg in messages:
        content = str(msg.get("content", "") if isinstance(msg, dict) else msg)
        cjk_chars = len(re.findall(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]", content))
        non_cjk_len = max(0, len(content) - cjk_chars)
        est = math.ceil(cjk_chars * 0.8 + non_cjk_len / 4.0)
        total += est + 32
    return int(total)


def provider_settings(provider, environ):
    info = PROVIDERS.get(provider)
    if info is None:
        raise ValueError("Unknown or retired provider")
    # Generic settings belong to the existing Groq key only, not every fallback.
    base = info["base_url"]
    model = environ.get(f"OPENGSA_{provider.upper()}_MODEL", "") or info["model"]
    if provider == "groq":
        base = environ.get("OPENGSA_MODEL_BASE_URL", "") or base
        model = environ.get("OPENGSA_MODEL_NAME", "") or model
    if provider == "siliconflow":
        region = environ.get("OPENGSA_SILICONFLOW_REGION", "unknown")
        if region not in ("cn", "com"):
            raise ValueError("SiliconFlow region must be confirmed (cn or com)")
        base = f"https://api.siliconflow.{region}/v1"
    if base not in info.get("allowed_base_urls", [info["base_url"]]):
        raise ValueError("Provider endpoint is not allowlisted")
    key_env = "OPENGSA_SELECTED_API_KEY" if environ.get("OPENGSA_SELECTED_API_KEY", "").strip() else next((k for k in info["key_envs"] if environ.get(k, "").strip()), info["key_envs"][0])
    return base, model, key_env
