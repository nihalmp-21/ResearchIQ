"""Gemini text and image generation, with optional Qwen vision via OpenRouter."""
from __future__ import annotations

import base64
import json
import logging
import re
import time
from typing import Any, TypeVar, get_origin

import httpx
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError, model_validator

from config import settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LenientModel(BaseModel):
    """Base for LLM-output schemas: models often send null for empty lists; treat it as []."""

    @model_validator(mode="before")
    @classmethod
    def _nulls_to_empty_lists(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for name, field in cls.model_fields.items():
                if get_origin(field.annotation) is not list or name not in data:
                    continue
                val = data[name]
                if val is None or val == "":
                    data[name] = []
                elif isinstance(val, (str, int, float)):  # single scalar where a list is expected
                    data[name] = [val]
        return data


class LLMUnavailable(Exception):
    """The hosted model could not be reached or returned unusable output. Message is user-safe."""


def extract_json(text: str) -> dict[str, Any]:
    """Parse a JSON object from model text, tolerating code fences and leading prose."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise
        obj = json.loads(m.group(0))
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    return obj


class ChatClient:
    def __init__(self, api_key: str, model: str, timeout: int, name: str,
                 *, router_url: str = "", router_key: str = "", router_model: str = "") -> None:
        self.model, self.name, self.timeout = model, name, timeout
        self.available = bool(api_key or router_key)
        self._client = genai.Client(api_key=api_key, vertexai=False, http_options=types.HttpOptions(
            timeout=timeout * 1000)) if api_key else None
        self.router_url, self.router_key, self.router_model = router_url, router_key, router_model

    def _gemini(self, messages: list[dict[str, Any]], temperature: float,
                max_tokens: int, json_mode: bool) -> str | None:
        instructions = []
        contents = []
        for message in messages:
            role, content = message["role"], message["content"]
            if role == "system":
                instructions.append(content)
                continue
            parts = [types.Part.from_text(text=content)] if isinstance(content, str) else []
            if isinstance(content, list):
                for item in content:
                    if item["type"] == "text":
                        parts.append(types.Part.from_text(text=item["text"]))
                    elif item["type"] == "image_url":
                        header, data = item["image_url"]["url"].split(",", 1)
                        mime_type = header.removeprefix("data:").removesuffix(";base64")
                        parts.append(types.Part.from_bytes(data=base64.b64decode(data), mime_type=mime_type))
            contents.append(types.Content(role="model" if role == "assistant" else "user", parts=parts))
        config = types.GenerateContentConfig(
            system_instruction="\n\n".join(instructions) or None,
            temperature=temperature, max_output_tokens=max_tokens,
            response_mime_type="application/json" if json_mode else None,
            thinking_config=types.ThinkingConfig(thinking_level="LOW") if self.model.startswith("gemini-3") else None,
        )
        return self._client.models.generate_content(model=self.model, contents=contents, config=config).text

    def complete(self, messages: list[dict[str, Any]], *, temperature: float = 0.0,
                 max_tokens: int = 1500, json_mode: bool = False, retries: int = 2) -> str:
        if self.router_key:
            payload = {"model": self.router_model, "messages": messages,
                       "temperature": temperature, "max_tokens": max_tokens}
            try:
                response = httpx.post(self.router_url.rstrip("/") + "/chat/completions",
                                      headers={"Authorization": f"Bearer {self.router_key}"},
                                      json=payload, timeout=self.timeout, follow_redirects=False)
                response.raise_for_status()
                text = response.json()["choices"][0]["message"]["content"]
                if isinstance(text, str) and text.strip():
                    if json_mode:
                        extract_json(text)
                    return text
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                logger.warning("Qwen vision request failed: %s (%s)", type(exc).__name__, status)
                if not self._client:
                    raise LLMUnavailable(f"Qwen vision is unavailable (HTTP {status or 'request error'}).") from None
        if not self._client:
            raise LLMUnavailable(f"The {self.name} is unavailable. Configure GEMINI_API_KEY for Gemini.")
        status = None
        for attempt in range(retries + 1):
            try:
                content = self._gemini(messages, temperature, max_tokens, json_mode)
                if not content:
                    raise LLMUnavailable(f"The {self.name} returned an empty response.")
                return content
            except errors.APIError as exc:
                status = exc.code
                if status is not None and status < 500 and status != 429:
                    break
            except httpx.RequestError:
                status = None
            if attempt < retries:
                time.sleep(min(2 ** attempt, 8))
        logger.error("Gemini %s call failed (HTTP %s)", self.name, status or "request error")
        raise LLMUnavailable(f"Gemini {self.name} is unavailable (HTTP {status or 'request error'}).") from None

    def complete_model(self, schema: type[T], messages: list[dict[str, Any]], *, max_tokens: int = 1500,
                       temperature: float = 0.0, parse_retries: int = 1) -> T:
        """Call the model and validate its JSON against a Pydantic schema (one repair retry)."""
        msgs = list(messages)
        for attempt in range(parse_retries + 1):
            text = self.complete(msgs, json_mode=True, max_tokens=max_tokens, temperature=temperature)
            try:
                return schema.model_validate(extract_json(text))
            except (ValueError, ValidationError) as e:
                logger.warning("%s returned invalid JSON (attempt %d): %s", self.name, attempt + 1,
                               type(e).__name__)
                msgs = msgs + [{"role": "assistant", "content": text[:2000]},
                               {"role": "user", "content": "Your reply was not valid JSON for the required "
                                "schema. Reply again with ONLY the JSON object."}]
        raise LLMUnavailable(f"The {self.name} returned malformed output.")


def get_llm() -> ChatClient:
    return ChatClient(settings.gemini_api_key, settings.llm_model, settings.llm_timeout_s, "language model")


def get_vlm() -> ChatClient:
    return ChatClient(settings.gemini_api_key, settings.llm_model, settings.vlm_timeout_s, "vision model",
                      router_url=settings.vlm_base_url, router_key=settings.vlm_api_key,
                      router_model=settings.vlm_model)
