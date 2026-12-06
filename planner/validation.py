# C7 — Plan doğrulayıcı (`validate_plan`).
#
# Bir planı planlayıcıdan BAĞIMSIZ olarak kontrol eder ve Türkçe hata listesi döndürür
# (liste boşsa plan geçerlidir). Hem A'nın gezi planı (otelsiz) hem B'nin tam planı
# (otel + maliyet dökümü) için çalışır.
#
# Kontroller:
#   * düğüm veritabanında var mı, aynı yer iki kez var mı
#   * durak o gün o saatte açık mı, ziyaret süresi doğru mu
#   * durak günün planlama penceresi içinde mi (varış/ayrılış tamponları dahil)
#   * iki durak arası ulaşım süre matrisiyle tutarlı mı (normal, ucuz ya da taksi seçimi),
#     saatler çakışıyor mu
#   * otel varsa: günün ilk durağına otelden ve gün sonunda otele dönüş yolu var mı, doğru mu,
#     otele dönüş gün bitmeden oluyor mu
#   * yemek durakları yemek mekânı mı, öğün penceresinde mi başlıyor
#   * maliyet toplamları (giriş, yemek, taksi, toplu taşıma, otel) doğru mu, toplam plan
#     sınırını aşıyor mu, serbest para doğru mu
from __future__ import annotations

from datetime import date, datetime

import config
from data.database import WEEKDAYS
from data.node_loader import parse_time, parse_time_range
from planner.build_plan import MEAL_TR, CityData, day_windows, hotel_base

TOLERANCE_TRY = 0.05


def validate_plan(plan: dict, data: CityData, people: int | None = None) -> list[str]:
    errors: list[str] = []
    nodes = {n["node_id"]: n for n in data.nodes}
    inputs = plan.get("inputs") or {}
    people = people or inputs.get("people") or 1
    seen: set[str] = set()
    spent = {"sightseeing_try": 0.0, "meal_try": 0.0, "taxi_try": 0.0, "transit_try": 0.0}
    base = hotel_base(plan["hotel"], data.nodes) if plan.get("hotel") else None

    def leg_fee(tr):
        if tr and tr["mode"] in ("taxi", "transit"):
            spent[f"{tr['mode']}_try"] += tr["fee_try"]

    def same_leg(got, expected):
        return (got["mode"] == expected["mode"] and got["duration_min"] == expected["duration_min"]
                and abs(got["fee_try"] - expected["fee_try"]) <= TOLERANCE_TRY)

    windows = {}
    if inputs.get("arrival") and inputs.get("departure"):
        windows = {d.isoformat(): (s, e) for d, s, e in day_windows(
            datetime.fromisoformat(inputs["arrival"]),
            datetime.fromisoformat(inputs["departure"]), data.settings)}

    for day in plan.get("days", []):
        weekday = date.fromisoformat(day["date"]).weekday()
        prev, prev_end = None, None
        for s in day["stops"]:
            nid = s["node_id"]
            label = f"{day['date']} {s.get('name', nid)}"
            n = nodes.get(nid)
            if n is None:
                errors.append(f"{label}: düğüm veritabanında yok")
                continue
            if nid in seen:
                errors.append(f"{label}: aynı yer planda iki kez var")
            seen.add(nid)
            if nid in set(plan.get("excluded", [])):
                errors.append(f"{label}: çıkarılması istenen yer planda")

            start, end = parse_time(s["start_time"]), parse_time(s["end_time"])
            window = parse_time_range(n[f"open_{WEEKDAYS[weekday]}"])
            if window is None:
                errors.append(f"{label}: o gün kapalı")
            elif start < window[0] or end > window[1]:
                errors.append(f"{label}: açılış saatleri dışında ({s['start_time']}-{s['end_time']})")
            if end - start != n["visit_duration_min"]:
                errors.append(f"{label}: ziyaret süresi {end - start} dk, olması gereken "
                              f"{n['visit_duration_min']} dk")
            if day["date"] in windows:
                w_start, w_end = windows[day["date"]]
                if start < w_start or end > w_end:
                    errors.append(f"{label}: günün planlama aralığı dışında")

            origin = prev if prev is not None else base
            got = s.get("transport")
            if origin is None:
                if got is not None:
                    errors.append(f"{label}: günün ilk durağında ulaşım bilgisi olmamalı")
                got = None
            else:
                ready = (prev_end if prev is not None
                         else windows.get(day["date"], (start, None))[0])
                expected = data.transport_fn(origin, n, people, at=(weekday, ready))
                if got is None:
                    errors.append(f"{label}: ulaşım bilgisi eksik"
                                  + (" (otelden çıkış)" if prev is None else ""))
                    got = expected
                elif not any(same_leg(got, alt) for alt in (expected, data.transport_fn(
                        origin, n, people, at=(weekday, ready), cheap=True), data.transport_fn(
                        origin, n, people, at=(weekday, ready), taxi=True))):
                    errors.append(f"{label}: ulaşım süre matrisiyle tutarsız")
                if start < ready + got["duration_min"]:
                    errors.append(f"{label}: önceki noktadan yetişilemiyor (saat çakışması)")
                leg_fee(got)

            if s.get("kind") == "meal":
                meal = s.get("meal")
                if not n.get("meal"):
                    errors.append(f"{label}: yemek durağı bir yemek mekânı değil")
                elif meal not in MEAL_TR or n["meal"] not in (meal, "both"):
                    errors.append(f"{label}: bu mekânda {MEAL_TR.get(meal, meal)} yenmez")
                else:
                    ms, me = data.meal_window(meal)
                    if not ms <= start <= me:
                        errors.append(f"{label}: {MEAL_TR[meal]} penceresi dışında başlıyor")
            elif n.get("meal"):
                errors.append(f"{label}: yemek mekânı gezi durağı olarak eklenmiş")

            expected_fee = n["fee_try"] * people
            if abs(s["fee_try"] - expected_fee) > TOLERANCE_TRY:
                errors.append(f"{label}: ücret {s['fee_try']} TL, olması gereken {expected_fee} TL")
            spent["meal_try" if n.get("meal") else "sightseeing_try"] += expected_fee
            prev, prev_end = n, end

        # Gün sonu: otele dönüş
        ret = day.get("return_transport")
        if base and day["stops"]:
            expected = data.transport_fn(prev, base, people, at=(weekday, prev_end))
            if ret is None:
                errors.append(f"{day['date']}: otele dönüş yolu eksik")
                ret = expected
            elif not any(same_leg(ret, alt) for alt in (expected, data.transport_fn(
                    prev, base, people, at=(weekday, prev_end), cheap=True), data.transport_fn(
                    prev, base, people, at=(weekday, prev_end), taxi=True))):
                errors.append(f"{day['date']}: otele dönüş süre matrisiyle tutarsız")
            if day["date"] in windows and prev_end + ret["duration_min"] > windows[day["date"]][1]:
                errors.append(f"{day['date']}: otele dönüş günün planlama aralığını aşıyor")
            leg_fee(ret)
        elif ret is not None:
            errors.append(f"{day['date']}: otel yokken otele dönüş yolu var")

    cost = plan.get("cost") or {}
    if cost:
        labels = {"sightseeing_try": "giriş ücretleri", "meal_try": "yemek",
                  "taxi_try": "taksi", "transit_try": "toplu taşıma"}
        for key, label in labels.items():
            if abs(cost.get(key, 0) - spent[key]) > TOLERANCE_TRY:
                errors.append(f"Maliyet: {label} toplamı tutarsız")
        hotel_try = cost.get("hotel_try", 0.0)
        hotel = plan.get("hotel")
        if hotel and abs(hotel["total_price_try"] - hotel_try) > TOLERANCE_TRY:
            errors.append("Maliyet: otel ücreti otel bilgisiyle tutarsız")
        total = hotel_try + sum(spent.values())
        if abs(cost.get("total_try", 0) - total) > TOLERANCE_TRY:
            errors.append("Maliyet: genel toplam tutarsız")
        budget = cost.get("budget_try")
        if budget is not None:
            limit = round(budget * (1 - config.SAFETY_MARGIN), 2)
            if abs(cost.get("plan_limit_try", limit) - limit) > TOLERANCE_TRY:
                errors.append("Maliyet: plan sınırı bütçe x 0,85 değil")
            if total > limit + TOLERANCE_TRY:
                errors.append(f"Maliyet: plan sınırı aşıldı ({total:.2f} > {limit:.2f} TL)")
            if abs(cost.get("free_money_try", budget - total) - (budget - total)) > TOLERANCE_TRY:
                errors.append("Maliyet: serbest para yanlış hesaplanmış")
    return errors
