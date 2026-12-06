# Parça A testleri: veri yükleme, süre matrisi, puanlama, planlayıcı, plan kayıtları.
#
# Çalıştırma: python -m pytest tests -q
from __future__ import annotations

import itertools
from datetime import datetime, time, timedelta

import pytest

from data.node_loader import parse_time_range, read_csv
from data.travel_matrix import NO_WALK_MIN, haversine_m
from logs.plan_log import export_csv, save_plan
from planner.build_plan import MAX_STOPS_PER_DAY, build_plan, day_windows
from planner.scoring import suitability
from planner.validation import validate_plan
from tests.conftest import ROOT, next_weekday


# ---------------- A2: düğüm tablosu ----------------

def test_istanbul_csv_is_valid():
    records, errors = read_csv(ROOT / "data" / "istanbul" / "nodes.csv")
    assert errors == []
    assert len(records) >= 40
    assert {r["zone"] for r in records} == {"europe", "asia"}


def test_parse_time_range():
    assert parse_time_range("09:00-17:30") == (540, 1050)
    assert parse_time_range("kapalı") is None
    assert parse_time_range("closed") is None
    assert parse_time_range("00:00-24:00") == (0, 1440)
    with pytest.raises(ValueError):
        parse_time_range("18:00-09:00")


def test_invalid_rows_are_listed(tmp_path):
    lines = (ROOT / "data" / "istanbul" / "nodes.csv").read_text(encoding="utf-8").splitlines()
    broken = lines[1].replace("09:00-19:00", "19:00-09:00", 1)      # açılış > kapanış
    dup = lines[2].replace("ist02", "ist01", 1)                      # tekrar eden kimlik
    (tmp_path / "b.csv").write_text("\n".join([lines[0], broken, lines[2], dup]), encoding="utf-8")
    records, errors = read_csv(tmp_path / "b.csv")
    assert len(records) == 1
    assert any("open_mon" in e for e in errors)
    assert any("tekrar" in e for e in errors)


# ---------------- A3: süre matrisi ----------------

def test_matrix_complete_and_asymmetric(ist):
    conn, data = ist
    n = len(data.nodes)
    count = conn.execute("SELECT COUNT(*) FROM travel_matrix WHERE city='istanbul'").fetchone()[0]
    assert count == n * (n - 1) * 2
    # İstiklal (tip 2, Taksim -> Tünel): Tünel'den Galata Kulesi'ne, Galata'dan Taksim'e göre yakın
    a = conn.execute("SELECT duration_min FROM travel_matrix WHERE source_id='ist12' "
                     "AND target_id='ist11' AND mode='walk'").fetchone()[0]
    b = conn.execute("SELECT duration_min FROM travel_matrix WHERE source_id='ist11' "
                     "AND target_id='ist12' AND mode='walk'").fetchone()[0]
    assert a < b


def test_bosphorus_crossing(ist):
    conn, data = ist
    nodes = {x["node_id"]: x for x in data.nodes}
    walk, car = (conn.execute(
        "SELECT duration_min, distance_m FROM travel_matrix WHERE source_id='ist01' "
        f"AND target_id='ist35' AND mode='{m}'").fetchone() for m in ("walk", "car"))
    straight = haversine_m(nodes["ist01"]["end_lat"], nodes["ist01"]["end_lon"],
                           nodes["ist35"]["start_lat"], nodes["ist35"]["start_lon"])
    method = conn.execute("SELECT method FROM travel_matrix WHERE source_id='ist01' "
                          "AND target_id='ist35' AND mode='walk'").fetchone()[0]
    if method == "estimated":
        assert walk[0] == NO_WALK_MIN              # karşıya yürünemez
        assert car[1] > straight * 1.3             # araç köprü/tünelden dolaşır
    tr = data.transport_fn(nodes["ist01"], nodes["ist35"])
    assert tr["mode"] in ("transit", "taxi")       # karşı yakaya yürünmez
    if tr["mode"] == "transit":                    # yaka değiştirmek bir aktarma sayılır
        s = data.settings
        assert tr["fee_try"] == pytest.approx(s["transit_fare_try"] + s["transit_transfer_fare_try"])


# ---------------- A4: puanlama ----------------

def test_scoring_follows_profile(ist):
    _, data = ist
    nodes = {x["node_id"]: x for x in data.nodes}
    history_lover = {"nature": 1, "history": 5, "adventure": 1, "relaxation": 1, "crowd": 3}
    nature_lover = {"nature": 5, "history": 1, "adventure": 3, "relaxation": 4, "crowd": 1}
    palace, forest = nodes["ist03"], nodes["ist30"]
    assert suitability(history_lover, palace) > suitability(history_lover, forest)
    assert suitability(nature_lover, forest) > suitability(nature_lover, palace)
    assert 0 <= suitability(history_lover, forest) <= 1


# ---------------- A5: planlayıcı ----------------

PROFILES = [(3, 3, 3, 3, 3), (1, 5, 1, 2, 4), (5, 1, 4, 4, 1), (2, 4, 3, 2, 5)]
BUDGETS = [0, 300, 1500, 6000]


def _periods():
    # Cuma–pazar, tek gün pazartesi (çok yer kapalı), gece varış
    fri, mon = next_weekday(4), next_weekday(0)
    at = lambda d, h, m=0: datetime.combine(d, time(h, m))
    return [
        (at(fri, 10, 30), at(fri + timedelta(days=2), 18)),
        (at(mon, 8), at(mon, 21)),
        (at(mon, 22), at(mon + timedelta(days=2), 12)),
    ]


@pytest.mark.parametrize("profile,budget,period",
                         list(itertools.product(PROFILES, BUDGETS, _periods())))
def test_plan_rules(ist, profile, budget, period):
    _, data = ist
    trip = build_plan(profile, budget, *period, data=data)
    plan = {**trip, "inputs": {"arrival": period[0].isoformat(), "departure": period[1].isoformat(),
                               "people": 1}}
    assert validate_plan(plan, data) == []
    assert trip["cost"]["total_try"] <= budget + 1e-6
    assert all(sum(s["kind"] == "sight" for s in d["stops"]) <= MAX_STOPS_PER_DAY
               for d in trip["days"])


def test_closed_days_respected(ist):
    _, data = ist
    mon = next_weekday(0)
    trip = build_plan((1, 5, 1, 1, 3), 10000, f"{mon}T09:00", f"{mon}T21:00", data=data)
    ids = {s["node_id"] for d in trip["days"] for s in d["stops"]}
    assert "ist13" not in ids          # Dolmabahçe pazartesi kapalı
    assert ids                         # yine de plan boş değil


def test_people_multiplies_fees(ist):
    _, data = ist
    tue = next_weekday(1)
    p1 = build_plan((1, 5, 1, 2, 3), 20000, f"{tue}T09:00", f"{tue}T21:00", data=data)
    p3 = build_plan((1, 5, 1, 2, 3), 20000, f"{tue}T09:00", f"{tue}T21:00", data=data, people=3)
    assert p3["cost"]["sightseeing_try"] == pytest.approx(3 * p1["cost"]["sightseeing_try"])


def test_empty_plan_warning(ist):
    _, data = ist
    d = next_weekday(2)
    trip = build_plan((3, 3, 3, 3, 3), 1000, f"{d}T20:00", f"{d}T23:00", data=data)
    assert all(not x["stops"] for x in trip["days"])
    assert trip["warnings"]


def test_day_windows(ist):
    _, data = ist
    d = next_weekday(3)
    arrival = datetime.combine(d, time(10, 30))
    w = day_windows(arrival, arrival + timedelta(days=1, hours=4, minutes=30), data.settings)
    # varıştan sonra 60 dk, ayrılıştan önce 120 dk (İstanbul ayarı)
    assert w[0][1] == 11 * 60 + 30 and w[1][2] == 13 * 60


# ---------------- A6: bu yeri çıkar ----------------

def test_exclude_node(ist):
    _, data = ist
    d = next_weekday(5)
    args = ((3, 4, 2, 3, 3), 3000, f"{d}T10:00", f"{d}T20:00")
    first = build_plan(*args, data=data)
    removed = next(s["node_id"] for x in first["days"] for s in x["stops"] if s["kind"] == "sight")
    second = build_plan(*args, exclude=[removed], data=data)
    assert removed not in {s["node_id"] for x in second["days"] for s in x["stops"]}


# ---------------- A7: plan kayıtları ----------------

def test_plan_log_csv(fresh_db, tmp_path):
    conn, data = fresh_db
    d = next_weekday(5)
    inputs = {"profile": [3, 4, 2, 3, 3], "budget_try": 2000, "city": "istanbul",
              "arrival": f"{d}T10:30", "departure": f"{d}T19:00", "people": 1}
    trip = build_plan(inputs["profile"], 2000, inputs["arrival"], inputs["departure"], data=data)
    save_plan(conn, inputs, trip, 0.12)
    assert export_csv(conn, tmp_path / "k.csv") == 1
    assert "plan_json" in (tmp_path / "k.csv").read_text(encoding="utf-8-sig").splitlines()[0]
