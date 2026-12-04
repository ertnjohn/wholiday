# B4 — Ulaşım seçimi. Planlayıcının (A5) içinde kullanılır.
#
#     transport_fn(from_point, to_point, people=1) -> {'mode', 'duration_min', 'fee_try'}
#
# Üç yol var: yürüme ('walk'), toplu taşıma ('transit') ve taksi ('taxi').
#   1. Yürüme süresi eşiğin (20 dk) altındaysa yürünür.
#   2. Değilse toplu taşıma seçilir; ancak toplu taşıma taksiden transit_max_extra_min
#      dakikadan (20 dk) fazla yavaşsa taksi seçilir.
#
# Süreler:
#   * Yürüme ve taksi: düğümler arası süre matrisinden (A3). Matriste olmayan noktalar için
#     (ör. otel) aynı tahmin yöntemiyle (kuş uçuşu x 1,3; Boğaz'da köprü/tünel) hesaplanır.
#   * Toplu taşıma: hat verisi olmadığı için TAHMİN edilir:
#       durağa yürüme + bekleme + yol mesafesi / ortalama hız (+ yaka değiştirme ek süresi)
#
# Ücretler:
#   * Taksi araç başınadır: (açılış + km x km ücreti, alt sınırla) x gereken araç sayısı
#   * Toplu taşıma kişi başınadır: (bilet + aktarma sayısı x aktarma ücreti) x kişi sayısı;
#     yaka değiştiriliyorsa ya da yol aktarma mesafesinden uzunsa bir aktarma sayılır.
from __future__ import annotations

import math
from typing import Callable

from data.travel_matrix import DETOUR_FACTOR, estimate, haversine_m

TransportFn = Callable[..., dict]


def taxi_fare(distance_m: float, settings: dict, people: int = 1) -> float:
    one = settings["taxi_base_fare_try"] + distance_m / 1000 * settings["taxi_per_km_try"]
    one = max(one, settings.get("taxi_min_fare_try") or 0)
    cars = math.ceil(people / max(settings.get("taxi_capacity") or 4, 1))
    return round(one * cars, 2)


def _crosses_zone(a: dict, b: dict) -> bool:
    return bool(a.get("zone") and b.get("zone") and a["zone"] != b["zone"])


def transit_estimate(src: dict, dst: dict, settings: dict, people: int = 1) -> dict:
    distance_km = haversine_m(src["end_lat"], src["end_lon"],
                              dst["start_lat"], dst["start_lon"]) * DETOUR_FACTOR / 1000
    cross = _crosses_zone(src, dst)
    minutes = (settings["transit_access_min"]
               + distance_km / settings["transit_speed_kmh"] * 60
               + (settings["transit_cross_extra_min"] if cross else 0))
    transfers = 1 if cross or distance_km > settings["transit_transfer_km"] else 0
    fee = people * (settings["transit_fare_try"] + transfers * settings["transit_transfer_fare_try"])
    return {"mode": "transit", "duration_min": round(minutes), "fee_try": round(fee, 2)}


def _leg(matrix: dict, src: dict, dst: dict, mode: str, settings: dict, crossings) -> dict:
    # Matristen al; yoksa (otel gibi matris dışı nokta) tahmin et
    key = (src["node_id"], dst["node_id"], mode)
    if key in matrix:
        return matrix[key]
    speed = settings["walk_speed_kmh"] if mode == "walk" else settings["car_speed_kmh"]
    minutes, meters = estimate(src, dst, mode, speed, crossings)
    return {"duration_min": minutes, "distance_m": meters}


def choose_transport(src: dict, dst: dict, matrix: dict, settings: dict,
                     crossings=None, people: int = 1) -> dict:
    walk = _leg(matrix, src, dst, "walk", settings, crossings)
    if walk["duration_min"] <= settings["walk_threshold_min"]:
        return {"mode": "walk", "duration_min": round(walk["duration_min"]), "fee_try": 0.0}
    car = _leg(matrix, src, dst, "car", settings, crossings)
    taxi = {"mode": "taxi", "duration_min": round(car["duration_min"]),
            "fee_try": taxi_fare(car["distance_m"], settings, people)}
    if not settings.get("transit_fare_try"):
        return taxi                                   # şehirde toplu taşıma tanımlı değil
    transit = transit_estimate(src, dst, settings, people)
    if transit["duration_min"] - taxi["duration_min"] > settings["transit_max_extra_min"]:
        return taxi
    return transit


def make_transport_fn(matrix: dict, settings: dict, crossings=None) -> TransportFn:
    # Matrisi ve ayarları bir kez yükleyip `f(src, dst, people=1)` döndürür (planlayıcı için)
    return lambda src, dst, people=1: choose_transport(src, dst, matrix, settings, crossings, people)
