# Trafik katsayısı: traffic.csv tablosu ve taksi süresine uygulanması
from planner.transport import choose_transport, traffic_factor

TABLE = [
    {"day_type": "weekday", "start_time": "10:00", "end_time": "16:00", "factor": 1.3},
    {"day_type": "weekday", "start_time": "16:00", "end_time": "20:00", "factor": 1.8},
    {"day_type": "friday", "start_time": "16:00", "end_time": "20:00", "factor": 2.0},
    {"day_type": "sunday", "start_time": "10:00", "end_time": "16:00", "factor": 1.2},
]


def test_traffic_factor_by_day_type_and_hour():
    assert traffic_factor(TABLE, 1, 12 * 60) == 1.3        # salı 12:00
    assert traffic_factor(TABLE, 1, 16 * 60) == 1.8        # aralık başı dahil
    assert traffic_factor(TABLE, 4, 18 * 60) == 2.0        # cuma akşamı
    assert traffic_factor(TABLE, 6, 11 * 60) == 1.2        # pazar
    assert traffic_factor(TABLE, 5, 12 * 60) == 1.0        # cumartesi tabloda yok
    assert traffic_factor(None, 4, 18 * 60) == 1.0         # tablo yok


def test_istanbul_table_loaded(ist):
    conn, _ = ist
    rows = conn.execute("SELECT COUNT(*) FROM traffic_factor WHERE city = 'istanbul'").fetchone()[0]
    assert rows == 16
    from data.database import get_traffic
    t = get_traffic(conn, "istanbul")
    # Planlanan her saat (09:00-22:00) için her gün tipinde bir katsayı var
    for wd in range(7):
        for minute in range(9 * 60, 22 * 60, 30):
            assert traffic_factor(t, wd, minute) >= 1.0
    assert traffic_factor(t, 4, 18 * 60) == 2.0


def test_taxi_time_multiplied_but_fare_unchanged():
    a = {"node_id": "a", "zone": "europe"}
    b = {"node_id": "b", "zone": "europe"}
    matrix = {("a", "b", "walk"): {"duration_min": 90, "distance_m": 7000},
              ("a", "b", "car"): {"duration_min": 20, "distance_m": 9000}}
    settings = {"walk_threshold_min": 20, "taxi_base_fare_try": 70, "taxi_per_km_try": 50,
                "taxi_min_fare_try": 0, "taxi_capacity": 4, "transit_fare_try": None}
    calm = choose_transport(a, b, matrix, settings, traffic=TABLE)
    rush = choose_transport(a, b, matrix, settings, at=(4, 18 * 60), traffic=TABLE)
    assert calm["mode"] == rush["mode"] == "taxi"
    assert calm["duration_min"] == 20 and rush["duration_min"] == 40
    assert calm["fee_try"] == rush["fee_try"]             # ücret km'ye göre, süreye göre değil


def test_transit_road_time_gets_half_the_traffic():
    from planner.transport import transit_estimate
    a = {"end_lat": 41.00, "end_lon": 28.97, "zone": "europe"}
    b = {"start_lat": 41.05, "start_lon": 28.97, "zone": "europe"}
    s = {"transit_access_min": 15, "transit_speed_kmh": 20, "transit_cross_extra_min": 5,
         "transit_transfer_km": 6, "transit_fare_try": 46.2, "transit_transfer_fare_try": 34.4}
    calm = transit_estimate(a, b, s)["duration_min"]
    rush = transit_estimate(a, b, s, factor=2.0)["duration_min"]
    road = calm - 15                                   # erişim/bekleme trafikten etkilenmez
    assert rush == round(15 + road * 1.5) or abs(rush - (15 + road * 1.5)) <= 1
    assert rush < 15 + road * 2                        # taksi gibi 2 kat uzamaz
