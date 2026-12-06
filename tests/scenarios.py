# B7 — Senaryo test scripti.
#
# ~10 senaryoyu çalıştırır, her planı C7'nin doğrulayıcısından geçirir ve sonuçları
# CSV'ye yazar. Rapordaki hedeflerin ölçümü:
#   T2  bütçeyi (plan sınırını) aşan plan sayısı -> 0 olmalı
#   T7  seçilen otelin plandaki yerlere ortalama uzaklığı, kalan paraya sığan en ucuz
#       otele göre ne kadar az (hedef >= %20)
#   "En az X TL gerekiyor" mesajının doğruluğu (X ile plan kuruluyor, X - 10 ile kurulmuyor)
#   T1  plan üretim süresi (ölçülür ve raporlanır)
#   Öğün önceliği: bütçe "en az X TL"ye yetiyorsa hiçbir öğün atlanmamalı (tam X bütçesiyle de)
#   Yolda geçen süre (gün başına dakika): rota ne kadar toplu
#
# Kullanım:
#     python -m tests.scenarios                         # demo otel verisiyle (kota harcamaz)
#     python -m tests.scenarios --live                  # gerçek SerpApi ile (plan başına 7 otel + 1 yorum araması)
#     python -m tests.scenarios --out senaryo_sonuc.csv
#
# Senaryolar EM ile birlikte gözden geçirilmelidir (SCENARIOS listesi).
from __future__ import annotations

import argparse
import csv
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data.hotels import DemoProvider, get_provider  # noqa: E402
from data.setup_city import setup_city  # noqa: E402
from planner.build_plan import load_city_data  # noqa: E402
from planner.create_plan import create_plan  # noqa: E402
from planner.validation import validate_plan  # noqa: E402

BALANCED = [3, 4, 2, 3, 3]
HISTORY = [1, 5, 1, 2, 3]
NATURE = [5, 1, 4, 4, 1]


def _weekday_after(start: date, weekday: int) -> date:
    d = start
    while d.weekday() != weekday:
        d += timedelta(days=1)
    return d


def build_scenarios(base: date) -> list[dict]:
    # base: senaryoların başlangıç tarihi (ileri bir tarih)
    fri, mon = _weekday_after(base, 4), _weekday_after(base, 0)

    def s(name, day, nights, budget, profile=BALANCED, people=1,
          arrive="10:00", leave="18:00", expect="ok"):
        return {"name": name, "expect": expect, "inputs": {
            "profile": profile, "budget_try": budget, "city": "istanbul",
            "arrival": f"{day}T{arrive}", "departure": f"{day + timedelta(days=nights)}T{leave}",
            "people": people}}

    return [
        s("Orta bütçe, hafta sonu 3 gün", fri, 2, 15000),
        s("Çok düşük bütçe", fri, 2, 2000, expect="insufficient_budget"),
        s("Tek gece", fri, 1, 7000),
        s("Pazartesi (müzelerin çoğu kapalı)", mon, 1, 8000, profile=HISTORY),
        s("Yüksek bütçe, 4 gün", fri, 3, 60000),
        s("Günübirlik (otelsiz)", mon + timedelta(days=1), 0, 1500, arrive="09:00", leave="21:00"),
        s("Hafta içi, orta bütçe", mon, 2, 15000),
        s("Hafta içi, sıkışık bütçe", mon, 2, 9000),
        s("3 kişi", fri, 2, 30000, people=3),
        s("Doğa sever", fri, 2, 12000, profile=NATURE),
        s("Gece varış", fri, 2, 12000, arrive="23:00"),
    ]


FIELDS = ["scenario", "expected", "status", "ok_as_expected", "budget_try", "plan_limit_try",
          "total_try", "free_money_try", "over_limit", "validation_errors", "stop_count",
          "meal_count", "skipped_meals", "travel_min_per_day",
          "hotel", "hotel_class", "hotel_km", "cheapest_km", "t7_reduction_percent",
          "min_budget_try", "min_budget_correct", "skipped_meals_at_min", "duration_sec"]


def skipped_meals(plan: dict) -> int:
    # Saat ya da bütçe yüzünden plana konamayan öğün sayısı (varış/ayrılış saatinin hiç zaman
    # bırakmadığı öğünler sayılmaz)
    return sum("yemeği için" in w for w in plan.get("warnings", []))


def travel_min_per_day(plan: dict) -> float:
    days = [d for d in plan["days"] if d["stops"]]
    legs = [s.get("transport") for d in days for s in d["stops"]] + \
           [d.get("return_transport") for d in days]
    return round(sum(tr["duration_min"] for tr in legs if tr) / max(len(days), 1), 1)


def run(conn, data, provider, today: date) -> list[dict]:
    rows = []
    for sc in build_scenarios(today + timedelta(days=14)):
        plan = create_plan(conn, sc["inputs"], provider=provider, city_data=data)
        r = {k: "" for k in FIELDS}
        r.update(scenario=sc["name"], expected=sc["expect"], status=plan["status"],
                 ok_as_expected=plan["status"] == sc["expect"],
                 budget_try=plan["cost"]["budget_try"], plan_limit_try=plan["cost"]["plan_limit_try"],
                 total_try=plan["cost"]["total_try"], free_money_try=plan["cost"]["free_money_try"],
                 over_limit=plan["cost"]["total_try"] > plan["cost"]["plan_limit_try"] + 0.01,
                 duration_sec=(plan.get("metrics") or {}).get("duration_sec", ""))
        if plan["status"] == "ok":
            errors = validate_plan(plan, data)
            r["validation_errors"] = len(errors)
            for e in errors:
                print(f"  [{sc['name']}] {e}")
            r["stop_count"] = sum(len(d["stops"]) for d in plan["days"])
            r["meal_count"] = sum(s.get("kind") == "meal" for d in plan["days"] for s in d["stops"])
            r["skipped_meals"] = skipped_meals(plan)
            r["travel_min_per_day"] = travel_min_per_day(plan)
            m = plan["metrics"]
            if plan["hotel"]:
                r["hotel"] = plan["hotel"]["name"]
                r["hotel_class"] = (plan.get("hotel_choice") or {}).get("group_name", "")
                r["hotel_km"], r["cheapest_km"] = m["hotel_avg_distance_km"], m["cheapest_avg_distance_km"]
                if m["hotel_avg_distance_km"] is not None and m["cheapest_avg_distance_km"]:
                    r["t7_reduction_percent"] = round(
                        100 * (1 - m["hotel_avg_distance_km"] / m["cheapest_avg_distance_km"]), 1)
        if plan["status"] == "insufficient_budget":
            need = plan["min_budget_try"]
            r["min_budget_try"] = need
            at_min = create_plan(conn, {**sc["inputs"], "budget_try": need}, provider=provider,
                                 city_data=data, log=False)
            ok_at = at_min["status"] == "ok"
            r["skipped_meals_at_min"] = skipped_meals(at_min) if ok_at else ""
            not_below = create_plan(conn, {**sc["inputs"], "budget_try": need - 10}, provider=provider,
                                    city_data=data, log=False)["status"] == "insufficient_budget"
            r["min_budget_correct"] = ok_at and not_below
        rows.append(r)
    return rows


def summary(rows: list[dict]) -> list[str]:
    ok = [r for r in rows if r["status"] == "ok"]
    t7 = [r["t7_reduction_percent"] for r in ok if r["t7_reduction_percent"] != ""]
    mins = [r for r in rows if r["min_budget_correct"] != ""]
    durations = [r["duration_sec"] for r in rows if r["duration_sec"] != ""]
    lines = [
        f"Senaryo sayısı: {len(rows)} (beklenen sonuç: {sum(bool(r['ok_as_expected']) for r in rows)}/{len(rows)})",
        f"T2 — plan sınırını aşan plan: {sum(bool(r['over_limit']) for r in rows)} (hedef 0)",
        f"Doğrulayıcı hatası olan plan: {sum(1 for r in ok if r['validation_errors'])}",
    ]
    if t7:
        lines.append(f"T7 — otel–gezi uzaklığında ortalama azalma: %{sum(t7) / len(t7):.1f} "
                     f"(hedef ≥ %20; {sum(1 for x in t7 if x >= 20)}/{len(t7)} senaryo hedefte)")
    if mins:
        lines.append(f"'En az X TL' mesajı doğru: {sum(bool(r['min_budget_correct']) for r in mins)}/{len(mins)}")
    lines.append(f"Atlanan öğün (bütçe yeterliyken): {sum(r['skipped_meals'] or 0 for r in ok)} "
                 f"/ {sum(r['meal_count'] or 0 for r in ok) + sum(r['skipped_meals'] or 0 for r in ok)} öğün (hedef 0)")
    at_min = [r for r in mins if r["skipped_meals_at_min"] != ""]
    if at_min:
        lines.append(f"Tam 'en az X TL' bütçesiyle atlanan öğün: "
                     f"{sum(r['skipped_meals_at_min'] for r in at_min)} (hedef 0)")
    travel = [r["travel_min_per_day"] for r in ok if r["travel_min_per_day"] != ""]
    if travel:
        lines.append(f"Yolda geçen süre: gün başına ortalama {sum(travel) / len(travel):.0f} dk")
    if durations:
        lines.append(f"T1 — ortalama plan üretim süresi: {sum(durations) / len(durations):.3f} sn "
                     "(otel verisi önbellekten/demo kaynaktan)")
    return lines


def _main() -> int:
    p = argparse.ArgumentParser(description="Wholiday senaryo testleri")
    p.add_argument("--live", action="store_true", help="gerçek otel kaynağını kullan (kota harcar)")
    p.add_argument("--db", default=None, help="varsayılan: geçici veritabanı")
    p.add_argument("--out", default="senaryo_sonuclari.csv")
    a = p.parse_args()
    db = a.db or Path(tempfile.mkdtemp()) / "scenarios.db"
    conn = setup_city("istanbul", db=db, quiet=True)
    data = load_city_data("istanbul", conn)
    provider = get_provider() if a.live else DemoProvider()
    rows = run(conn, data, provider, date.today())
    with open(a.out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"Otel kaynağı: {provider.name}")
    for line in summary(rows):
        print(line)
    print(f"Ayrıntılar: {a.out}")
    return 0 if all(not r["over_limit"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(_main())
