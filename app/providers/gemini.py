"""Gemini Interactions image generation and editing with explicit reference bytes."""

import asyncio
import base64
import os

from app.brief.model import ModelError
from app.providers.budget import Budget, PaidClient

MODEL = "gemini-nano-banana-3"
# No tools. Conservatively bill all output as image tokens, thoughts separately.
RATES = {"total_input_tokens": "1.50", "total_output_tokens": "30", "total_thought_tokens": "7.5"}
PNG = b"\x89PNG\r\n\x1a\n"
PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"


def image_part(data: bytes):
    if data.startswith(PNG):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise ModelError("invalid_response", {"reason": "reference_format"})
    return {"type": "image", "mime_type": mime, "data": base64.b64encode(data).decode("ascii")}


def png_result(result: dict) -> bytes:
    try:
        if result["status"] != "completed":
            raise ValueError()
        for step in result["steps"]:
            if step["type"] == "model_output":
                for part in step["content"]:
                    if part["type"] != "image":
                        continue
                    image = base64.b64decode(part["data"], validate=True)
                    if (
                        part.get("mime_type", "image/png") == "image/png"
                        and image.startswith(PNG)
                        and image[12:16] == b"IHDR"
                        and image.endswith(PNG_END)
                    ):
                        return image
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    raise ModelError("invalid_response", {"provider": "gemini", "reason": "no_png"})


class GeminiImageModel(PaidClient):
    provider = "gemini"
    url = "https://generativelanguage.googleapis.com/v1beta/interactions"
    max_response_bytes = 24 * 1024 * 1024

    def __init__(self, *, budget, token, model=MODEL, transport=None):
        if model != MODEL:
            raise ValueError("Unsupported GEMINI_IMAGE_MODEL_ID")
        super().__init__(budget=budget, token=token, model=model, transport=transport)

    @classmethod
    def from_env(cls, data_dir):
        return cls(
            budget=Budget.from_env(data_dir),
            token=os.getenv("GEMINI_API_KEY", ""),
            model=os.getenv("GEMINI_IMAGE_MODEL_ID", MODEL),
        )

    def token_counts(self, usage: dict) -> dict:
        counts = {
            "input_tokens": usage["total_input_tokens"],
            "output_tokens": usage["total_output_tokens"],
        }
        cached = usage.get("total_cached_tokens")
        if type(cached) is int and 0 <= cached <= counts["input_tokens"]:
            counts["cached_tokens"] = cached
        # The image adapter makes no assumptions about a cached-input discount.
        return counts

    async def generate(self, prompt: str, *, references=(), timeout_s: float = 180) -> bytes:
        if not self.configured:
            raise ModelError("auth")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 16_384:
            raise ModelError("output_limit", {"reason": "prompt_size"})
        if (
            not isinstance(references, (list, tuple))
            or len(references) > 4
            or any(not isinstance(r, bytes) for r in references)
            or sum(map(len, references)) > 12 * 1024 * 1024
        ):
            raise ModelError("output_limit", {"reason": "reference_limit"})
        try:
            async with asyncio.timeout(timeout_s), self.lock:
                parts = [image_part(r) for r in references]
                parts.append({"type": "text", "text": prompt})
                body = {
                    "model": self.model,
                    "store": False,
                    "input": parts,
                    "generation_config": {"thinking_level": "minimal"},
                    "response_format": {
                        "type": "image",
                        "mime_type": "image/png",
                        "aspect_ratio": "3:2",
                        "image_size": "1K",
                    },
                }
                result, _, _ = await self.request(
                    {"x-goog-api-key": self._token, "Api-Revision": "2026-05-20"},
                    body,
                    250_000,
                    RATES,
                )
                return png_result(result)
        except TimeoutError:
            raise ModelError("timeout") from None
