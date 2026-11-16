"""Which AI model Zola talks to, and what happens when a rate limit is hit."""
import zola_config as cfg


def chat_model(model: str, max_tokens: int | None = None, temperature: float = 0.4, effort: str | None = None):
    max_tokens = max_tokens or cfg.LLM_MAX_TOKENS
    if cfg.LLM_PROVIDER == "openai_compatible":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=model, base_url=cfg.LLM_BASE_URL or None, api_key=cfg.LLM_API_KEY or None,
            max_tokens=max_tokens, temperature=temperature, max_retries=1, timeout=90,
        )
    from langchain_groq import ChatGroq

    kwargs = dict(model=model, max_tokens=max_tokens, temperature=temperature, max_retries=1)
    if model.startswith("openai/gpt-oss"):
        # less hidden "thinking" = fewer tokens per request = fewer rate-limit hits
        kwargs["reasoning_effort"] = effort or cfg.LLM_REASONING_EFFORT
    return ChatGroq(**kwargs)


def models_for(purpose: str) -> list[str]:
    """Primary model first, then backups to try when it's rate limited."""
    primary = {"main": cfg.LLM_MODEL, "triage": cfg.LLM_TRIAGE_MODEL, "vision": cfg.LLM_VISION_MODEL}[purpose]
    chain = [primary] + ([] if purpose == "vision" else cfg.LLM_FALLBACK_MODELS + [cfg.LLM_MODEL])
    out = []
    for m in chain:
        if m and m not in out:
            out.append(m)
    return out


def is_rate_limit(err: Exception) -> bool:
    status = getattr(err, "status_code", None) or getattr(getattr(err, "response", None), "status_code", None)
    text = f"{type(err).__name__} {err}".lower()
    return status == 429 or "ratelimit" in text or "rate limit" in text or "rate_limit" in text or "429" in text


def is_model_unavailable(err: Exception) -> bool:
    text = str(err).lower()
    return "model" in text and any(k in text for k in ("not found", "decommissioned", "does not exist", "not available", "deprecated"))
