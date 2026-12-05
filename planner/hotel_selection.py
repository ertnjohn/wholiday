# B5 (yardımcı) — Rota odaklı otel seçimi (madde 6) + bütçeye göre otel sınıfı.
#
# 1. Fiyat grupları: şehrin otel listesi (6 ilçe araması, ~100–120 otel) toplam fiyata göre
#    ucuzdan pahalıya sıralanıp HOTEL_PRICE_GROUPS (5) eşit gruba bölünür:
#        1 Ekonomik · 2 Uygun · 3 Orta · 4 Konforlu · 5 Lüks
#    Gruplar her aramada canlı listeden çıkar; bu yüzden tarih, sezon ve enflasyonla
#    kendiliğinden güncel kalır (sabit TL aralıkları kullanılmaz).
#
# 2. Grup seçimi: OTEL PAYINA göre. Otel payı, gezi planı kurulmadan önce kullanıcının
#    önceliğine göre ayrılır (create_plan.hotel_budget: plan sınırı x %25 / %45 / %65).
#    Ortanca fiyatı otel payını geçmeyen EN ÜST grup seçilir; hiçbiri uymuyorsa en ucuz grup.
#    Örnek (2 gece): grup ortancaları 2.500 / 3.800 / 5.000 / 6.800 / 12.000 TL
#        otel payı 7.650 TL -> 4 (Konforlu)      otel payı 2.300 TL -> 1 (Ekonomik)
#
# 3. Grup içinde seçim: fiyatı otele kalan paraya (plan sınırı - gezi maliyeti) sığanlar aday
#    olur. Plandaki yerlere ORTALAMA KUŞ UÇUŞU uzaklığı en az olan otel bulunur; ondan en fazla
#    HOTEL_NEAR_SLACK_KM (0,5 km) uzak olanlar arasında Google puanı (yorum sayısına göre
#    düzeltilmiş) en yüksek olan seçilir. Tip 2 düğümlerde başlangıç-bitiş ortası kullanılır.
#
# Az yorumlu otellerin puanı ortalamaya çekilir (ör. 3 yorumla 5,0 alan otel, 2.000 yorumla
# 4,6 alan otelden daha iyi sayılmaz). Puanı olmayan ilanlar ortalamanın biraz altında sayılır.
from __future__ import annotations

import config
from data.travel_matrix import haversine_m

GROUP_NAMES_5 = ("Ekonomik", "Uygun", "Orta", "Konforlu", "Lüks")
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


def group_name(index: int, count: int) -> str:
    # index 0'dan başlar
    if count == len(GROUP_NAMES_5):
        return GROUP_NAMES_5[index]
    return f"{index + 1}. fiyat grubu"


def price_groups(hotels: list[dict], count: int | None = None) -> list[list[dict]]:
    # Toplam fiyata göre ucuzdan pahalıya eşit (±1) gruplar. Otel sayısı grup sayısından azsa
    # her otel kendi grubudur.
    count = count or config.HOTEL_PRICE_GROUPS
    ordered = sorted(hotels, key=lambda h: (h["total_price_try"], h["hotel_id"]))
    n = max(1, min(count, len(ordered)))
    size = len(ordered)
    return [ordered[i * size // n:(i + 1) * size // n] for i in range(n)]


def median_price(group: list[dict]) -> float:
    prices = sorted(h["total_price_try"] for h in group)
    mid = len(prices) // 2
    return prices[mid] if len(prices) % 2 else (prices[mid - 1] + prices[mid]) / 2


def pick_group(groups: list[list[dict]], hotel_budget: float) -> int:
    # Ortanca fiyatı otel payını geçmeyen en üst grubun sırası; yoksa 0 (en ucuz)
    target = hotel_budget
    chosen = 0
    for i, g in enumerate(groups):
        if g and median_price(g) <= target + 1e-6:
            chosen = i
    return chosen


def choose_hotel(hotels: list[dict], money_left: float, points: list[tuple[float, float]],
                 hotel_budget: float | None = None) -> tuple[dict | None, dict]:
    # money_left  : plan sınırından gezi maliyeti düşüldükten sonra otele kalan para (üst sınır).
    # hotel_budget: otel payı; sınıfı (grubu) belirler. Verilmezse money_left kullanılır.
    # Dönüş: (seçilen otel, açıklama)  açıklama ekranda neden bu otelin seçildiğini anlatır.
    if not any(h["total_price_try"] <= money_left + 1e-6 for h in hotels):
        return None, {}
    if hotel_budget is None:
        hotel_budget = money_left
    groups = price_groups(hotels)
    g = pick_group(groups, min(hotel_budget, money_left))
    candidates = [h for h in groups[g] if h["total_price_try"] <= money_left + 1e-6]
    # Seçilen grupta sığan otel yoksa (yalnızca en ucuz grupta olabilir) bir alt gruba inilir
    while not candidates and g > 0:
        g -= 1
        candidates = [h for h in groups[g] if h["total_price_try"] <= money_left + 1e-6]

    if points:
        dist = {h["hotel_id"]: average_distance_km(h, points) for h in candidates}
        nearest = min(dist.values())
        near = [h for h in candidates
                if dist[h["hotel_id"]] - nearest <= config.HOTEL_NEAR_SLACK_KM + 1e-9]
        best = max(near, key=lambda h: (round(adjusted_rating(h), 6), -dist[h["hotel_id"]],
                                        -h["total_price_try"], h["hotel_id"]))
        extra = round(dist[best["hotel_id"]] - nearest, 2)
    else:
        # Planda durak yoksa (ör. çok kısa ziyaret) gruptaki en ucuz otel seçilir
        best = min(candidates, key=lambda h: (h["total_price_try"], h["hotel_id"]))
        extra = 0.0

    info = {
        "reason": "rating" if extra > 0.05 else "nearest",
        "group": g + 1,
        "group_count": len(groups),
        "group_name": group_name(g, len(groups)),
        "group_median_try": round(median_price(groups[g]), 2),
        "hotel_budget_try": round(hotel_budget, 2),
        "extra_km": extra,
        "adjusted_rating": round(adjusted_rating(best), 2),
        "candidates": len(candidates),
        "hotel_count": len(hotels),
    }
    return best, info


def select_hotel(hotels: list[dict], money_left: float,
                 points: list[tuple[float, float]]) -> dict | None:
    # Yalnızca oteli döndüren kısa yol
    return choose_hotel(hotels, money_left, points)[0]
