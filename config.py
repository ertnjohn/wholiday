# Projenin ortak ayarları.
#
# Sayısal değerler proje bağlamındaki kararlardır; EM gerekçelendirip
# değiştirebilir. Gizli anahtarlar (API key) koda yazılmaz: önce ortam
# değişkenine, sonra Streamlit'in secrets.toml dosyasına bakılır.
from __future__ import annotations

import os
import ssl
from functools import lru_cache

# ---- Bütçe kararları ----
SAFETY_MARGIN = 0.15          # bütçenin %15'i güvenlik payı (madde 9)

# ---- Artan paranın paylaşımı (B3/B5) ----
# Önce tabanlar garanti edilir: bütün öğünler (en ucuz farklı restoranlar + yolları) ve en ucuz
# otel. Plan sınırından tabanlar düşülünce kalan "artan para" şöyle paylaşılır:
#   otel  : BUDGET_SHARE_HOTEL  (daha iyi otel sınıfı)
#   yemek : BUDGET_SHARE_MEAL   (daha iyi restoranlar)
#   gezi  : kalanı              (ücretli yerler, taksi)
# Bir kalem payını kullanmazsa artan para otele ya da serbest paraya kalır.
BUDGET_SHARE_HOTEL = 0.40
BUDGET_SHARE_MEAL = 0.30
# Plan kurulduktan sonra plan sınırında para artıyorsa (amaç artan parayı az bırakmak; %15
# güvenlik payı zaten ayrı):
#   1) daha üst sınıf bir otel sığıyorsa plan o otelle yeniden kurulur (en fazla bu kadar adım)
#   2) kalan paranın TAXI_UPGRADE_SHARE kadarıyla toplu taşıma yolları taksiye çevrilir
#      (taksi toplu taşımadan yavaş değilse; en çok zaman kazandıran önce). 0 = çevirme yok.
HOTEL_UPGRADE_STEPS = 2
TAXI_UPGRADE_SHARE = 1.0

# ---- Otel sınıfı (gecelik fiyat bandı) seçimi (B5) ----
# Sabit gecelik fiyat bantları: (sınıf adı, gecelik en az fiyat TL). Gerçek SerpApi fiyatlarının
# dağılımına göre seçildi (Aralık 2026):
#   * İlçe aramaları (164 İstanbul oteli, ortanca 2.633 TL/gece): < 2.000 ~%29 · 2.000–3.000 ~%36 ·
#     3.000–5.000 ~%30 · ≥ 5.000 ~%5 (büyük zincir oteller, en pahalısı ~7.500 TL).
#   * 5 yıldızlı arama (18 otel, gecelik 8.250–43.400 TL): 8–10 bin 6 otel (ör. InterContinental,
#     Conrad) · 10–20 bin 7 otel (ör. Ritz-Carlton, Shangri-La) · ≥ 20 bin 5 otel (ör. Çırağan,
#     Four Seasons).
# Bütçenin yettiği en üst bant seçilir, bant içinde rotaya en yakın otel alınır.
HOTEL_PRICE_BANDS = (("Ekonomik", 0), ("Orta", 2000), ("Konforlu", 3000), ("Lüks", 5000),
                     ("Üst lüks", 10000), ("Saray", 20000))
HOTEL_MAX_AVG_KM = 10.0       # plandaki yerlere ortalama bundan uzak otel aday sayılmaz (havalimanı vb.)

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
