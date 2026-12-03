"""Gemini model selection and text generation."""
import asyncio
import re

import httpx
from fastapi import HTTPException

from configs.settings import get_settings

GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
NAMES = {
    "gemini-3.1-flash-lite": "Gemini 3.1 Flash-Lite",
    "gemini-3.5-flash-lite": "Gemini 3.5 Flash-Lite",
    "gemini-3.5-flash": "Gemini 3.5 Flash",
    "gemini-3.8-flash": "Gemini 3.8 Flash",
    "gemini-2.5-flash": "Gemini 2.5 Flash",
}


class ModelService:
    def __init__(self):
        self.settings = get_settings()

    @property
    def configured(self):
        return bool(self.settings.gemini_api_key.get_secret_value())

    def model_ids(self):
        alternatives = getattr(self.settings, "gemini_alternate_models", "").split(",")
        values = [self.settings.gemini_text_model, *alternatives]
        return list(dict.fromkeys(value.strip() for value in values if re.fullmatch(
            r"gemini-[A-Za-z0-9.-]+", value.strip()
        )))

    async def list_models(self):
        return {
            "models": [{"id": model, "name": NAMES.get(model, model), "provider": "gemini"}
                       for model in self.model_ids()] if self.configured else [],
            "default_model": self.settings.gemini_text_model,
            "gemini_configured": self.configured,
            "errors": [],
        }

    async def validate(self, provider, model):
        if provider != "gemini":
            raise HTTPException(400, "Choose a Gemini model.")
        if not self.configured:
            raise HTTPException(503, "Gemini is not configured on the server.")
        if (model or self.settings.gemini_text_model) not in self.model_ids():
            raise HTTPException(400, "Choose a Gemini model from the configured list.")

    async def complete_gemini(self, model, system, prompt, *, max_tokens=1024, timeout=60.0):
        await self.validate("gemini", model)
        model = model or self.settings.gemini_text_model
        generation = {"temperature": 0.1, "maxOutputTokens": max_tokens}
        if model.startswith("gemini-3"):
            generation["thinkingConfig"] = {"thinkingLevel": "minimal" if "flash-lite" in model else "low"}
        elif model.startswith("gemini-2.5-flash"):
            generation["thinkingConfig"] = {"thinkingBudget": 0}
        payload = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                   "generationConfig": generation}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        async with httpx.AsyncClient(timeout=timeout) as client:
            try:
                for delay in (0, 1, 2):
                    if delay:
                        await asyncio.sleep(delay)
                    response = await client.post(
                        f"{GEMINI_MODELS_URL}/{model}:generateContent",
                        headers={"x-goog-api-key": self.settings.gemini_api_key.get_secret_value()},
                        json=payload,
                    )
                    if response.status_code not in {502, 503, 504}:
                        break
                if response.status_code == 429:
                    raise HTTPException(429, "Gemini quota or rate limit reached. Try again later.")
                if response.status_code in {401, 403}:
                    raise HTTPException(503, "Gemini denied access. Check the server API key and model permissions.")
                if response.status_code == 404:
                    raise HTTPException(503, "The selected Gemini model is unavailable for this API project.")
                if response.status_code in {502, 503, 504}:
                    raise HTTPException(503, "Gemini is temporarily unavailable. Try again shortly.")
                response.raise_for_status()
                data = response.json()
            except (httpx.HTTPError, ValueError) as error:
                raise HTTPException(502, "Gemini could not complete the request.") from error
        candidates = data.get("candidates") or []
        parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
        answer = "".join(part.get("text", "") for part in parts if not part.get("thought")).strip()
        if not answer:
            raise HTTPException(502, "Gemini returned no answer.")
        return answer


model_service = ModelService()
