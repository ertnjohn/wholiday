# B5 (yardımcı) — Rota odaklı otel seçimi (madde 6) + bütçeye göre otel sınıfı.
#
# 1. Sınıflar SABİT GECELİK FİYAT BANTLARIYLA belirlenir (config.HOTEL_PRICE_BANDS):
#        Ekonomik < 2.000 TL · Orta 2.000–3.000 · Konforlu 3.000–5.000 · Lüks 5.000–10.000 ·
#        Üst lüks 10.000–20.000 · Saray ≥ 20.000 TL
#    Bant sınırları gerçek SerpApi fiyatlarının dağılımına göre seçildi (Aralık 2026; ilçe
#    aramalarından 164 otel ve 5 yıldızlı aramadan 18 otel; ayrıntı config.py'de).
#    Gecelik fiyat kullanılır; tatil kaç gece olursa olsun sınıf değişmez.
#    Fiyatlar değiştikçe (sezon, enflasyon) sınırlar config.py'de güncellenmelidir.
#
# 2. Sınıf seçimi: otele kalan paraya (money_left) en az bir otelin sığdığı EN ÜST bant seçilir.
#    Kullanıcı bütçesinin yettiği en iyi sınıfta kalır (%15 güvenlik payı zaten ayrı).
#
# 3. Bant içinde seçim: fiyatı money_left'e sığan oteller arasından plandaki yerlere ORTALAMA
#    KUŞ UÇUŞU uzaklığı en az olan seçilir (tip 2 düğümlerde başlangıç-bitiş ortası).
#    Ortalama uzaklığı HOTEL_MAX_AVG_KM'yi (10 km) aşan oteller (ör. havalimanı yanındaki otel)
#    aday sayılmaz; bantta uygun otel kalmazsa bir alt banda inilir. Hiçbir bantta yoksa uzaklık
#    sınırı aranmadan en yakın otel seçilir.
from __future__ import annotations

import config
from data.travel_matrix import haversine_m

PRIOR_RATING = 3.8       # az yorumlu otellerin puanının çekildiği ortalama
PRIOR_COUNT = 20         # bu kadar yoruma kadar ortalamaya çekme etkisi belirgin
UNKNOWN_RATING = 3.5     # puanı hiç olmayan ilan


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


def adjusted_rating(hotel: dict) -> float:
    # Yorum sayısına göre ortalamaya çekilmiş puan
    rating, count = hotel.get("rating"), hotel.get("review_count") or 0
    if not isinstance(rating, (int, float)):
        return UNKNOWN_RATING
    return (rating * count + PRIOR_RATING * PRIOR_COUNT) / (count + PRIOR_COUNT)


def nightly_price(hotel: dict) -> float:
    return hotel.get("nightly_price_try") or hotel["total_price_try"]


def band_index(hotel: dict, bands=None) -> int:
    # Otelin gecelik fiyatına göre bant sırası (0 = en ucuz)
    bands = bands or config.HOTEL_PRICE_BANDS
    price = nightly_price(hotel)
    return max(i for i, (_, low) in enumerate(bands) if price >= low)


def band_label(index: int, bands=None) -> str:
    # Ör. "gecelik 3.000–5.000 TL", "gecelik 5.000 TL ve üstü"
    bands = bands or config.HOTEL_PRICE_BANDS
    fmt = lambda x: f"{x:,.0f}".replace(",", ".")
    low = bands[index][1]
    if index + 1 < len(bands):
        high = bands[index + 1][1]
        return f"gecelik {fmt(high)} TL altı" if low == 0 else f"gecelik {fmt(low)}–{fmt(high)} TL"
    return f"gecelik {fmt(low)} TL ve üstü"


def price_groups(hotels: list[dict], bands=None) -> list[list[dict]]:
    # Otelleri sabit fiyat bantlarına dağıtır (boş bant olabilir)
    bands = bands or config.HOTEL_PRICE_BANDS
    groups = [[] for _ in bands]
    for h in hotels:
        groups[band_index(h, bands)].append(h)
    return groups


def choose_hotel(hotels: list[dict], money_left: float,
                 points: list[tuple[float, float]]) -> tuple[dict | None, dict]:
    # money_left: plan sınırından gezi maliyeti düşüldükten sonra otele kalan para.
    # Dönüş: (seçilen otel, açıklama)  açıklama ekranda neden bu otelin seçildiğini anlatır.
    bands = config.HOTEL_PRICE_BANDS
    affordable = [h for h in hotels if h["total_price_try"] <= money_left + 1e-6]
    if not affordable:
        return None, {}
    groups = price_groups(affordable, bands)
    dist = {h["hotel_id"]: average_distance_km(h, points) for h in affordable} if points else {}

    def ok(h):
        return not points or dist[h["hotel_id"]] <= config.HOTEL_MAX_AVG_KM + 1e-9

    g = next((i for i in range(len(groups) - 1, -1, -1) if any(ok(h) for h in groups[i])), None)
    if g is None:                       # her otel çok uzak: sınır aranmadan en üst bant
        g = max(i for i, grp in enumerate(groups) if grp)
        candidates = groups[g]
    else:
        candidates = [h for h in groups[g] if ok(h)]
    if points:
        best = min(candidates, key=lambda h: (dist[h["hotel_id"]], -adjusted_rating(h),
                                              h["total_price_try"], h["hotel_id"]))
    else:
        # Planda durak yoksa (ör. çok kısa ziyaret) banttaki en yüksek puanlı otel
        best = max(candidates, key=lambda h: (round(adjusted_rating(h), 6),
                                              -h["total_price_try"], h["hotel_id"]))
    info = {
        "reason": "nearest",
        "group": g + 1,
        "group_count": len(bands),
        "group_name": bands[g][0],
        "group_range": band_label(g, bands),
        "avg_km": dist.get(best["hotel_id"]),
        "extra_km": 0.0,
        "adjusted_rating": round(adjusted_rating(best), 2),
        "candidates": len(candidates),
        "hotel_count": len(hotels),
    }
    return best, info
