# C5 — Seçilen otelin yorum özeti.
#
#     summarize_reviews(conn, hotel_id) -> {hotel_id, summary, source, latest_review_date,
#                                           review_count, used_llm}
#
# * Yorumlar Google'dan (SerpApi Google Hotels Reviews) en yeniler önce gelir.
# * 2 yıldan eski yorumlar kullanılmaz (madde 7). Tarih SerpApi'de göreli gelir
#   ("3 ay önce" / "3 months ago"); burada yaklaşık tarihe çevrilir.
# * Dil modeli 2–3 cümlelik Türkçe özet yazar. Anahtar yoksa ya da servis hata verirse
#   dil modeli kullanmayan basit bir özet gösterilir (used_llm=False).
# * Özet otel kimliğiyle saklanır; bir hafta içinde tekrar istenirse yeniden çekilmez.
#   Dil modeli kullanılamadığında yazılan basit özet ise bir sonraki istekte yeniden denenir;
#   hatanın nedeni sonuçta 'llm_error' olarak döner ve ekranda gösterilir.
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timedelta

import config
from data.hotels import HotelSourceError, get_provider
from llm.client import LLMClient, LLMUnavailable

_UNITS = {
    "gün": 1, "hafta": 7, "ay": 30, "yıl": 365,
    "day": 1, "days": 1, "week": 7, "weeks": 7, "month": 30, "months": 30,
    "year": 365, "years": 365,
}
_NUM_WORDS = {"bir": 1, "a": 1, "an": 1, "one": 1, "iki": 2, "two": 2, "üç": 3, "three": 3}


def parse_review_date(text: str | None, today: date) -> date | None:
    # Göreli ya da ISO tarih metnini yaklaşık tarihe çevirir; anlaşılmazsa None
    if not text:
        return None
    t = text.strip().lower()
    try:
        return date.fromisoformat(t[:10])
    except ValueError:
        pass
    if t in ("bugün", "today"):
        return today
    if t in ("dün", "yesterday"):
        return today - timedelta(days=1)
    m = re.match(r"(?:geçen|last)\s+(gün|hafta|ay|yıl|week|month|year)", t)
    if m:
        return today - timedelta(days=_UNITS[m.group(1)])
    m = re.match(r"(\d+|bir|iki|üç|a|an|one|two|three)\s+(gün|hafta|ay|yıl|days?|weeks?|months?|years?)"
                 r"\s+(?:önce|ago)", t)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _NUM_WORDS[m.group(1)]
        return today - timedelta(days=n * _UNITS[m.group(2)])
    return None


_TRANSLATION_TAG = re.compile(
    r"^\s*\((?:Google tarafından çevrildi|Translated by Google)\)\s*", re.IGNORECASE)
_ORIGINAL_TAG = re.compile(r"\s*\((?:Orijinal|Original)\)[\s\S]*$", re.IGNORECASE)


def clean_snippet(text: str) -> str:
    # Google'ın çevrilmiş yorumlarındaki "(Google tarafından çevrildi)" etiketini ve
    # sondaki "(Orijinal) ..." kısmını atar; yalnızca Türkçe metin kalır
    text = _TRANSLATION_TAG.sub("", text or "")
    return _ORIGINAL_TAG.sub("", text).strip()


def trim_to_sentence(text: str) -> str:
    # Yanıt yarıda kesildiyse son tamamlanmış cümlede bitirir
    text = text.strip()
    if not text or text[-1] in ".!?…”\"":
        return text
    cut = max(text.rfind(". "), text.rfind("! "), text.rfind("? "))
    return text[:cut + 1] if cut > 0 else text + "…"


def recent_reviews(reviews: list[dict], today: date,
                   max_age_days: int = config.REVIEW_MAX_AGE_DAYS) -> list[dict]:
    # Tarihi anlaşılmayan ya da 2 yıldan eski yorumlar elenir; en yeni önce sıralanır
    out = []
    for r in reviews:
        d = parse_review_date(r.get("date_text"), today)
        snippet = clean_snippet(r.get("snippet", ""))
        if d is not None and (today - d).days <= max_age_days and snippet:
            out.append({**r, "snippet": snippet, "date": d})
    return sorted(out, key=lambda r: r["date"], reverse=True)


SYSTEM_PROMPT = (
    "Sen bir tatil planlama uygulamasında otel yorumlarını özetleyen bir asistansın. "
    "Yalnızca verilen yorumlarda geçen bilgileri kullan, tahmin ya da ekleme yapma. "
    "Türkçe, tarafsız ve kısa yaz."
)


def build_prompt(hotel_name: str, reviews: list[dict]) -> str:
    lines = [f"- ({r['date'].isoformat()}, puan: {r.get('rating') or '?'}/5) {r['snippet']}"
             for r in reviews[:10]]
    return (f"'{hotel_name}' oteli için misafir yorumları aşağıda.\n\n" + "\n".join(lines) +
            "\n\nBu yorumları en fazla 3 kısa cümleyle (toplam 60 kelimeyi geçmeden) özetle: misafirlerin en çok beğendiği ve en çok "
            "şikâyet ettiği noktaları belirt. Madde işareti kullanma, sadece özet metnini yaz.")


def fallback_summary(reviews: list[dict]) -> str:
    # Dil modeli kullanılamadığında: puan ortalaması + en yeni yorumdan kısa alıntı
    ratings = [r["rating"] for r in reviews if isinstance(r.get("rating"), (int, float))]
    parts = []
    if ratings:
        avg = f"{sum(ratings) / len(ratings):.1f}".replace(".", ",")   # Türkçe ondalık
        parts.append(f"Son {len(reviews)} yorumun ortalama puanı {avg}/5.")
    snippet = reviews[0]["snippet"].strip()
    first = re.split(r"(?<=[.!?])\s", snippet)[0]
    if len(first) > 140:
        first = first[:137].rstrip() + "…"
    parts.append(f"En yeni yorum: “{first}”")
    return " ".join(parts)


def _load_cached(conn: sqlite3.Connection, hotel_id: str, now: datetime) -> dict | None:
    r = conn.execute("SELECT * FROM review_summary WHERE hotel_id = ?", (hotel_id,)).fetchone()
    if r is None:
        return None
    if now - datetime.fromisoformat(r["created_at"]) > timedelta(hours=config.REVIEW_SUMMARY_CACHE_HOURS):
        return None
    d = dict(r)
    d["used_llm"] = bool(d["used_llm"])
    if not d["used_llm"] and d["review_count"] > 0:
        # Dil modeli olmadan yazılmış özet saklanmış olsa da kullanılmaz: dil modeli
        # yeniden denenir (anahtar sonradan eklendiyse ya da geçici bir hata olduysa)
        return None
    return d


def _store(conn: sqlite3.Connection, result: dict, now: datetime) -> None:
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO review_summary VALUES (?, ?, ?, ?, ?, ?, ?)",
            (result["hotel_id"], result["summary"], result["source"], result["latest_review_date"],
             result["review_count"], int(result["used_llm"]), now.isoformat(timespec="seconds")))


def summarize_reviews(conn: sqlite3.Connection, hotel_id: str, hotel_name: str = "",
                      *, provider=None, llm: LLMClient | None = None,
                      today: date | None = None, now: datetime | None = None,
                      use_cache: bool = True) -> dict | None:
    # Yorumlara hiç ulaşılamazsa None döner (ekran bu durumda özet kutusunu göstermez)
    now = now or datetime.now()
    today = today or now.date()
    if use_cache:
        cached = _load_cached(conn, hotel_id, now)
        if cached:
            return cached
    provider = provider or get_provider()
    try:
        raw = provider.reviews(hotel_id)
    except HotelSourceError:
        return None
    reviews = recent_reviews(raw, today)
    result = {"hotel_id": hotel_id, "source": "Google", "review_count": len(reviews),
              "latest_review_date": reviews[0]["date"].isoformat() if reviews else None,
              "used_llm": False}
    if not reviews:
        result["summary"] = "Son iki yılda yazılmış yorum bulunamadı."
    else:
        llm = llm or LLMClient()
        try:
            result["summary"] = trim_to_sentence(llm.complete(
                build_prompt(hotel_name or "Otel", reviews), system=SYSTEM_PROMPT, max_tokens=700))
            result["used_llm"] = True
        except LLMUnavailable as ex:
            result["llm_error"] = str(ex)
            result["summary"] = fallback_summary(reviews)
    _store(conn, result, now)
    return result