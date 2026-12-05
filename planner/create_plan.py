# B5 — Ana akış: planı baştan sona oluşturur.
#
#     create_plan(conn, inputs, exclude=[]) -> Plan
#
# Sıra (proje bağlamı Bölüm 6.3):
#   1. Girdiler doğrulanır.
#   2. Plan sınırı = bütçe x 0,85 (güvenlik payı).
#   3. Otel listesi çekilir (60 dk önbellek kuralıyla).
#   4. En ucuz otelin parası güvenceye alınır; hiçbir otel sığmıyorsa "en az X TL gerekiyor".
#      Otel payı ayrılır: plan sınırı x önceliğin oranı (Gezmeye öncelik %25, Dengeli %45,
#      Konfora öncelik %65); geziye taban kalacak şekilde kısılır, en ucuz otelden az olamaz.
#   5–6. Plan sınırı - otel payı ile gezi planı kurulur (A'nın build_plan'ı).
#   7. Otel seçilir (hotel_selection.py): oteller fiyata göre 5 gruba bölünür,
#      otel payına göre bir grup (otel sınıfı) seçilir, grubun içinden plandaki yerlere
#      ortalama uzaklığı en az olan (yakın olanlar arasında puanı yüksek olan) alınır;
#      para hiçbir otele yetmezse plandan en düşük puanlı düğüm çıkarılıp tekrar denenir.
#      Sonra plan, otel her günün başlangıç ve bitiş noktası olacak şekilde yeniden kurulur
#      (otelden çıkış ve otele dönüş yolları plana ve bütçeye dahil olur).
#   8. Maliyet dökümü ve serbest para hesaplanır, plan kaydedilir (A7).
#
# inputs: {'profile': {...} | [5 değer], 'budget_try', 'city', 'arrival', 'departure',
#          'people' (varsayılan 1), 'hotel_priority' ('sightseeing' | 'balanced' | 'comfort',
#          varsayılan 'balanced')}
from __future__ import annotations

import sqlite3
import time
import uuid
from datetime import datetime

import config
from data.hotel_cache import get_hotels
from data.hotels import HotelSourceError
from logs.plan_log import save_plan
from planner.budget import free_money, minimum_budget, plan_limit
from planner.build_plan import (MEALS, MIN_DAY_WINDOW, CityData, build_plan, day_windows,
                                 hotel_base, load_city_data, lowest_scoring_stop, needed_meals,
                                 replace_stop, trip_cost)
from planner.hotel_selection import average_distance_km, choose_hotel, stop_points
from planner.scoring import normalize_profile

MAX_PEOPLE = 10
MAX_TRIP_DAYS = 14


def _to_datetime(x) -> datetime:
    return x if isinstance(x, datetime) else datetime.fromisoformat(str(x))


def normalize_inputs(inputs: dict) -> dict:
    # Girdileri doğrular; hatada kullanıcıya gösterilecek Türkçe mesajla ValueError fırlatır
    try:
        profile = normalize_profile(inputs["profile"])
    except (KeyError, ValueError, TypeError):
        raise ValueError("Tatil profili eksik ya da hatalı (her kategori 1–5 arası olmalı).")
    try:
        budget = float(inputs["budget_try"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("Bütçe girilmeli.")
    if budget <= 0:
        raise ValueError("Bütçe sıfırdan büyük olmalı.")
    city = str(inputs.get("city") or "").strip().lower()
    if not city:
        raise ValueError("Destinasyon seçilmeli.")
    try:
        arrival = _to_datetime(inputs["arrival"])
        departure = _to_datetime(inputs["departure"])
    except (KeyError, ValueError, TypeError):
        raise ValueError("Varış ve ayrılış tarih-saati girilmeli.")
    if departure <= arrival:
        raise ValueError("Ayrılış, varıştan sonra olmalı.")
    if (departure.date() - arrival.date()).days > MAX_TRIP_DAYS:
        raise ValueError(f"Tatil en fazla {MAX_TRIP_DAYS} gün olabilir.")
    raw_people = inputs.get("people")
    try:
        people = 1 if raw_people is None else int(raw_people)
    except (TypeError, ValueError):
        raise ValueError("Kişi sayısı sayı olmalı.")
    if not 1 <= people <= MAX_PEOPLE:
        raise ValueError(f"Kişi sayısı 1 ile {MAX_PEOPLE} arasında olmalı.")
    priority = inputs.get("hotel_priority") or config.DEFAULT_HOTEL_PRIORITY
    if priority not in config.HOTEL_PRIORITIES:
        raise ValueError("Bütçe önceliği geçersiz.")
    return {
        "profile": profile, "budget_try": round(budget, 2), "city": city,
        "arrival": arrival.isoformat(timespec="minutes"),
        "departure": departure.isoformat(timespec="minutes"),
        "people": people, "hotel_priority": priority,
    }


def trip_floor(city_data: CityData, arrival: datetime, departure: datetime, people: int) -> float:
    # Gezinin en az ihtiyacı: her günün öğünleri için en ucuz yemek + günlük ulaşım payı (kişi başı).
    # Otel payı bu tabanı yemesin diye kullanılır; "konfora öncelik" seçen de aç gezmesin.
    cheapest = {m: min((n["fee_try"] for n in city_data.nodes if n.get("meal") in (m, "both")),
                       default=0.0) for m in MEALS}
    total = 0.0
    for _, start, end in day_windows(arrival, departure, city_data.settings):
        if end - start < MIN_DAY_WINDOW:
            continue
        total += sum(cheapest[m] for m in needed_meals(city_data, start, end))
        total += config.TRIP_FLOOR_TRANSPORT_TRY
    return round(total * people, 2)


def hotel_budget(limit: float, cheapest_hotel: float, floor: float, priority: str) -> float:
    # Otel payı = plan sınırı x önceliğin oranı; geziye taban kalacak şekilde kısılır,
    # ama en ucuz otelden az olamaz.
    share = config.HOTEL_PRIORITIES[priority]
    return round(max(cheapest_hotel, min(limit * share, limit - floor)), 2)


def _empty_cost(budget: float) -> dict:
    return {"hotel_try": 0.0, "sightseeing_try": 0.0, "meal_try": 0.0, "taxi_try": 0.0,
            "transit_try": 0.0, "total_try": 0.0,
            "budget_try": budget, "plan_limit_try": plan_limit(budget),
            "free_money_try": budget}


def _failed(inp: dict, status: str, message: str, **extra) -> dict:
    return {"plan_id": uuid.uuid4().hex[:12], "status": status, "message": message,
            "inputs": inp, "days": [], "hotel": None, "cost": _empty_cost(inp["budget_try"]),
            "warnings": [], "notes": [], **extra}


def create_plan(conn: sqlite3.Connection, inputs: dict, exclude=(), *, provider=None,
                city_data: CityData | None = None, now: datetime | None = None,
                log: bool = True) -> dict:
    started = time.perf_counter()
    inp = normalize_inputs(inputs)
    city_data = city_data or load_city_data(inp["city"], conn)
    nodes_by_id = {n["node_id"]: n for n in city_data.nodes}
    arrival, departure = _to_datetime(inp["arrival"]), _to_datetime(inp["departure"])
    check_in, check_out = arrival.date(), departure.date()
    nights = (check_out - check_in).days
    limit = plan_limit(inp["budget_try"])

    # ---- 3–4: otel listesi ve en ucuz otelin güvenceye alınması ----
    hotels, hotel_result, reserve = [], None, 0.0
    if nights > 0:
        try:
            hotel_result = get_hotels(conn, inp["city"], check_in, check_out, inp["people"],
                                      provider=provider, now=now)
        except HotelSourceError:
            return _failed(inp, "hotel_error",
                           "Otel bilgisi şu an alınamıyor. Lütfen biraz sonra tekrar deneyin.")
        hotels = hotel_result.hotels
        if not hotels:
            return _failed(inp, "no_hotels", "Bu tarihler için otel bulunamadı.")
        reserve = min(h["total_price_try"] for h in hotels)
        if reserve > limit:
            need = minimum_budget(reserve)
            return _failed(inp, "insufficient_budget",
                           f"Bu tarihler için en az {need:,.0f} TL gerekiyor.".replace(",", "."),
                           min_budget_try=need)

    # ---- 4b: otel payı (bütçe dengesi) ----
    # Otelin parası gezi kurulmadan ÖNCE ayrılır: plan sınırı x önceliğin oranı (%25/%45/%65),
    # geziye taban (öğünler + ulaşım) kalacak şekilde kısılır, en ucuz otelden az olamaz.
    # Böylece gezi otelin parasını yiyemez; bütçe arttıkça otel sınıfı da yükselir.
    hb = 0.0
    if nights > 0:
        hb = hotel_budget(limit, reserve, trip_floor(city_data, arrival, departure, inp["people"]),
                          inp["hotel_priority"])

    # ---- 5–7: gezi planı + rota odaklı otel seçimi ----
    # 1. geçiş: otel bilinmeden gezi planı (plan sınırı - otel payı ile) kurulur ve otel
    #    otel payının belirlediği sınıftan, bu plana göre seçilir.
    # 2. geçiş: plan, seçilen otel başlangıç/bitiş noktası olacak şekilde yeniden kurulur;
    #    böylece otelden çıkış ve otele dönüş yolları saate ve bütçeye dahil olur.
    excluded = set(exclude)
    removed: list[str] = []
    hotel, first, hotel_choice = None, None, {}
    for _ in range(config.MAX_REMOVE_ITERATIONS + 1):
        first = build_plan(inp["profile"], limit - hb, arrival, departure,
                           excluded | set(removed), data=city_data, people=inp["people"])
        if nights == 0:
            break
        hotel, hotel_choice = choose_hotel(hotels, limit - first["cost"]["total_try"],
                                           stop_points(first, nodes_by_id), hotel_budget=hb)
        if hotel is not None:
            break
        drop = lowest_scoring_stop(first)
        if drop is None:
            break
        removed.append(drop)
    if nights > 0 and hotel is None:
        # En ucuz otel güvenceye alındığı için buraya düşülmemeli; yine de korunur
        return _failed(inp, "insufficient_budget", "Bütçe otel ve gezi için yetmiyor.",
                       min_budget_try=minimum_budget(reserve))
    if hotel:
        # Otel paydan ucuz geldiyse artan para geziye değil serbest paraya kalır
        trip = build_plan(inp["profile"], limit - max(hotel["total_price_try"], hb),
                          arrival, departure,
                          excluded | set(removed), data=city_data, people=inp["people"],
                          base=hotel_base(hotel, city_data.nodes))
    else:
        trip = first

    # ---- 8: maliyet dökümü ----
    hotel_try = hotel["total_price_try"] if hotel else 0.0
    total = round(hotel_try + trip["cost"]["total_try"], 2)
    cost = {
        "hotel_try": hotel_try,
        "sightseeing_try": trip["cost"]["sightseeing_try"],
        "meal_try": trip["cost"]["meal_try"],
        "taxi_try": trip["cost"]["taxi_try"],
        "transit_try": trip["cost"]["transit_try"],
        "total_try": total,
        "budget_try": inp["budget_try"],
        "plan_limit_try": limit,
        "free_money_try": free_money(inp["budget_try"], total),
    }

    warnings = list(trip["warnings"])
    notes = []
    if hotel_result and hotel_result.stale:
        warnings.append(f"Otel kaynağına şu an ulaşılamadı; {hotel_result.minutes_ago(now)} dk "
                        "önceki fiyatlar gösteriliyor.")
    if removed:
        names = ", ".join(nodes_by_id[r]["name"] for r in removed)
        warnings.append(f"Bütçe otele yetmediği için plandan çıkarıldı: {names}.")
    if any(d["stops"] for d in trip["days"]):
        notes.append("Yemek ücretleri kişi başı ortalama tahmindir. Toplu taşıma süre ve "
                     "ücretleri İstanbulkart tam bilet tarifesine göre tahmin edilmiştir.")
    if nights == 0:
        notes.append("Aynı gün dönüş olduğu için otel aranmadı; günün ilk durağına ve dönüşe "
                     "ulaşım plana dahil değildir.")

    points = stop_points(trip, nodes_by_id)
    # T7 karşılaştırması: 1. geçişte kalan paraya sığan oteller arasından en ucuzu
    affordable = [h for h in hotels if h["total_price_try"] <= limit - first["cost"]["total_try"]]
    cheapest_affordable = min(affordable, key=lambda h: h["total_price_try"]) if affordable else None

    plan = {
        "plan_id": uuid.uuid4().hex[:12],
        "status": "ok",
        "message": None,
        "created_at": (now or datetime.now()).isoformat(timespec="seconds"),
        "inputs": inp,
        "excluded": sorted(excluded),
        "removed_for_budget": removed,
        "days": trip["days"],
        "hotel": ({**hotel, "fetched_at": hotel_result.fetched_at.isoformat(timespec="seconds")}
                  if hotel else None),
        "hotel_choice": ({**hotel_choice, "priority": inp["hotel_priority"],
                          "priority_name": config.HOTEL_PRIORITY_NAMES[inp["hotel_priority"]]}
                         if hotel_choice else hotel_choice),
        "hotel_data": ({"source": hotel_result.source, "from_cache": hotel_result.from_cache,
                        "stale": hotel_result.stale,
                        "fetched_at": hotel_result.fetched_at.isoformat(timespec="seconds"),
                        "count": len(hotels)} if hotel_result else None),
        "cost": cost,
        "total_score": trip["total_score"],
        "warnings": warnings,
        "notes": notes,
        # T7 ölçümü için: seçilen otel ile kalan paraya sığan en ucuz otelin uzaklıkları
        "metrics": {
            "hotel_avg_distance_km": average_distance_km(hotel, points) if hotel else None,
            "cheapest_avg_distance_km": (average_distance_km(cheapest_affordable, points)
                                         if cheapest_affordable else None),
        },
    }
    plan["metrics"]["duration_sec"] = round(time.perf_counter() - started, 3)
    if log:
        save_plan(conn, inp, plan, plan["metrics"]["duration_sec"])
    return plan


def remove_stop(conn: sqlite3.Connection, plan: dict, node_id: str, *, provider=None,
                city_data: CityData | None = None, now: datetime | None = None,
                log: bool = True) -> dict:
    # "Bu yeri çıkar" (A6): yalnızca o durak değişir, planın geri kalanı aynı kalır.
    #   * Yerine aynı zaman aralığına ve kalan bütçeye sığan en iyi alternatif konur
    #     (yemekse aynı öğüne uygun başka bir mekân, gezi yeriyse başka bir yer).
    #   * Otel, diğer günler ve diğer durakların saatleri değişmez; yalnızca boşluğa giriş
    #     ve çıkış yolu yeniden hesaplanır.
    #   * Gezi yerinin yerine bir şey sığmazsa o saat boş bırakılır (serbest zaman).
    #   * Yine olmuyorsa (ör. yemek mekânının yerine uyan başka mekân yoksa) yalnızca o gün
    #     yeniden düzenlenir; otel ve diğer günler aynı kalır.
    #   * O da olmuyorsa plan o yer olmadan baştan kurulur ve bunu belirten bir uyarı gösterilir.
    started = time.perf_counter()
    inp = plan["inputs"]
    city_data = city_data or load_city_data(inp["city"], conn)
    nodes_by_id = {n["node_id"]: n for n in city_data.nodes}
    excluded = set(plan.get("excluded", [])) | {node_id}
    hotel = plan.get("hotel")
    cost = plan["cost"]
    # Gezi, otel payına dokunmaz (create_plan'daki 2. geçişle aynı kural)
    hb = (plan.get("hotel_choice") or {}).get("hotel_budget_try") or 0.0
    trip_budget = cost["plan_limit_try"] - max(cost["hotel_try"], hb)

    swap = None
    if plan.get("status") == "ok":
        swap = replace_stop(plan["days"], node_id, inp["profile"], trip_budget,
                            inp["arrival"], inp["departure"], excluded, data=city_data,
                            people=inp["people"],
                            base=hotel_base(hotel, city_data.nodes) if hotel else None)
    if swap is None:
        name = nodes_by_id.get(node_id, {}).get("name", node_id)
        new = create_plan(conn, inp, sorted(excluded), provider=provider, city_data=city_data,
                          now=now, log=log)
        if new["status"] == "ok":
            new["warnings"].insert(0, f"{name} yerine aynı saatlere ve bütçeye uyan bir yer "
                                      "bulunamadı; plan bu yer olmadan baştan kuruldu, bu yüzden "
                                      "diğer duraklar ve otel değişmiş olabilir.")
            new["change"] = {"removed": name, "added": None, "date": None, "rebuilt": True,
                             "day_rebuilt": False}
        return new

    removed, added = swap["removed"], swap["added"]
    trip = trip_cost(swap["days"])
    total = round(cost["hotel_try"] + trip["total_try"], 2)
    new_cost = {**cost, **{k: trip[k] for k in
                           ("sightseeing_try", "meal_try", "taxi_try", "transit_try")},
                "total_try": total, "free_money_try": free_money(cost["budget_try"], total)}
    points = stop_points({"days": swap["days"]}, nodes_by_id)
    new = {
        **plan,
        "plan_id": uuid.uuid4().hex[:12],
        "created_at": (now or datetime.now()).isoformat(timespec="seconds"),
        "excluded": sorted(excluded),
        "days": swap["days"],
        "cost": new_cost,
        "total_score": round(plan["total_score"] - removed["score"]
                             + (added["score"] if added else 0.0), 4),
        "warnings": [w for w in plan["warnings"] if "baştan kuruldu" not in w],
        "change": {"removed": removed["name"], "added": added["name"] if added else None,
                   "date": swap["date"], "rebuilt": False,
                   "day_rebuilt": bool(swap.get("day_rebuilt"))},
        "metrics": {
            **plan.get("metrics", {}),
            "hotel_avg_distance_km": average_distance_km(hotel, points) if hotel else None,
        },
    }
    new["metrics"]["duration_sec"] = round(time.perf_counter() - started, 3)
    if log:
        save_plan(conn, inp, new, new["metrics"]["duration_sec"])
    return new
