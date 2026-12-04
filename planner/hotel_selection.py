# B5 (yardımcı) — Rota odaklı otel seçimi (madde 6, bütçeye göre kalite eklendi).
#
# Gezi planı kurulduktan sonra, kalan paraya sığan oteller arasından seçim yapılır:
#   * Para sıkışıksa: plandaki yerlere ORTALAMA KUŞ UÇUŞU uzaklığı en az olan otel.
#   * Para bol kaldıkça: puanı (kalitesi) daha yüksek ama biraz daha uzak bir otel seçilebilir.
#
# "Bolluk" (0..1): en ucuz uygun otel alındığında otele ayrılabilecek paranın ne kadarının
#   boşta kalacağı.  bolluk = 1 - en_ucuz_otel / otele_kalan_para
#   Örnek: otele 20.000 TL kalıyor, en ucuz otel 4.000 TL -> bolluk 0,8 (çok bol)
#          otele 5.000 TL kalıyor, en ucuz otel 4.500 TL -> bolluk 0,1 (sıkışık)
#
# Her otel için puan:
#   puan = QUALITY_WEIGHT x bolluk x kalite
#          - (otelin uzaklığı - en yakın otelin uzaklığı) / DISTANCE_REF_KM
#          - PRICE_WEIGHT x otel fiyatı / otele kalan para
# Ayrıca hiçbir otel en yakın seçenekten MAX_EXTRA_KM x bolluk km'den daha uzak olamaz.
# Bolluk 0'a yakınken kalite etkisizleşir ve eski kural (en yakın otel) geçerli olur.
#
# Kalite (0..1): Google puanından. Az yorumlu otellerin puanı ortalamaya çekilir
# (ör. 3 yorumla 5,0 alan otel, 2.000 yorumla 4,6 alan otelden daha iyi sayılmaz).
# Puanı olmayan ilanlar (çoğu kiralık daire) ortalamanın biraz altında sayılır.
from __future__ import annotations

from data.travel_matrix import haversine_m

QUALITY_WEIGHT = 3.0     # en kötüden en iyi kaliteye geçiş, bütçe çok bolken ~3 km'ye değer
DISTANCE_REF_KM = 1.0    # ortalama uzaklıktaki her 1 km'lik artış 1 puan düşürür
PRICE_WEIGHT = 0.3       # otele kalan paranın tamamını harcamak 0,3 puan düşürür
MAX_EXTRA_KM = 3.0       # en yakın otelden en fazla bu kadar uzak (bolluk 1 iken)
PRIOR_RATING = 3.8       # az yorumlu otellerin puanının çekildiği ortalama
PRIOR_COUNT = 20         # bu kadar yoruma kadar ortalamaya çekme etkisi belirgin
UNKNOWN_RATING = 3.5     # puanı hiç olmayan ilan
RATING_FLOOR, RATING_TOP = 3.0, 5.0   # kalite bu aralıkta 0..1'e ölçeklenir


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


def hotel_quality(hotel: dict) -> float:
    q = (adjusted_rating(hotel) - RATING_FLOOR) / (RATING_TOP - RATING_FLOOR)
    return max(0.0, min(1.0, q))


def choose_hotel(hotels: list[dict], money_left: float,
                 points: list[tuple[float, float]]) -> tuple[dict | None, dict]:
    # money_left: plan sınırından gezi maliyeti düşüldükten sonra otele kalan para.
    # Dönüş: (seçilen otel, açıklama)  açıklama ekranda neden bu otelin seçildiğini anlatır.
    affordable = [h for h in hotels if h["total_price_try"] <= money_left + 1e-6]
    if not affordable:
        return None, {}
    cheapest = min(h["total_price_try"] for h in affordable)
    richness = max(0.0, min(1.0, 1 - cheapest / money_left)) if money_left > 0 else 0.0
    dist = {h["hotel_id"]: (average_distance_km(h, points) or 0.0) for h in affordable}
    nearest = min(dist.values())
    allowed = MAX_EXTRA_KM * richness

    def score(h):
        extra = dist[h["hotel_id"]] - nearest
        return (QUALITY_WEIGHT * richness * hotel_quality(h)
                - extra / DISTANCE_REF_KM
                - PRICE_WEIGHT * h["total_price_try"] / money_left)

    candidates = [h for h in affordable if dist[h["hotel_id"]] - nearest <= allowed + 1e-9]
    best = max(candidates, key=lambda h: (round(score(h), 9), -h["total_price_try"], h["hotel_id"]))
    extra = round(dist[best["hotel_id"]] - nearest, 2)
    info = {
        "reason": "quality" if extra > 0.05 else "nearest",
        "richness": round(richness, 2),
        "extra_km": extra,
        "adjusted_rating": round(adjusted_rating(best), 2),
        "candidates": len(affordable),
    }
    return best, info


def select_hotel(hotels: list[dict], money_left: float,
                 points: list[tuple[float, float]]) -> dict | None:
    # Yalnızca oteli döndüren kısa yol
    return choose_hotel(hotels, money_left, points)[0]
