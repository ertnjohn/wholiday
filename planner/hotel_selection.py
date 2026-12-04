# B5 (yardımcı) — Rota odaklı otel seçimi (madde 6).
#
# Gezi planı kurulduktan sonra, kalan paraya sığan oteller arasından plandaki
# yerlere ORTALAMA KUŞ UÇUŞU uzaklığı en az olan seçilir. Tip 2 düğümlerde
# (başlangıç != bitiş) iki noktanın ortası kullanılır.
from __future__ import annotations

from data.travel_matrix import haversine_m


def stop_points(trip: dict, nodes_by_id: dict) -> list[tuple[float, float]]:
    # Plandaki her durağın temsil noktası (tip 2 için başlangıç-bitiş ortası)
    points = []
    for day in trip["days"]:
        for s in day["stops"]:
            n = nodes_by_id[s["node_id"]]
            points.append(((n["start_lat"] + n["end_lat"]) / 2, (n["start_lon"] + n["end_lon"]) / 2))
    return points


def average_distance_km(hotel: dict, points: list[tuple[float, float]]) -> float | None:
    if not points:
        return None
    total = sum(haversine_m(hotel["lat"], hotel["lon"], lat, lon) for lat, lon in points)
    return round(total / len(points) / 1000, 3)


def select_hotel(hotels: list[dict], money_left: float,
                 points: list[tuple[float, float]]) -> dict | None:
    # money_left: plan sınırından gezi maliyeti düşüldükten sonra otele kalan para
    affordable = [h for h in hotels if h["total_price_try"] <= money_left + 1e-6]
    if not affordable:
        return None
    if not points:
        # Planda durak yoksa (ör. çok kısa ziyaret) en ucuz otel seçilir
        return min(affordable, key=lambda h: (h["total_price_try"], h["hotel_id"]))
    # Eşit uzaklıkta daha ucuz olan seçilsin
    return min(affordable, key=lambda h: (average_distance_km(h, points),
                                          h["total_price_try"], h["hotel_id"]))
