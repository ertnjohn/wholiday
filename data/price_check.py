# C6 — "Son fiyatı kontrol et".
#
#     check_latest_price(conn, plan) -> {found, old_price_try, new_price_try, diff_percent, warning}
#
# Seçilen otelin fiyatını ÖNBELLEĞİ ATLAYARAK yeniden çeker (B'nin get_hotels'i,
# use_cache=False), eski ve yeni fiyatı price_check tablosuna kaydeder ve fark
# %5'i aşarsa uyarı verir. Test sonunda bu kayıtlardan ortalama sapma (T6) hesaplanır.
from __future__ import annotations

import sqlite3
from datetime import datetime

import config
from data.hotel_cache import get_hotels
from data.hotels import HotelSourceError


def check_latest_price(conn: sqlite3.Connection, plan: dict, *, provider=None,
                       now: datetime | None = None) -> dict:
    hotel, inp = plan["hotel"], plan["inputs"]
    check_in = datetime.fromisoformat(inp["arrival"]).date()
    check_out = datetime.fromisoformat(inp["departure"]).date()
    now = now or datetime.now()
    try:
        result = get_hotels(conn, inp["city"], check_in, check_out, inp["people"],
                            use_cache=False, provider=provider, now=now)
    except HotelSourceError:
        return {"found": False, "error": "Otel kaynağına şu an ulaşılamıyor."}
    if result.stale:
        return {"found": False, "error": "Otel kaynağına şu an ulaşılamıyor."}
    fresh = next((h for h in result.hotels if h["hotel_id"] == hotel["hotel_id"]), None)
    if fresh is None:
        return {"found": False, "error": "Bu otel bu tarihler için artık listelenmiyor."}
    old, new = hotel["total_price_try"], fresh["total_price_try"]
    diff = round(100 * (new - old) / old, 2) if old else 0.0
    with conn:
        conn.execute(
            "INSERT INTO price_check (hotel_id, check_in, check_out, old_price_try, new_price_try, "
            "diff_percent, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (hotel["hotel_id"], check_in.isoformat(), check_out.isoformat(), old, new, diff,
             now.isoformat(timespec="seconds")))
    return {"found": True, "old_price_try": old, "new_price_try": new, "diff_percent": diff,
            "warning": abs(diff) > config.PRICE_WARN_PERCENT,
            "checked_at": now.isoformat(timespec="seconds")}


def average_deviation(conn: sqlite3.Connection) -> dict:
    # T6 raporu için: kayıtlardaki ortalama mutlak sapma ve %5'i aşan kontrol sayısı
    rows = conn.execute("SELECT diff_percent FROM price_check").fetchall()
    if not rows:
        return {"count": 0, "mean_abs_percent": None, "over_limit": 0}
    diffs = [abs(r["diff_percent"]) for r in rows]
    return {"count": len(diffs), "mean_abs_percent": round(sum(diffs) / len(diffs), 2),
            "over_limit": sum(1 for d in diffs if d > config.PRICE_WARN_PERCENT)}
