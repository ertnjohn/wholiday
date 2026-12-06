# Parça B testleri: bütçe, otel verisi ve önbellek, otel seçimi, ana akış.
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from data.hotel_cache import get_hotels
from data.hotels import DemoProvider, HotelSourceError, parse_serpapi_properties
from planner.budget import free_money, minimum_budget, plan_limit
from planner.build_plan import cheapest_meal_fees, minimum_meal_budget
from planner.create_plan import create_plan, normalize_inputs
import config
from planner.hotel_selection import band_index, band_label, choose_hotel, price_groups
from planner.transport import taxi_fare
from planner.validation import validate_plan
from tests.conftest import FakeHotelProvider, next_weekday


def _inputs(day: date, nights=2, budget=15000, people=1, profile=(3, 4, 2, 3, 3)):
    return {"profile": list(profile), "budget_try": budget, "city": "istanbul",
            "arrival": f"{day}T10:00", "departure": f"{day + timedelta(days=nights)}T18:00",
            "people": people}


# ---------------- B3: bütçe ----------------

def test_budget_examples_from_context():
    # Bağlam dosyasındaki örnekler
    assert plan_limit(12000) == 10200
    assert free_money(12000, 9150) == 2850
    assert minimum_budget(4500) == 5300        # 4500 / 0,85 ≈ 5294 -> 5300


def test_taxi_fare_minimum(ist):
    _, data = ist
    s = data.settings
    assert taxi_fare(100, s) == s["taxi_min_fare_try"]                       # kısa mesafe alt sınırı
    assert taxi_fare(10_000, s) == pytest.approx(s["taxi_base_fare_try"] + 10 * s["taxi_per_km_try"])


# ---------------- B1: SerpApi yanıtı ----------------

def test_parse_serpapi_drops_incomplete():
    payload = {"properties": [
        {"name": "Tam", "property_token": "t1", "gps_coordinates": {"latitude": 41, "longitude": 29},
         "rate_per_night": {"extracted_lowest": 1000}, "total_rate": {"extracted_lowest": 2100},
         "overall_rating": 4.4, "reviews": 50},
        {"name": "Koordinatsız", "property_token": "t2",
         "rate_per_night": {"extracted_lowest": 900}},
        {"name": "Fiyatsız", "property_token": "t3", "gps_coordinates": {"latitude": 41, "longitude": 29}},
        {"name": "Sadece gecelik", "property_token": "t4",
         "gps_coordinates": {"latitude": 41.01, "longitude": 29.01},
         "rate_per_night": {"extracted_lowest": 800}},
    ]}
    hotels = parse_serpapi_properties(payload, nights=2)
    assert [h["hotel_id"] for h in hotels] == ["t1", "t4"]
    assert hotels[1]["total_price_try"] == 1600


def test_demo_provider_is_deterministic(ist):
    conn, data = ist
    d = next_weekday(1)
    a = DemoProvider().search(data.settings, d, d + timedelta(days=2), 1)
    b = DemoProvider().search(data.settings, d, d + timedelta(days=2), 1)
    assert a == b and len(a) > 10
    assert all("(demo)" in h["name"] for h in a)


# ---------------- B2: önbellek ve hata durumu ----------------

def test_cache_within_60_minutes(fresh_db):
    conn, _ = fresh_db
    p = FakeHotelProvider()
    d = next_weekday(2)
    t0 = datetime(2026, 1, 1, 12, 0)
    get_hotels(conn, "istanbul", d, d + timedelta(days=1), provider=p, now=t0)
    r = get_hotels(conn, "istanbul", d, d + timedelta(days=1), provider=p, now=t0 + timedelta(minutes=59))
    assert p.calls == 1 and r.from_cache
    r = get_hotels(conn, "istanbul", d, d + timedelta(days=1), provider=p, now=t0 + timedelta(minutes=61))
    assert p.calls == 2 and not r.from_cache
    get_hotels(conn, "istanbul", d, d + timedelta(days=1), provider=p, use_cache=False, now=t0)
    assert p.calls == 3


def test_stale_cache_on_error(fresh_db):
    conn, _ = fresh_db
    d = next_weekday(2)
    t0 = datetime(2026, 1, 1, 12, 0)
    get_hotels(conn, "istanbul", d, d + timedelta(days=1), provider=FakeHotelProvider(), now=t0)
    broken = FakeHotelProvider(fail=True)
    r = get_hotels(conn, "istanbul", d, d + timedelta(days=1), provider=broken,
                   now=t0 + timedelta(hours=5))
    assert r.stale and r.hotels and r.minutes_ago(t0 + timedelta(hours=5)) == 300
    with pytest.raises(HotelSourceError):
        get_hotels(conn, "istanbul", d, d + timedelta(days=3), provider=broken)


# ---------------- B5: otel seçimi ve ana akış ----------------

def _h(hid, price, lat=41.01, lon=28.98, rating=4.2, reviews=100, nightly=None):
    # nightly verilmezse 1 gecelik sayılır (gecelik = toplam)
    return {"hotel_id": hid, "lat": lat, "lon": lon, "total_price_try": price,
            "nightly_price_try": nightly or price, "rating": rating, "review_count": reviews}


def test_price_bands():
    # Sabit gecelik bantlar: < 2.000 Ekonomik · 2.000–3.000 Orta · 3.000–5.000 Konforlu ·
    # 5.000–10.000 Lüks · 10.000–20.000 Üst lüks · ≥ 20.000 Saray
    hotels = [_h("a", 1500), _h("b", 2000), _h("c", 2999), _h("d", 3000), _h("e", 7000),
              _h("f", 9000, nightly=4500),                   # 2 gece 9.000 TL -> gecelik 4.500
              _h("g", 15000), _h("h", 43000)]
    assert [band_index(h) for h in hotels] == [0, 1, 1, 2, 3, 2, 4, 5]
    assert [len(g) for g in price_groups(hotels)] == [1, 2, 2, 1, 1, 1]
    assert band_label(0) == "gecelik 2.000 TL altı"
    assert band_label(2) == "gecelik 3.000–5.000 TL"
    assert band_label(3) == "gecelik 5.000–10.000 TL"
    assert band_label(5) == "gecelik 20.000 TL ve üstü"


def test_highest_affordable_band_then_nearest():
    points = [(41.008, 28.978), (41.011, 28.983)]
    hotels = [_h("cheap-near", 1500, 41.009, 28.979), _h("mid-far", 2500, 41.05, 29.02),
              _h("comfort", 4000, 41.03, 29.00), _h("lux-near", 12000, 41.010, 28.981),
              _h("lux-far", 9000, 41.07, 29.04)]
    # Para Üst lüks'e yetiyorsa o banttan rotaya en yakın (pahalı olsa da)
    best, info = choose_hotel(hotels, 20000, points)
    assert best["hotel_id"] == "lux-near" and info["group_name"] == "Üst lüks"
    assert info["group_range"] == "gecelik 10.000–20.000 TL"
    # 10.000 TL: lux-near sığmaz, Lüks bandında sığan lux-far seçilir (yakınlık ikinci planda)
    assert choose_hotel(hotels, 10000, points)[0]["hotel_id"] == "lux-far"
    # 5.000 TL: Konforlu
    best, info = choose_hotel(hotels, 5000, points)
    assert best["hotel_id"] == "comfort" and info["group_name"] == "Konforlu"
    assert choose_hotel(hotels, 2000, points)[0]["hotel_id"] == "cheap-near"
    assert choose_hotel(hotels, 1000, points) == (None, {})
    assert choose_hotel(hotels, 2000, [])[0]["hotel_id"] == "cheap-near"   # durak yoksa banttaki en iyi


def test_far_hotels_are_skipped():
    # Ortalama 10 km'den uzak otel (ör. havalimanı) aday sayılmaz; bir alt banda inilir
    points = [(41.008, 28.978)]
    hotels = [_h("airport-lux", 9000, 41.26, 28.74), _h("center-comfort", 4000, 41.01, 28.98)]
    best, info = choose_hotel(hotels, 20000, points)
    assert best["hotel_id"] == "center-comfort" and info["group_name"] == "Konforlu"
    # Hepsi uzaksa sınır aranmaz: yine bir otel seçilir
    assert choose_hotel(hotels[:1], 20000, points)[0]["hotel_id"] == "airport-lux"


def test_demo_has_luxury_hotels():
    # Demo listede 5 yıldızlı oteller (Lüks, Üst lüks, Saray) var; kota harcamadan denenebilir
    d = next_weekday(1)
    hotels = DemoProvider().search({"city": "istanbul", "center_lat": 41.0082,
                                    "center_lon": 28.9784}, d, d + timedelta(days=2), 1)
    bands = [band_index(h) for h in hotels]
    assert bands.count(3) >= 2 and bands.count(4) >= 2 and bands.count(5) >= 1


def test_rich_budget_gets_luxury_hotel(fresh_db):
    # Bütçe arttıkça otel sınıfı yükselir (1 kişi, 2 gece, demo oteller):
    # 50.000 TL -> Üst lüks (gecelik 10–20 bin), 120.000 TL -> Saray (gecelik 20 bin üstü)
    conn, data = fresh_db
    d = next_weekday(1)
    for budget, cls, min_nightly in ((50000, "Üst lüks", 10000), (120000, "Saray", 20000)):
        plan = create_plan(conn, _inputs(d, budget=budget), provider=DemoProvider(),
                           city_data=data, log=False)
        assert plan["status"] == "ok" and validate_plan(plan, data) == []
        assert plan["hotel_choice"]["group_name"] == cls
        assert plan["hotel"]["nightly_price_try"] >= min_nightly
        assert plan["cost"]["total_try"] <= plan["cost"]["plan_limit_try"]


def test_serpapi_searches_every_district_and_merges(monkeypatch):
    from data.hotels import SerpApiProvider
    calls = []

    def fake_one(self, query, check_in, check_out, people):
        calls.append(query)
        if query == "B":
            raise HotelSourceError("bir ilçe hata verdi")
        return [{"hotel_id": "shared", "total_price_try": 900 if query == "C" else 1000},
                {"hotel_id": f"only-{query}", "total_price_try": 500}]
    monkeypatch.setattr(SerpApiProvider, "_search_one", fake_one)
    p = SerpApiProvider(api_key="x")
    d = next_weekday(2)
    out = p.search({"hotel_query": "A; B ;C"}, d, d + timedelta(days=1), 1)
    assert sorted(calls) == ["A", "B", "C"]
    ids = {h["hotel_id"]: h["total_price_try"] for h in out}
    assert ids == {"shared": 900, "only-A": 500, "only-C": 500}          # tekil, ucuz olan
    monkeypatch.setattr(SerpApiProvider, "_search_one",
                        lambda *a: (_ for _ in ()).throw(HotelSourceError("hepsi")))
    with pytest.raises(HotelSourceError):
        p.search({"hotel_query": "A;B"}, d, d + timedelta(days=1), 1)


def test_luxury_query_filter(monkeypatch):
    # "| hotel_class=5" eki SerpApi'ye yıldız filtresi olarak gider, sorgu metninden çıkarılır
    from data.hotels import SerpApiProvider, hotel_queries, parse_hotel_query
    assert parse_hotel_query("Kadıköy otelleri") == ("Kadıköy otelleri", {})
    assert parse_hotel_query("Merkez 5 yıldızlı oteller | hotel_class=5") == \
        ("Merkez 5 yıldızlı oteller", {"hotel_class": "5"})
    assert parse_hotel_query("X | hotel_class = 4, 5")[1] == {"hotel_class": "4,5"}
    assert parse_hotel_query("İstanbul 5 yıldızlı oteller | hotel_class=5 | min_price=8000") == \
        ("İstanbul 5 yıldızlı oteller", {"hotel_class": "5", "min_price": "8000"})
    for bad in ("X | hotel_class=6", "X | stars=5", "X | hotel_class=", " | hotel_class=5",
                "X | min_price=abc", "X | min_price=0", "X | min_price=1,2"):
        with pytest.raises(HotelSourceError):
            parse_hotel_query(bad)
    with pytest.raises(HotelSourceError):
        hotel_queries({"hotel_query": "A;B | yanlis=1"})       # ayar hatası hemen görünür
    sent = []
    monkeypatch.setattr(SerpApiProvider, "_get", lambda self, params: sent.append(params) or {})
    p = SerpApiProvider(api_key="x")
    d = next_weekday(2)
    p.search({"hotel_query": "Kadıköy otelleri;Merkez 5 yıldızlı oteller | hotel_class=5"},
             d, d + timedelta(days=1), 1)
    by_q = {x["q"]: x for x in sent}
    assert set(by_q) == {"Kadıköy otelleri", "Merkez 5 yıldızlı oteller"}
    assert "hotel_class" not in by_q["Kadıköy otelleri"]
    assert by_q["Merkez 5 yıldızlı oteller"]["hotel_class"] == "5"


def test_istanbul_settings_have_luxury_query():
    # İstanbul: 6 ilçe araması + 1 adet pahalı 5 yıldızlı otel araması
    import csv
    from pathlib import Path
    from data.hotels import hotel_queries, parse_hotel_query
    path = Path(__file__).resolve().parent.parent / "data" / "istanbul" / "city_settings.csv"
    with open(path, newline="", encoding="utf-8-sig") as f:
        row = next(csv.DictReader(ln for ln in f if not ln.lstrip().startswith("#")))
    queries = hotel_queries(row)
    assert len(queries) == 7
    lux = [parse_hotel_query(q)[1] for q in queries if parse_hotel_query(q)[1]]
    assert len(lux) == 1 and lux[0]["hotel_class"] == "5" and int(lux[0]["min_price"]) >= 5000


def test_parse_property_price():
    from data.hotels import parse_serpapi_property_price
    payload = {"name": "Otel", "rate_per_night": {"extracted_lowest": 1500},
               "total_rate": {"extracted_lowest": 3100}, "overall_rating": 4.5, "reviews": 80}
    h = parse_serpapi_property_price(payload, "tok", nights=2)
    assert h["hotel_id"] == "tok" and h["total_price_try"] == 3100 and h["nightly_price_try"] == 1500
    assert parse_serpapi_property_price({"name": "Fiyatsız"}, "tok", 2) is None


def test_create_plan_ok(fresh_db, monkeypatch):
    # Bütçe, gezi planı doyduktan sonra otele merkezdeki oteli alacak para kalsın diye yüksek
    conn, data = fresh_db
    plan = create_plan(conn, _inputs(next_weekday(4), budget=30000), provider=FakeHotelProvider(),
                       city_data=data)
    assert plan["status"] == "ok"
    assert validate_plan(plan, data) == []
    c = plan["cost"]
    assert c["total_try"] <= c["plan_limit_try"]
    assert c["free_money_try"] == pytest.approx(c["budget_try"] - c["total_try"])
    # Otel şehrin dışındaki ucuz otel olmamalı (bütçe daha iyi bir banda yetiyor)
    assert plan["hotel"]["hotel_id"] != "h-cheap-far"
    m = plan["metrics"]
    assert m["hotel_avg_distance_km"] < m["cheapest_avg_distance_km"]
    assert conn.execute("SELECT COUNT(*) FROM plan_log").fetchone()[0] == 1


def test_insufficient_budget_message_is_exact(fresh_db):
    conn, data = fresh_db
    d = next_weekday(4)
    p = FakeHotelProvider()
    low = create_plan(conn, _inputs(d, budget=1000), provider=p, city_data=data)
    assert low["status"] == "insufficient_budget"
    need = low["min_budget_try"]
    inp = _inputs(d, budget=1000)
    meals = minimum_meal_budget(data, inp["arrival"], inp["departure"], 1)
    assert need == minimum_budget(1000 * 2 + meals)       # en ucuz otel 2 gece + öğünler ve yollar
    assert f"{need:,.0f}".replace(",", ".") in low["message"]
    ok = create_plan(conn, _inputs(d, budget=need), provider=p, city_data=data)
    assert ok["status"] == "ok"
    # Tam bu bütçeyle bile hiçbir öğün atlanmaz (öğünler önceliklidir)
    assert not [w for w in ok["warnings"] if "yemeği için" in w]
    assert create_plan(conn, _inputs(d, budget=need - 20), provider=p,
                       city_data=data)["status"] == "insufficient_budget"


def test_cheapest_meal_fees_uses_distinct_restaurants():
    # Her restoran bir kez kullanılabilir: 3 öğün için en ucuz 3 FARKLI uygun restoran
    rs = [{"fee_try": 100, "meal": "both"}, {"fee_try": 150, "meal": "lunch"},
          {"fee_try": 200, "meal": "lunch"}, {"fee_try": 400, "meal": "dinner"},
          {"fee_try": 500, "meal": "both"}]
    assert cheapest_meal_fees(rs, ["lunch", "dinner"]) == 100 + 150     # 100 akşama, 150 öğleye
    assert cheapest_meal_fees(rs, ["lunch", "lunch", "dinner"]) == 100 + 150 + 200
    assert cheapest_meal_fees(rs, ["dinner", "dinner"]) == 100 + 400
    assert cheapest_meal_fees(rs, []) == 0


def test_day_trip_without_hotel(fresh_db):
    conn, data = fresh_db
    plan = create_plan(conn, _inputs(next_weekday(2), nights=0, budget=2000),
                       provider=FakeHotelProvider(fail=True), city_data=data)
    assert plan["status"] == "ok" and plan["hotel"] is None
    assert validate_plan(plan, data) == []


def test_hotel_error_without_cache(fresh_db):
    conn, data = fresh_db
    plan = create_plan(conn, _inputs(next_weekday(2)), provider=FakeHotelProvider(fail=True),
                       city_data=data)
    assert plan["status"] == "hotel_error" and plan["message"]


@pytest.mark.parametrize("bad,msg", [
    ({"budget_try": 0}, "Bütçe"),
    ({"departure": "2020-01-01T10:00"}, "Ayrılış"),
    ({"profile": [1, 2, 3]}, "profil"),
    ({"people": 0}, "Kişi"),
])
def test_input_validation(bad, msg):
    with pytest.raises(ValueError, match=msg):
        normalize_inputs({**_inputs(next_weekday(1)), **bad})


def test_exclude_through_main_flow(fresh_db):
    conn, data = fresh_db
    inp = _inputs(next_weekday(5))
    p = FakeHotelProvider()
    first = create_plan(conn, inp, provider=p, city_data=data)
    target = first["days"][0]["stops"][0]["node_id"]
    second = create_plan(conn, inp, [target], provider=p, city_data=data)
    assert target not in {s["node_id"] for d in second["days"] for s in d["stops"]}
    assert validate_plan(second, data) == []
    assert p.calls == 1                                    # otel listesi önbellekten


def _long_transit_legs(plan, min_min=30):
    legs = [s.get("transport") for d in plan["days"] for s in d["stops"]] + \
           [d.get("return_transport") for d in plan["days"]]
    return [tr for tr in legs if tr and tr["mode"] == "transit" and tr["duration_min"] >= min_min]


def test_taxi_upgrade_with_more_money(fresh_db, monkeypatch):
    # Para artınca uzun toplu taşıma yolları taksiye çevrilir; plan yine geçerli ve sınırın içinde
    conn, data = fresh_db
    d = next_weekday(1)
    monkeypatch.setattr(config, "TAXI_UPGRADE_SHARE", 0.0)
    base = create_plan(conn, _inputs(d, budget=200000), provider=FakeHotelProvider(),
                       city_data=data, log=False)
    monkeypatch.setattr(config, "TAXI_UPGRADE_SHARE", 0.5)
    rich = create_plan(conn, _inputs(d, budget=200000), provider=FakeHotelProvider(),
                       city_data=data, log=False)
    assert validate_plan(rich, data) == []
    assert rich["cost"]["total_try"] <= rich["cost"]["plan_limit_try"]
    assert _long_transit_legs(base), "senaryoda çevrilecek uzun toplu taşıma yolu olmalı"
    assert len(_long_transit_legs(rich)) < len(_long_transit_legs(base))
    assert rich["cost"]["taxi_try"] > base["cost"]["taxi_try"]
    assert any("taksiye çevrildi" in n for n in rich["notes"])
    # Duraklar aynı kalır, yalnızca ulaşım değişir
    stops = lambda p: [s["node_id"] for dd in p["days"] for s in dd["stops"]]
    assert stops(rich) == stops(base)


def test_no_taxi_upgrade_without_spare_money(fresh_db):
    # Bütçe tam "en az X TL" iken artan para yok: hiçbir yol taksiye çevrilmez
    conn, data = fresh_db
    d = next_weekday(1)
    p = FakeHotelProvider()
    need = create_plan(conn, _inputs(d, budget=1000), provider=p, city_data=data,
                       log=False)["min_budget_try"]
    plan = create_plan(conn, _inputs(d, budget=need), provider=p, city_data=data, log=False)
    assert plan["status"] == "ok"
    assert not any("taksiye çevrildi" in n for n in plan["notes"])


def test_hotel_upgrade_with_leftover_money(fresh_db, monkeypatch):
    # Plan bittikten sonra para artıyorsa önce daha üst sınıf otel denenir (taksiden önce);
    # artan para azalır, plan yine geçerli ve sınırın içinde. 26.000 TL'de 1. geçişten sonra para
    # Lüks otele yetmiyor; plan bitince artan parayla Lüks'e çıkılıyor.
    conn, data = fresh_db
    d = next_weekday(1)
    monkeypatch.setattr(config, "TAXI_UPGRADE_SHARE", 0.0)
    monkeypatch.setattr(config, "HOTEL_UPGRADE_STEPS", 0)
    plain = create_plan(conn, _inputs(d, budget=26000), provider=FakeHotelProvider(),
                        city_data=data, log=False)
    monkeypatch.setattr(config, "HOTEL_UPGRADE_STEPS", 2)
    up = create_plan(conn, _inputs(d, budget=26000), provider=FakeHotelProvider(),
                     city_data=data, log=False)
    assert validate_plan(up, data) == []
    assert up["hotel_choice"]["group"] > plain["hotel_choice"]["group"]
    assert up["hotel_choice"].get("upgraded")
    assert up["cost"]["free_money_try"] < plain["cost"]["free_money_try"]
    assert up["cost"]["total_try"] <= up["cost"]["plan_limit_try"]
    assert any("üst sınıf bir otel" in n for n in up["notes"])
