# Ekranda kullanılan Türkçe biçimlendirme yardımcıları.
# Streamlit'e bağlı değildir; bu yüzden ayrıca test edilebilir.
from __future__ import annotations

from datetime import date, datetime

MONTHS = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos",
          "Eylül", "Ekim", "Kasım", "Aralık")
WEEKDAYS = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")

DNA_LABELS = {
    "nature": ("Doğa", "Park, orman, sahil gibi doğal yerler"),
    "history": ("Tarih", "Saray, müze, cami, tarihi yapılar"),
    "adventure": ("Macera", "Hareketli, keşif hissi veren deneyimler"),
    "relaxation": ("Dinlenme", "Sakin, dinlendirici vakit geçirme"),
    "crowd": ("Kalabalık", "1 = sakin yerler, 5 = canlı ve kalabalık yerler"),
}

STATUS_TEXT = {
    "insufficient_budget": "Bütçe yetersiz",
    "no_hotels": "Otel bulunamadı",
    "hotel_error": "Otel bilgisi alınamadı",
}


def try_amount(value: float | None) -> str:
    # 12345.6 -> "12.346 TL"
    if value is None:
        return "—"
    return f"{value:,.0f}".replace(",", ".") + " TL"


def long_date(d: date | str) -> str:
    # 2026-12-11 -> "11 Aralık 2026 Cuma"
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return f"{d.day} {MONTHS[d.month - 1]} {d.year} {WEEKDAYS[d.weekday()]}"


def short_date(d: date | str) -> str:
    # 2026-12-11 -> "11 Ara Cuma"
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return f"{d.day} {MONTHS[d.month - 1][:3]} {WEEKDAYS[d.weekday()]}"


def date_range(start: str | datetime, end: str | datetime) -> str:
    # Fırsat önerisi metni için: "8-10 Aralık" ya da "30 Kasım-2 Aralık"
    s = datetime.fromisoformat(start) if isinstance(start, str) else start
    e = datetime.fromisoformat(end) if isinstance(end, str) else end
    if s.month == e.month and s.year == e.year:
        return f"{s.day}-{e.day} {MONTHS[s.month - 1]}"
    return f"{s.day} {MONTHS[s.month - 1]}-{e.day} {MONTHS[e.month - 1]}"


def transport_text(tr: dict | None) -> str | None:
    if not tr:
        return None
    if tr["mode"] == "walk":
        return f"🚶 Yürüyerek {tr['duration_min']} dk"
    if tr["mode"] == "transit":
        return f"🚇 Toplu taşımayla ~{tr['duration_min']} dk · {try_amount(tr['fee_try'])}"
    return f"🚕 Taksiyle {tr['duration_min']} dk · {try_amount(tr['fee_try'])}"


MEAL_LABELS = {"lunch": "Öğle yemeği", "dinner": "Akşam yemeği"}


def minutes_ago_text(fetched_at: str | datetime, now: datetime | None = None) -> str:
    f = datetime.fromisoformat(fetched_at) if isinstance(fetched_at, str) else fetched_at
    minutes = max(0, int(((now or datetime.now()) - f).total_seconds() // 60))
    if minutes == 0:
        return "az önce güncellendi"
    if minutes < 60:
        return f"{minutes} dk önce güncellendi"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} saat önce güncellendi"
    return f"{hours // 24} gün önce güncellendi"


def deal_text(deal: dict) -> str:
    # "Tatilini 8-10 Aralık'a kaydırırsan otelde yaklaşık 900 TL tasarruf edersin (%19)."
    saving = round(deal["savings_try"] / 50) * 50 or deal["savings_try"]   # yaklaşık: 50 TL'ye yuvarla
    pct = f"{deal['savings_percent']:.0f}"
    return (f"Tatilini {date_range(deal['new_arrival'], deal['new_departure'])} tarihlerine "
            f"kaydırırsan otelde yaklaşık {try_amount(saving)} tasarruf edersin (%{pct}).")


def price_check_text(result: dict) -> tuple[str, str]:
    # (seviye, metin) — seviye: 'success' | 'warning' | 'error'
    if not result.get("found"):
        return "error", result.get("error") or "Fiyat kontrol edilemedi."
    diff = result["diff_percent"]
    old, new = try_amount(result["old_price_try"]), try_amount(result["new_price_try"])
    if abs(diff) < 0.5:
        return "success", f"Fiyat değişmemiş: {new}."
    direction = "arttı" if diff > 0 else "düştü"
    level = "warning" if result["warning"] else "success"
    return level, f"Fiyat %{abs(diff):.1f} {direction}: {old} → {new}."
