# B5 — Ana akış: planı baştan sona oluşturur.
#
#     create_plan(conn, inputs, exclude=[]) -> Plan
#
# Sıra (proje bağlamı Bölüm 6.3):
#   1. Girdiler doğrulanır.
#   2. Plan sınırı = bütçe x 0,85 (güvenlik payı).
#   3. Otel listesi çekilir (60 dk önbellek kuralıyla).
#   4. Tabanlar güvenceye alınır: en ucuz otel + bütün öğünler (her biri farklı restoranda) ve
#      yolları. Sığmıyorsa "en az X TL gerekiyor".
#   5. Artan para paylaştırılır (config.BUDGET_SHARE_*): bir payı otele ayrılır, bir payı yemek
#      ücretleri için üst sınır olur, kalanı geziye kalır.
#   6. 1. geçiş: otelsiz gezi planı kurulur (A'nın build_plan'ı).
#   7. Otel seçilir (hotel_selection.py): bütçenin yettiği en üst gecelik fiyat bandından
#      plandaki yerlere en yakın otel. 2. geçiş: plan, otel her günün başlangıç ve bitiş noktası
#      olacak şekilde yeniden kurulur ve yerel aramayla iyileştirilir.
#   8. Artan para: önce daha üst sınıf otel denenir, sonra toplu taşıma yolları taksiye çevrilir.
#   9. Maliyet dökümü ve serbest para hesaplanır, plan kaydedilir (A7).
#
# inputs: {'profile': {...} | [5 değer], 'budget_try', 'city', 'arrival', 'departure',
#          'people' (varsayılan 1)}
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
from planner.build_plan import (CityData, build_plan, cheapest_meal_fees, day_windows, hotel_base,
                                 hotel_legs_budget, load_city_data,
                                 minimum_meal_budget, replace_stop, trip_cost, trip_meals)
from planner.hotel_selection import average_distance_km, choose_hotel, stop_points
from planner.improve import upgrade_to_taxi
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
    return {
        "profile": profile, "budget_try": round(budget, 2), "city": city,
        "arrival": arrival.isoformat(timespec="minutes"),
        "departure": departure.isoformat(timespec="minutes"),
        "people": people,
    }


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
    # Öğünler zorunludur: en ucuz otel + bütün öğünler ve günlük otel yolları sığmıyorsa plan
    # kurulmaz (öğün atlamak yerine kullanıcıya gereken en az bütçe söylenir)
    meals_min = minimum_meal_budget(city_data, arrival, departure, inp["people"],
                                    with_hotel=nights > 0)
    if reserve + meals_min > limit:
        need = minimum_budget(reserve + meals_min)
        return _failed(inp, "insufficient_budget",
                       f"Bu tarihler için en az {need:,.0f} TL gerekiyor "
                       "(otel, öğünler ve ulaşım dahil).".replace(",", "."),
                       min_budget_try=need)

    # ---- 5–7: gezi planı + rota odaklı otel seçimi ----
    # 1. geçiş: otel bilinmeden gezi planı kurulur ve otel bu plana göre seçilir.
    # 2. geçiş: plan, seçilen otel başlangıç/bitiş noktası olacak şekilde yeniden kurulur;
    #    böylece otelden çıkış ve otele dönüş yolları saate ve bütçeye dahil olur.
    # 1. geçişte otel bilinmediği için otelden çıkış/dönüş yolları plana girmez; bunların parası
    # baştan ayrılır ki 2. geçişte öğünlere ve yollara para yetsin.
    legs = hotel_legs_budget(city_data, arrival, departure, inp["people"]) if nights > 0 else 0.0
    # Artan paranın paylaşımı (config.BUDGET_SHARE_*): tabanlar (en ucuz otel + öğünler ve yollar)
    # düşüldükten sonra kalan paranın bir payı otele ayrılır (1. geçiş bu parayı harcayamaz),
    # bir payı yemeğe (restoran ücretleri için üst sınır); kalanı geziye kalır.
    surplus = max(0.0, limit - reserve - meals_min)
    hotel_extra = config.BUDGET_SHARE_HOTEL * surplus if nights > 0 else 0.0
    meal_floor = cheapest_meal_fees([n for n in city_data.nodes if n.get("meal")],
                                    [m for day in trip_meals(city_data, arrival, departure)
                                     for m in day]) * inp["people"]
    meal_cap = meal_floor + config.BUDGET_SHARE_MEAL * surplus
    excluded = set(exclude)
    hotel, hotel_choice = None, {}
    first = build_plan(inp["profile"], limit - reserve - legs - hotel_extra, arrival, departure,
                       excluded, data=city_data, people=inp["people"], improve=False,
                       meal_cap=meal_cap)
    if nights > 0:
        # 1. geçiş en ucuz otelin parasını ayırdığı için en az bir otel her zaman sığar
        hotel, hotel_choice = choose_hotel(hotels, limit - legs - first["cost"]["total_try"],
                                           stop_points(first, nodes_by_id))

    def with_hotel(h):
        return build_plan(inp["profile"], limit - h["total_price_try"], arrival, departure,
                          excluded, data=city_data, people=inp["people"],
                          base=hotel_base(h, city_data.nodes), meal_cap=meal_cap)

    trip = with_hotel(hotel) if hotel else first

    # ---- Artan para: önce daha iyi otel, sonra taksi ----
    # Amaç plan sınırında artan parayı olabildiğince az bırakmak (%15 güvenlik payı zaten ayrı).
    # 1) Plan bittikten sonra para artıyorsa daha üst sınıf bir otelin sığıp sığmadığına bakılır.
    #    Sığıyorsa plan yeni otelle yeniden kurulur; öğün sayısı azalmamalı ve plan belirgin
    #    şekilde kötüleşmemeli (uygunluk en az %95'i), yoksa eski otelde kalınır.
    hotel_upgraded = False
    for _ in range(config.HOTEL_UPGRADE_STEPS if hotel else 0):
        left = limit - hotel["total_price_try"] - trip["cost"]["total_try"]
        if left <= 0:
            break
        cand, info = choose_hotel(hotels, hotel["total_price_try"] + left,
                                  stop_points(trip, nodes_by_id))
        if cand is None or info["group"] <= hotel_choice["group"]:
            break
        new_trip = with_hotel(cand)
        meals = lambda t: sum(s.get("kind") == "meal" for d in t["days"] for s in d["stops"])
        if (meals(new_trip) < meals(trip)
                or new_trip["total_score"] < 0.95 * trip["total_score"]
                or cand["total_price_try"] + new_trip["cost"]["total_try"] > limit + 1e-6):
            break
        hotel, hotel_choice, trip, hotel_upgraded = cand, {**info, "upgraded": True}, new_trip, True

    # 2) Hâlâ para artıyorsa toplu taşıma yolları taksiye çevrilir (en çok zaman kazandıran önce)
    hotel_try = hotel["total_price_try"] if hotel else 0.0
    leftover = limit - hotel_try - trip["cost"]["total_try"]
    trip = upgrade_to_taxi(trip, config.TAXI_UPGRADE_SHARE * leftover,
                           day_windows(arrival, departure, city_data.settings),
                           data=city_data, people=inp["people"],
                           base=hotel_base(hotel, city_data.nodes) if hotel else None)

    # ---- 8: maliyet dökümü ----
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
    if any(d["stops"] for d in trip["days"]):
        notes.append("Yemek ücretleri kişi başı ortalama tahmindir. Toplu taşıma süre ve "
                     "ücretleri İstanbulkart tam bilet tarifesine göre tahmin edilmiştir.")
    if hotel_upgraded:
        notes.append(f"Bütçe yettiği için daha üst sınıf bir otel seçildi "
                     f"({hotel_choice['group_name']}).")
    if trip.get("taxi_upgrade_try"):
        notes.append(f"Bütçe yettiği için toplu taşıma yolları taksiye çevrildi "
                     f"(+{trip['taxi_upgrade_try']:,.0f} TL).".replace(",", "."))
    if nights == 0:
        notes.append("Aynı gün dönüş olduğu için otel aranmadı; günün ilk durağına ve dönüşe "
                     "ulaşım plana dahil değildir.")

    points = stop_points(trip, nodes_by_id)
    # T7 karşılaştırması: 1. geçişte kalan paraya sığan oteller arasından en ucuzu
    affordable = [h for h in hotels
                  if h["total_price_try"] <= limit - legs - first["cost"]["total_try"]]
    cheapest_affordable = min(affordable, key=lambda h: h["total_price_try"]) if affordable else None

    plan = {
        "plan_id": uuid.uuid4().hex[:12],
        "status": "ok",
        "message": None,
        "created_at": (now or datetime.now()).isoformat(timespec="seconds"),
        "inputs": inp,
        "excluded": sorted(excluded),
        "days": trip["days"],
        "hotel": ({**hotel, "fetched_at": hotel_result.fetched_at.isoformat(timespec="seconds")}
                  if hotel else None),
        "hotel_choice": hotel_choice,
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
    trip_budget = cost["plan_limit_try"] - cost["hotel_try"]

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
