"""Bounded Gemini generation with sanitized error classification."""

import asyncio
import json
import os
import re

import httpx

DEFAULT_CHAT_MODEL = "gemini-3.5-flash-lite"
RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}


class GeminiFailure(RuntimeError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def model_id(name: str) -> str:
    value = name.removeprefix("models/")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", value):
        raise GeminiFailure("invalid_model")
    return value


def evidence_ids(raw: str, count: int) -> list[int]:
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != {"evidence_ids"}:
            raise ValueError
        ids = value["evidence_ids"]
        if not isinstance(ids, list) or len(ids) > 3:
            raise ValueError
        if any(type(index) is not int or not 1 <= index <= count for index in ids) or len(set(ids)) != len(ids):
            raise ValueError
        return ids
    except (ValueError, RecursionError):
        raise GeminiFailure("invalid_evidence_selection") from None


async def generate_text(system: str, prompt: str, *, json_output: bool = False) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise GeminiFailure("offline")
    model = model_id(os.getenv("GEMINI_CHAT_MODEL", DEFAULT_CHAT_MODEL))
    config = {"temperature": 0.2, "maxOutputTokens": 1024}
    if json_output:
        config["responseMimeType"] = "application/json"
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": config,
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        async with asyncio.timeout(25), httpx.AsyncClient(timeout=10) as client:
            for attempt in range(2):
                try:
                    response = await client.post(url, headers={"x-goog-api-key": api_key}, json=payload)
                except httpx.RequestError as exc:
                    reason = "timeout" if isinstance(exc, httpx.TimeoutException) else "network_error"
                else:
                    status = response.status_code
                    if status == 200:
                        try:
                            candidate = response.json()["candidates"][0]
                            if candidate.get("finishReason") not in (None, "STOP"):
                                raise ValueError
                            parts = candidate["content"]["parts"]
                            answer = "".join(part["text"] for part in parts if not part.get("thought")).strip()
                            if not answer:
                                raise ValueError
                            return answer
                        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
                            raise GeminiFailure("invalid_response") from None
                    if status not in RETRYABLE_STATUSES:
                        raise GeminiFailure(f"http_{status}")
                    reason = "quota_or_rate_limit" if status == 429 else f"http_{status}"
                if attempt == 0:
                    await asyncio.sleep(1)
            raise GeminiFailure(reason)
    except TimeoutError:
        raise GeminiFailure("timeout") from None
