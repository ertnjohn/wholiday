# Parça C testleri: plan doğrulayıcı, yorum özeti, düğüm puanı scripti, son fiyat kontrolü,
# ekran biçimlendirme ve arayüzün uçtan uca çalışması.
from __future__ import annotations

import copy
import importlib
import sys
from datetime import date, datetime, timedelta

import pytest

from app.formatting import (minutes_ago_text, price_check_text,
                            short_date, try_amount)
from data.price_check import average_deviation, check_latest_price
from llm.node_scoring import parse_scores, score_nodes
from llm.review_summary import parse_review_date, recent_reviews, summarize_reviews
from planner.create_plan import create_plan
from planner.validation import validate_plan
from tests.conftest import FakeHotelProvider, FakeLLM, next_weekday


def _plan(conn, data, provider=None, **over):
    d = next_weekday(4)
    inp = {"profile": [2, 5, 2, 3, 3], "budget_try": 15000, "city": "istanbul",
           "arrival": f"{d}T10:00", "departure": f"{d + timedelta(days=2)}T18:00",
           "people": 1, **over}
    return create_plan(conn, inp, provider=provider or FakeHotelProvider(), city_data=data, log=False)


# ---------------- C7: plan doğrulayıcı ----------------

def test_validator_accepts_good_plan(fresh_db):
    conn, data = fresh_db
    assert validate_plan(_plan(conn, data), data) == []


def _first_two_stop_day(plan):
    return next(d for d in plan["days"] if len(d["stops"]) >= 2)


@pytest.mark.parametrize("breaker,expected", [
    ("duplicate", "iki kez"),
    ("overlap", "yetişilemiyor"),
    ("duration", "ziyaret süresi"),
    ("closed", "kapalı"),
    ("budget", "plan sınırı aşıldı"),
    ("transport", "tutarsız"),
    ("free_money", "serbest para"),
])
def test_validator_catches_broken_plans(fresh_db, breaker, expected):
    conn, data = fresh_db
    plan = copy.deepcopy(_plan(conn, data))
    day = _first_two_stop_day(plan)
    s0, s1 = day["stops"][0], day["stops"][1]
    if breaker == "duplicate":
        day["stops"].append(copy.deepcopy(s1))
    elif breaker == "overlap":
        s1["start_time"] = s0["start_time"]
    elif breaker == "duration":
        s0["end_time"] = s0["start_time"]
    elif breaker == "closed":
        # Topkapı'yı (salı kapalı) bir salı gününe koy
        tue = next_weekday(1)
        plan["days"] = [{"date": tue.isoformat(), "stops": [{
            "node_id": "ist03", "name": "Topkapı Sarayı", "start_time": "10:00",
            "end_time": "13:00", "fee_try": 500, "transport": None}]}]
        plan["inputs"] = {**plan["inputs"], "arrival": f"{tue}T08:00", "departure": f"{tue}T22:00"}
    elif breaker == "budget":
        plan["cost"]["hotel_try"] = plan["hotel"]["total_price_try"] = plan["cost"]["plan_limit_try"]
        plan["cost"]["total_try"] = plan["cost"]["hotel_try"] + plan["cost"]["sightseeing_try"] + plan["cost"]["taxi_try"]
    elif breaker == "transport":
        s1["transport"] = {"mode": "walk", "duration_min": 1, "fee_try": 0.0}
    elif breaker == "free_money":
        plan["cost"]["free_money_try"] += 500
    errors = validate_plan(plan, data)
    assert any(expected in e for e in errors), errors


# ---------------- C5: yorum özeti ----------------

TODAY = date(2026, 11, 30)


@pytest.mark.parametrize("text,days", [
    ("3 ay önce", 90), ("bir hafta önce", 7), ("2 yıl önce", 730), ("dün", 1),
    ("3 months ago", 90), ("a week ago", 7), ("yesterday", 1), ("geçen ay", 30),
    ("2026-11-01T10:00:00Z", 29),
])
def test_parse_review_date(text, days):
    assert (TODAY - parse_review_date(text, TODAY)).days == days


def test_old_and_undated_reviews_dropped():
    reviews = [{"date_text": "3 yıl önce", "snippet": "eski"},
               {"date_text": "1 ay önce", "snippet": "yeni"},
               {"date_text": "bilinmiyor", "snippet": "tarihsiz"},
               {"date_text": "1 hafta önce", "snippet": "en yeni"}]
    assert [r["snippet"] for r in recent_reviews(reviews, TODAY)] == ["en yeni", "yeni"]


def test_review_summary_with_llm_and_cache(fresh_db):
    conn, _ = fresh_db
    llm, p = FakeLLM(), FakeHotelProvider()
    r = summarize_reviews(conn, "h-mid-center", "Merkez Otel", provider=p, llm=llm, today=TODAY)
    assert r["used_llm"] and r["summary"] == llm.reply and r["review_count"] == 1
    assert "Çok eski yorum" not in llm.prompts[0]           # 2 yıl kuralı
    again = summarize_reviews(conn, "h-mid-center", provider=p, llm=FakeLLM("başka"), today=TODAY)
    assert again["summary"] == llm.reply                     # önbellekten


def test_review_summary_fallback_without_llm(fresh_db):
    conn, _ = fresh_db
    r = summarize_reviews(conn, "h-x", provider=FakeHotelProvider(), llm=FakeLLM(available=False),
                          today=TODAY)
    assert not r["used_llm"] and "5,0/5" in r["summary"] and "Temiz ve merkezi." in r["summary"]
    assert summarize_reviews(conn, "h-y", provider=FakeHotelProvider(fail=True)) is None


# ---------------- C4: düğüm puanı scripti ----------------

def test_parse_scores():
    s = parse_scores('Tabii: ```json\n{"nature":2,"history":5,"adventure":1,"relaxation":3,'
                     '"crowd":4,"hint":"Sabah git"}\n```')
    assert s["history"] == 5 and s["hint"] == "Sabah git"
    with pytest.raises(ValueError):
        parse_scores('{"nature":9,"history":5,"adventure":1,"relaxation":3,"crowd":4}')


def test_score_nodes_writes_suggestions_only():
    rows = [{"node_id": "x1", "name": "Deneme", "category": "müze", "city": "istanbul",
             "nature": "1", "history": "5", "adventure": "1", "relaxation": "2", "crowd": "3"},
            {"node_id": "x2", "name": "Yorumsuz", "category": "park", "city": "istanbul",
             "nature": "5", "history": "1", "adventure": "1", "relaxation": "5", "crowd": "2"}]

    def reviews_fn(query):
        return [] if "Yorumsuz" in query else [{"date_text": "1 ay önce", "snippet": "Harika", "rating": 5}]
    llm = FakeLLM('{"nature":1,"history":4,"adventure":2,"relaxation":2,"crowd":5,"hint":"Kalabalık"}')
    out = score_nodes(rows, "İstanbul", reviews_fn=reviews_fn, llm=llm, today=TODAY)
    assert out[0]["suggested_history"] == 4 and out[0]["current_history"] == "5"
    assert out[1]["suggested_history"] == "" and "yorum" in out[1]["note"]


# ---------------- C6: son fiyat kontrolü ----------------

def test_price_check_warns_over_5_percent(fresh_db):
    conn, data = fresh_db
    plan = _plan(conn, data)
    hid = plan["hotel"]["hotel_id"]
    nightly = plan["hotel"]["nightly_price_try"]
    up = FakeHotelProvider(price_fn=lambda h, d: nightly * 1.08 if h == hid else 1000)
    r = check_latest_price(conn, plan, provider=up)
    assert r["found"] and r["warning"] and r["diff_percent"] == pytest.approx(8.0)
    same = FakeHotelProvider(price_fn=lambda h, d: nightly if h == hid else 1000)
    assert not check_latest_price(conn, plan, provider=same)["warning"]
    gone = FakeHotelProvider(missing={(hid, datetime.fromisoformat(plan["inputs"]["arrival"]).date())})
    assert not check_latest_price(conn, plan, provider=gone)["found"]
    dev = average_deviation(conn)
    assert dev["count"] == 2 and dev["over_limit"] == 1 and dev["mean_abs_percent"] == pytest.approx(4.0)


# ---------------- Ekran biçimlendirme ----------------

def test_formatting():
    assert try_amount(12345.6) == "12.346 TL"
    assert short_date("2026-12-11") == "11 Ara Cuma"
    now = datetime(2026, 11, 30, 12, 0)
    assert minutes_ago_text("2026-11-30T11:45:00", now) == "15 dk önce güncellendi"
    level, msg = price_check_text({"found": True, "old_price_try": 1000, "new_price_try": 1080,
                                   "diff_percent": 8.0, "warning": True})
    assert level == "warning" and "arttı" in msg


# ---------------- Arayüz (Streamlit taklidiyle uçtan uca) ----------------

@pytest.fixture()
def app_module(fresh_db, monkeypatch, tmp_path):
    from tests.fake_streamlit import make_fake_pydeck, make_fake_streamlit
    conn, data = fresh_db
    fake = make_fake_streamlit(submit=True)
    monkeypatch.setitem(sys.modules, "streamlit", fake)
    monkeypatch.setitem(sys.modules, "pydeck", make_fake_pydeck())
    monkeypatch.setenv("WHOLIDAY_HOTEL_SOURCE", "demo")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    sys.modules.pop("app.app", None)
    app = importlib.import_module("app.app")
    monkeypatch.setattr(app, "get_connection", lambda: conn)
    monkeypatch.setattr(app, "get_city_data", lambda city: data)
    return app, fake


def test_app_end_to_end(app_module):
    app, st = app_module
    st.session_state.update({"budget": 20000,
                             "arrival_date": next_weekday(4), "city": "istanbul"})
    st.session_state["departure_date"] = st.session_state["arrival_date"] + timedelta(days=2)
    app.main()
    plan = st.session_state["plan"]
    assert plan and plan["status"] == "ok"
    kinds = [k for k, _ in st.calls]
    assert "error" not in kinds
    assert ("button", "Bu yeri çıkar") in st.calls
    assert ("button", "Son fiyatı kontrol et") in st.calls
    assert any(k == "subheader" and v == "Misafirler ne diyor?" for k, v in st.calls)
    assert "pydeck_chart" in kinds                                   # günlük harita çizildi
    captions = [v for k, v in st.calls if k == "caption" and v]
    assert any(c.startswith("🏨 Otelden çıkış") for c in captions)
    assert any(c.startswith("🏨 Otele dönüş") for c in captions)

    # "Bu yeri çıkar" geri çağrısı: yerine alternatif konur, otel değişmez, ekranda not çıkar
    target = plan["days"][0]["stops"][0]["node_id"]
    app.on_remove_stop(target)
    new_plan = st.session_state["plan"]
    assert target not in {s["node_id"] for d in new_plan["days"] for s in d["stops"]}
    assert st.session_state["excluded"] == [target]
    if not new_plan["change"]["rebuilt"]:
        assert new_plan["hotel"]["hotel_id"] == plan["hotel"]["hotel_id"]
    st.calls.clear()
    app.main()
    assert any(k == "info" and "çıkarıldı" in (v or "") for k, v in st.calls) \
        or new_plan["change"]["rebuilt"]
    st.session_state["plan"] = plan                                  # aşağıdaki adımlar için

    # "Son fiyatı kontrol et" geri çağrısı (demo kaynak aynı fiyatı verir)
    app.on_check_price()
    assert st.session_state["price_check"]["found"]



def test_app_shows_min_budget(app_module):
    app, st = app_module
    st.session_state.update({"budget": 500, "arrival_date": next_weekday(4), "city": "istanbul"})
    st.session_state["departure_date"] = st.session_state["arrival_date"] + timedelta(days=2)
    app.main()
    errors = [v for k, v in st.calls if k == "error"]
    assert errors and "en az" in errors[0] and "TL gerekiyor" in errors[0]


def test_app_form_error(app_module):
    app, st = app_module
    d = next_weekday(4)
    st.session_state.update({"arrival_date": d, "departure_date": d - timedelta(days=1),
                             "city": "istanbul"})
    app.main()
    assert any(k == "error" and "Ayrılış" in v for k, v in st.calls)


# ---------------- Yeni: yemek, toplu taşıma, otel çıkış/dönüş, harita ----------------

def test_meals_and_hotel_legs(fresh_db):
    from planner.build_plan import day_windows, needed_meals
    from planner.create_plan import _to_datetime
    conn, data = fresh_db
    plan = _plan(conn, data, budget_try=25000, people=2)
    assert plan["status"] == "ok" and validate_plan(plan, data) == []
    windows = {d.isoformat(): (s, e) for d, s, e in day_windows(
        _to_datetime(plan["inputs"]["arrival"]), _to_datetime(plan["inputs"]["departure"]),
        data.settings)}
    for day in plan["days"]:
        if not day["stops"]:
            continue
        meals = [s["meal"] for s in day["stops"] if s["kind"] == "meal"]
        assert meals == needed_meals(data, *windows[day["date"]])   # gereken her öğün var
        assert day["stops"][0]["transport"] is not None             # otelden çıkış
        assert day["return_transport"] is not None and day["back_time"]
    c = plan["cost"]
    assert c["meal_try"] > 0
    assert c["total_try"] == pytest.approx(c["hotel_try"] + c["sightseeing_try"] + c["meal_try"]
                                           + c["taxi_try"] + c["transit_try"])


def test_transit_fare_per_person_taxi_per_car(ist):
    from data.database import get_travel_matrix
    from planner.transport import choose_transport
    conn, data = ist
    nodes = {n["node_id"]: n for n in data.nodes}
    # Süleymaniye -> Kariye: yürünmeyecek kadar uzak, toplu taşıma uygun
    one = data.transport_fn(nodes["ist10"], nodes["ist26"], 1)
    three = data.transport_fn(nodes["ist10"], nodes["ist26"], 3)
    assert one["mode"] == "transit"
    assert three["fee_try"] == pytest.approx(3 * one["fee_try"])
    # Şehirde toplu taşıma tanımlı değilse taksi seçilir
    matrix = get_travel_matrix(conn, "istanbul")
    no_transit = choose_transport(nodes["ist10"], nodes["ist26"], matrix,
                                  {**data.settings, "transit_fare_try": 0})
    assert no_transit["mode"] == "taxi"


def test_validator_catches_missing_return_and_bad_meal(fresh_db):
    conn, data = fresh_db
    plan = copy.deepcopy(_plan(conn, data))
    day = next(d for d in plan["days"] if d["stops"])
    day["return_transport"] = None
    meal = next(s for d in plan["days"] for s in d["stops"] if s["kind"] == "meal")
    meal["start_time"], meal["end_time"] = "16:00", "16:00"
    errors = validate_plan(plan, data)
    assert any("otele dönüş yolu eksik" in e for e in errors)
    assert any("penceresi dışında" in e for e in errors)


def test_day_map_points_and_tooltip(fresh_db):
    from app.map_view import build_day_map
    conn, data = fresh_db
    plan = _plan(conn, data)
    day = next(d for d in plan["days"] if d["stops"])
    nodes = {n["node_id"]: n for n in data.nodes}
    m = build_day_map(day, nodes, plan["hotel"])
    assert len(m["points"]) == len(day["stops"]) + 1
    assert m["points"][0]["label"] == "🏨"
    first = m["points"][1]
    assert first["name"] == day["stops"][0]["name"]
    assert day["stops"][0]["start_time"] in first["info"]
    assert m["path"][0] == m["path"][-1] == [plan["hotel"]["lon"], plan["hotel"]["lat"]]


# ---------------- "Bu yeri çıkar": yerine alternatif, planın geri kalanı aynı ----------------

def _stops(day):
    return [s["node_id"] for s in day["stops"]]


def _check_swap(plan, new, data, target):
    assert validate_plan(new, data) == []
    assert target not in {s["node_id"] for d in new["days"] for s in d["stops"]}
    assert target in new["excluded"]
    assert new["hotel"] == plan["hotel"]
    ch = new["change"]
    assert not ch["rebuilt"]
    for od, nd in zip(plan["days"], new["days"]):
        if od["date"] != ch["date"]:
            assert od == nd                                # diğer günler hiç değişmez
        elif not ch["day_rebuilt"]:
            # o günün diğer durakları yerinde kalır (saatleri en fazla ileri kayar)
            rest_old = [x for x in _stops(od) if x != target]
            rest_new = [x for x in _stops(nd) if ch["added"] is None or
                        x != next(s["node_id"] for s in nd["stops"] if s["name"] == ch["added"])]
            assert rest_old == rest_new
            for so in od["stops"]:
                sn = next((s for s in nd["stops"] if s["node_id"] == so["node_id"]), None)
                if sn and so["node_id"] != target:
                    assert sn["start_time"] >= so["start_time"]


@pytest.mark.parametrize("kind", ["meal", "sight"])
def test_remove_stop_puts_alternative(fresh_db, kind):
    from planner.create_plan import remove_stop
    conn, data = fresh_db
    plan = _plan(conn, data, budget_try=25000)
    swapped = 0
    for day in plan["days"]:
        for s in day["stops"]:
            if s["kind"] != kind:
                continue
            new = remove_stop(conn, plan, s["node_id"], provider=FakeHotelProvider(),
                              city_data=data, log=False)
            if new["change"]["rebuilt"]:
                continue
            _check_swap(plan, new, data, s["node_id"])
            if new["change"]["added"]:
                swapped += 1
                added = next(x for d in new["days"] for x in d["stops"]
                             if x["name"] == new["change"]["added"])
                assert added["kind"] == kind and added["meal"] == s["meal"]
    assert swapped > 0


def test_remove_stop_twice_and_logged(fresh_db):
    from planner.create_plan import remove_stop
    conn, data = fresh_db
    plan = _plan(conn, data, budget_try=25000)
    a = plan["days"][1]["stops"][0]["node_id"]
    first = remove_stop(conn, plan, a, provider=FakeHotelProvider(), city_data=data)
    b = next(s["node_id"] for s in first["days"][1]["stops"])
    second = remove_stop(conn, first, b, provider=FakeHotelProvider(), city_data=data)
    assert set(second["excluded"]) >= {a, b} and validate_plan(second, data) == []
    ids = {s["node_id"] for d in second["days"] for s in d["stops"]}
    assert a not in ids and b not in ids
    assert conn.execute("SELECT COUNT(*) FROM plan_log").fetchone()[0] == 2


def test_remove_stop_rebuilds_when_nothing_fits(fresh_db):
    # Başka hiçbir yemek mekânı kullanılamıyorsa plan baştan kurulur ve uyarı gösterilir
    from planner.create_plan import remove_stop
    conn, data = fresh_db
    plan = _plan(conn, data, budget_try=25000)
    meal = next(s for d in plan["days"] for s in d["stops"] if s["kind"] == "meal")
    used = {s["node_id"] for d in plan["days"] for s in d["stops"]}
    plan = {**plan, "excluded": [n["node_id"] for n in data.nodes
                                 if n.get("meal") and n["node_id"] not in used]}
    new = remove_stop(conn, plan, meal["node_id"], provider=FakeHotelProvider(),
                      city_data=data, log=False)
    assert new["status"] == "ok" and new["change"]["rebuilt"]
    assert "baştan kuruldu" in new["warnings"][0]
    assert meal["node_id"] not in {s["node_id"] for d in new["days"] for s in d["stops"]}
    assert validate_plan(new, data) == []


def test_fallback_summary_not_reused_and_reason_kept(fresh_db):
    conn, _ = fresh_db
    p = FakeHotelProvider()
    first = summarize_reviews(conn, "h-z", provider=p, llm=FakeLLM(available=False), today=TODAY)
    assert not first["used_llm"] and "anahtar yok" in first["llm_error"]
    # Anahtar sonradan eklendi: saklanan basit özet kullanılmaz, dil modeli yeniden denenir
    second = summarize_reviews(conn, "h-z", provider=p, llm=FakeLLM("Yeni özet."), today=TODAY)
    assert second["used_llm"] and second["summary"] == "Yeni özet."
