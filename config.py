# Projenin ortak ayarları.
#
# Sayısal değerler proje bağlamındaki kararlardır; EM gerekçelendirip
# değiştirebilir. Gizli anahtarlar (API key) koda yazılmaz: önce ortam
# değişkenine, sonra Streamlit'in secrets.toml dosyasına bakılır.
from __future__ import annotations

import os
import ssl
from functools import lru_cache

# ---- Bütçe ve Fırsat Asistanı kararları ----
SAFETY_MARGIN = 0.15          # bütçenin %15'i güvenlik payı (madde 9)
DEAL_SHIFT_DAYS = 3           # tatil ±3 gün kaydırılarak bakılır (madde 4)
DEAL_MIN_SAVING = 0.10        # en az %10 ucuzsa öneri gösterilir (madde 4)
MAX_REMOVE_ITERATIONS = 10    # otele para yetmezse en fazla kaç düğüm çıkarılır (B5)

# ---- Otel sınıfı (fiyat grubu) seçimi (B5) ----
HOTEL_PRICE_GROUPS = 5        # otel listesi fiyata göre kaç eşit gruba bölünür
HOTEL_GROUP_SHARE = 0.70      # ortanca fiyatı "otele kalan para x bu oran"ı geçmeyen en üst grup seçilir
HOTEL_NEAR_SLACK_KM = 0.5     # grup içinde en yakın otelden bu kadar uzak olanlar puanla yarışır

# ---- Veri tazeliği ----
HOTEL_CACHE_MINUTES = 60      # otel listesi 60 dk saklanır (T5)
PRICE_WARN_PERCENT = 5.0      # son fiyat farkı %5'i aşarsa uyarı (T6)
REVIEW_MAX_AGE_DAYS = 730     # 2 yıldan eski yorumlar kullanılmaz (madde 7)
REVIEW_SUMMARY_CACHE_HOURS = 24 * 7

# ---- Dış servisler ----
SERPAPI_URL = "https://serpapi.com/search.json"
SERPAPI_TIMEOUT_SEC = 30
LLM_URL = "https://api.anthropic.com/v1/messages"
LLM_DEFAULT_MODEL = "claude-haiku-5-5"
LLM_TIMEOUT_SEC = 60


def get_secret(name: str, default: str | None = None) -> str | None:
    # Önce ortam değişkeni, sonra Streamlit secrets (yalnızca Streamlit içinde çalışırken)
    value = os.environ.get(name)
    if value:
        return value
    try:
        import streamlit as st
        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:
        pass
    return default


def hotel_source() -> str:
    # "serpapi" ya da "demo". Açıkça verilmemişse anahtar varsa serpapi, yoksa demo
    explicit = get_secret("WHOLIDAY_HOTEL_SOURCE")
    if explicit in ("serpapi", "demo"):
        return explicit
    return "serpapi" if get_secret("SERPAPI_API_KEY") else "demo"


def survey_url() -> str | None:
    # Kullanıcı testi anketinin bağlantısı (ör. Google Forms); yoksa gösterilmez
    return get_secret("WHOLIDAY_SURVEY_URL")


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    # HTTPS isteklerinde kullanılacak sertifika ayarı.
    # Windows'ta Python kök sertifikaları işletim sisteminden alır; bu liste eskiyse
    # "CERTIFICATE_VERIFY_FAILED ... certificate has expired" hatası çıkar. Bu yüzden
    # varsa güncel certifi paketindeki sertifika listesi kullanılır. Doğrulama KAPATILMAZ.
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()
