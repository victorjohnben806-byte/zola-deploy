"""Which AI model Zola talks to, and what happens when a rate limit is hit."""
import zola_config as cfg


def is_claude(model: str) -> bool:
    return (model or "").startswith("claude")


def chat_model(model: str, max_tokens: int | None = None, temperature: float = 0.4, effort: str | None = None):
    max_tokens = max_tokens or cfg.LLM_MAX_TOKENS
    if is_claude(model):
        from langchain_anthropic import ChatAnthropic

        # Claude 5.5 models reject temperature, top_p and top_k, so they're left out. Thinking is
        # adaptive; "effort" sets how much (low = quickest replies).
        kwargs = dict(model=model, max_tokens=max_tokens, max_retries=1, timeout=90)
        if cfg.ANTHROPIC_API_KEY:
            kwargs["api_key"] = cfg.ANTHROPIC_API_KEY
        fields = getattr(ChatAnthropic, "model_fields", None) or {}
        level = effort or cfg.CLAUDE_EFFORT
        if level and "effort" in fields:
            kwargs["effort"] = level
        return ChatAnthropic(**kwargs)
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
    """Model gone, provider overloaded/down, or the account is out of credit: try the backup model."""
    status = getattr(err, "status_code", None) or getattr(getattr(err, "response", None), "status_code", None)
    text = f"{type(err).__name__} {err}".lower()
    if status in (500, 502, 503, 504, 529) or "overloaded" in text or "credit balance" in text or "internalservererror" in text:
        return True
    return "model" in text and any(k in text for k in ("not found", "decommissioned", "does not exist", "not available", "deprecated"))
