# B6 — Fırsat Asistanı (tarih kaydırma, madde 4).
#
#     find_deal(conn, plan) -> öneri | None
#
# * Yalnızca "tarihlerim esnek" işaretliyse çalışır.
# * Tatil süresi aynı kalacak şekilde ±3 gün kaydırılmış 6 tarih PARALEL aranır.
# * Planda seçilen otel o tarihin listesinde yoksa o tarih atlanır.
# * Seçilen otel en az %10 ucuzsa öneri döner; tasarruf "yaklaşık" olarak gösterilir
#   (kabul edilince plan baştan kurulur, otel ve mekânlar değişebilir).
#
# Öneri biçimi (Bölüm 12.3):
#   {new_arrival, new_departure, shift_days, savings_try, savings_percent, approximate: True,
#    hotel_name, old_price_try, new_price_try}
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

import config
from data.hotel_cache import get_hotels_many


def candidate_shifts(arrival: datetime, today: date, max_shift: int = config.DEAL_SHIFT_DAYS) -> list[int]:
    # -3..+3 (0 hariç); geçmişe düşen tarihler alınmaz
    return [k for k in range(-max_shift, max_shift + 1)
            if k != 0 and (arrival + timedelta(days=k)).date() >= today]


def find_deal(conn: sqlite3.Connection, plan: dict, *, provider=None,
              today: date | None = None, now: datetime | None = None) -> dict | None:
    inp = plan.get("inputs") or {}
    hotel = plan.get("hotel")
    if plan.get("status") != "ok" or not inp.get("flexible") or not hotel:
        return None
    today = today or date.today()
    arrival = datetime.fromisoformat(inp["arrival"])
    departure = datetime.fromisoformat(inp["departure"])
    shifts = candidate_shifts(arrival, today)
    if not shifts:
        return None
    pairs = {k: ((arrival + timedelta(days=k)).date(), (departure + timedelta(days=k)).date())
             for k in shifts}
    results = get_hotels_many(conn, inp["city"], list(pairs.values()), inp["people"],
                              provider=provider, now=now)
    base = hotel["total_price_try"]
    best = None
    for k, pair in pairs.items():
        res = results.get(pair)
        if not res:
            continue
        same = next((h for h in res.hotels if h["hotel_id"] == hotel["hotel_id"]), None)
        if same is None:
            continue                         # otel o tarihte listede yok -> atlanır
        saving = base - same["total_price_try"]
        if best is None or saving > best[1]:
            best = (k, saving, same["total_price_try"])
    if best is None or best[1] / base < config.DEAL_MIN_SAVING:
        return None
    k, saving, new_price = best
    return {
        "shift_days": k,
        "new_arrival": (arrival + timedelta(days=k)).isoformat(timespec="minutes"),
        "new_departure": (departure + timedelta(days=k)).isoformat(timespec="minutes"),
        "savings_try": round(saving, 2),
        "savings_percent": round(100 * saving / base, 1),
        "approximate": True,
        "hotel_name": hotel["name"],
        "old_price_try": base,
        "new_price_try": new_price,
    }
