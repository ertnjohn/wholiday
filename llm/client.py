# Dil modeli istemcisi (Anthropic Messages API, ek paket gerektirmez).
#
# Proje kararı: dil modeli YALNIZCA iki yerde kullanılır —
#   (1) düğüm puanlarını yorumlardan çıkarma (bir kez, çevrimdışı; llm/node_scoring.py)
#   (2) seçilen otelin yorum özeti (canlı; llm/review_summary.py)
# Planı dil modeli kurmaz.
#
# Anahtar: ANTHROPIC_API_KEY (ortam değişkeni ya da Streamlit secrets).
# Model: WHOLIDAY_LLM_MODEL ile değiştirilebilir.
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

import config


class LLMUnavailable(Exception):
    # Anahtar yok ya da servise ulaşılamadı; çağıran taraf yedek yönteme geçer
    pass


class LLMClient:
    def __init__(self, api_key: str | None = None, model: str | None = None,
                 timeout: int = config.LLM_TIMEOUT_SEC):
        self.api_key = api_key or config.get_secret("ANTHROPIC_API_KEY")
        self.model = model or config.get_secret("WHOLIDAY_LLM_MODEL", config.LLM_DEFAULT_MODEL)
        self.timeout = timeout

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def complete(self, prompt: str, system: str | None = None, max_tokens: int = 400) -> str:
        if not self.api_key:
            raise LLMUnavailable("ANTHROPIC_API_KEY tanımlı değil")
        body = {"model": self.model, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}]}
        if system:
            body["system"] = system
        req = urllib.request.Request(
            config.LLM_URL, data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout,
                                        context=config.ssl_context()) as resp:
                payload = json.load(resp)
        except urllib.error.HTTPError as ex:
            # Anthropic hata ayrıntısını yanıt gövdesinde verir: {"error": {"type", "message"}}
            try:
                err = json.loads(ex.read().decode("utf-8")).get("error") or {}
                detail = err.get("message") or err.get("type") or str(ex)
            except (ValueError, OSError):
                detail = str(ex)
            raise LLMUnavailable(f"HTTP {ex.code}: {detail}") from ex
        except (urllib.error.URLError, OSError, ValueError) as ex:
            raise LLMUnavailable(f"Dil modeline ulaşılamadı: {ex}") from ex
        parts = [c.get("text", "") for c in payload.get("content", []) if c.get("type") == "text"]
        text = "".join(parts).strip()
        if not text:
            raise LLMUnavailable("Dil modeli boş yanıt verdi")
        return text


def extract_json(text: str) -> dict:
    # Yanıttaki ilk JSON nesnesini çıkarır (model bazen açıklama ya da ``` ekler)
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise ValueError("Yanıtta JSON bulunamadı")
    return json.loads(m.group(0))
