# Parça B testleri: bütçe, otel verisi ve önbellek, otel seçimi, ana akış.
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from data.hotel_cache import get_hotels
from data.hotels import DemoProvider, HotelSourceError, parse_serpapi_properties
from planner.budget import free_money, minimum_budget, plan_limit
from planner.create_plan import create_plan, normalize_inputs
import config
from planner.hotel_selection import (choose_hotel, median_price, pick_group, price_groups,
                                      select_hotel)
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

def _h(hid, price, lat=41.01, lon=28.98, rating=4.2, reviews=100):
    return {"hotel_id": hid, "lat": lat, "lon": lon, "total_price_try": price,
            "rating": rating, "review_count": reviews}


def test_price_groups_and_group_choice():
    # Açıklamadaki örnek: 5 grup, ortancalar 2.500 / 3.800 / 5.000 / 6.800 / 12.000 TL
    hotels = []
    for g, prices in enumerate([(2400, 2500, 2600), (3700, 3800, 3900), (4900, 5000, 5100),
                                (6700, 6800, 6900), (11000, 12000, 13000)]):
        hotels += [_h(f"g{g}-{i}", p) for i, p in enumerate(prices)]
    groups = price_groups(hotels)
    assert len(groups) == 5 and all(len(g) == 3 for g in groups)
    assert [median_price(g) for g in groups] == [2500, 3800, 5000, 6800, 12000]
    assert pick_group(groups, 6300) == 2          # otel payı 6.300 -> Orta
    assert pick_group(groups, 7650) == 3          # 7.650 -> Konforlu
    assert pick_group(groups, 2800) == 0          # 2.800 -> Ekonomik
    assert pick_group(groups, 14000) == 4         # 14.000 -> Lüks
    assert pick_group(groups, 1000) == 0          # hiçbiri sığmıyor -> en ucuz grup
    hotel, info = choose_hotel(hotels, 9000, [(41.01, 28.98)], hotel_budget=6300)
    assert hotel["hotel_id"].startswith("g2-") and info["group_name"] == "Orta"
    # Otel payı otele kalan paradan büyük olamaz: sınıf kalan paraya göre kısılır
    hotel, info = choose_hotel(hotels, 4000, [(41.01, 28.98)], hotel_budget=20000)
    assert info["group"] == 2 and hotel["total_price_try"] <= 4000


def test_group_follows_money_left():
    points = [(41.008, 28.978), (41.011, 28.983)]
    hotels = [_h("cheap", 1000, 41.10, 29.10), _h("far", 2000, 41.10, 29.10),
              _h("near", 2100, 41.01, 28.98), _h("lux", 9000, 41.008, 28.978)]
    # 4 otel -> 4 grup; otel payı verilmezse kalan para kullanılır: 3.000 -> 3. grup (near)
    assert select_hotel(hotels, 3000, points)["hotel_id"] == "near"
    # 1.500 -> en ucuz grup
    assert select_hotel(hotels, 1500, points)["hotel_id"] == "cheap"
    assert select_hotel(hotels, 500, points) is None
    assert select_hotel(hotels, 1500, [])["hotel_id"] == "cheap"          # durak yoksa en ucuz


def test_nearest_within_group(monkeypatch):
    monkeypatch.setattr(config, "HOTEL_PRICE_GROUPS", 1)                  # tek grup
    points = [(41.008, 28.978), (41.011, 28.983)]
    hotels = [_h("far", 1000, 41.10, 29.10), _h("near", 2000, 41.01, 28.98),
              _h("lux", 9000, 41.008, 28.978)]
    best, info = choose_hotel(hotels, 2500, points)                       # lux sığmıyor
    assert best["hotel_id"] == "near" and info["reason"] == "nearest"


def test_rating_breaks_ties_among_near_hotels(monkeypatch):
    monkeypatch.setattr(config, "HOTEL_PRICE_GROUPS", 1)
    points = [(41.0100, 28.9800)]
    hotels = [_h("nearest", 2000, 41.0100, 28.9800, rating=3.9, reviews=500),
              _h("good", 2000, 41.0130, 28.9800, rating=4.8, reviews=900),       # ~0,33 km
              _h("few", 2000, 41.0105, 28.9800, rating=5.0, reviews=2),          # az yorum
              _h("far-best", 2000, 41.0300, 28.9800, rating=5.0, reviews=3000)]  # ~2,2 km
    best, info = choose_hotel(hotels, 10000, points)
    assert best["hotel_id"] == "good" and info["reason"] == "rating"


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


def test_parse_property_price():
    from data.hotels import parse_serpapi_property_price
    payload = {"name": "Otel", "rate_per_night": {"extracted_lowest": 1500},
               "total_rate": {"extracted_lowest": 3100}, "overall_rating": 4.5, "reviews": 80}
    h = parse_serpapi_property_price(payload, "tok", nights=2)
    assert h["hotel_id"] == "tok" and h["total_price_try"] == 3100 and h["nightly_price_try"] == 1500
    assert parse_serpapi_property_price({"name": "Fiyatsız"}, "tok", 2) is None


def test_create_plan_ok(fresh_db):
    # 15.000 TL, Dengeli: otel payı 12.750 x 0,45 ≈ 5.740 TL -> merkezdeki otelin sınıfı
    conn, data = fresh_db
    plan = create_plan(conn, _inputs(next_weekday(4)), provider=FakeHotelProvider(), city_data=data)
    assert plan["status"] == "ok"
    assert validate_plan(plan, data) == []
    c = plan["cost"]
    assert c["total_try"] <= c["plan_limit_try"]
    assert c["free_money_try"] == pytest.approx(c["budget_try"] - c["total_try"])
    assert plan["hotel"]["hotel_id"] == "h-mid-center"     # merkezdeki otel rotaya daha yakın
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
    assert need == minimum_budget(1000 * 2)                       # en ucuz otel 2 gece
    assert f"{need:,.0f}".replace(",", ".") in low["message"]
    assert create_plan(conn, _inputs(d, budget=need), provider=p, city_data=data)["status"] == "ok"
    assert create_plan(conn, _inputs(d, budget=need - 20), provider=p,
                       city_data=data)["status"] == "insufficient_budget"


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
    ({"hotel_priority": "lüks"}, "önceliği"),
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


# ---------------- B3/B5: bütçe dengesi (otel payı, kullanıcı önceliği) ----------------

def test_hotel_budget_share_floor_and_minimum():
    from planner.create_plan import hotel_budget
    assert hotel_budget(17000, 2000, 3000, "balanced") == pytest.approx(7650)     # %45
    assert hotel_budget(17000, 2000, 3000, "sightseeing") == pytest.approx(4250)  # %25
    assert hotel_budget(17000, 2000, 3000, "comfort") == pytest.approx(11050)     # %65
    assert hotel_budget(17000, 2000, 9000, "comfort") == pytest.approx(8000)      # geziye taban kalır
    assert hotel_budget(5000, 4500, 3000, "sightseeing") == pytest.approx(4500)   # en ucuz otelden az olmaz


def test_trip_floor_counts_meals_and_transport(ist):
    from planner.create_plan import trip_floor
    _, data = ist
    d = next_weekday(4)
    one = trip_floor(data, datetime.fromisoformat(f"{d}T10:00"),
                     datetime.fromisoformat(f"{d + timedelta(days=2)}T18:00"), 1)
    three = trip_floor(data, datetime.fromisoformat(f"{d}T10:00"),
                       datetime.fromisoformat(f"{d + timedelta(days=2)}T18:00"), 3)
    assert one > 0 and three == pytest.approx(3 * one)


def _class(plan):
    return plan["hotel_choice"]["group"]


def test_priority_and_budget_drive_hotel_class(fresh_db):
    conn, data = fresh_db
    p = DemoProvider()
    d = next_weekday(1, date.today() + timedelta(days=10))
    plans = {}
    for budget in (8000, 20000):
        for prio in ("sightseeing", "balanced", "comfort"):
            plan = create_plan(conn, {**_inputs(d, budget=budget), "hotel_priority": prio},
                               provider=p, city_data=data, log=False)
            assert plan["status"] == "ok" and validate_plan(plan, data) == []
            assert plan["cost"]["total_try"] <= plan["cost"]["plan_limit_try"] + 1e-6
            assert plan["hotel_choice"]["priority"] == prio
            plans[budget, prio] = plan
    # 20.000 TL'yi Dengeli seçen en ucuz sınıfa düşmez
    assert _class(plans[20000, "balanced"]) > 1
    # Öncelik konfora kaydıkça otel sınıfı düşmez; bütçe artınca da düşmez
    for b in (8000, 20000):
        assert (_class(plans[b, "sightseeing"]) <= _class(plans[b, "balanced"])
                <= _class(plans[b, "comfort"]))
    for prio in ("sightseeing", "balanced", "comfort"):
        assert _class(plans[8000, prio]) <= _class(plans[20000, prio])
    # Varsayılan öncelik Dengeli
    default = create_plan(conn, _inputs(d, budget=20000), provider=p, city_data=data, log=False)
    assert default["inputs"]["hotel_priority"] == "balanced"
