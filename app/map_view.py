# Günlük harita verisi (pydeck için).
#
# Haritada her durak ziyaret sırasına göre numaralı bir nokta olarak gösterilir; otel ayrı
# renkte işaretlenir ve gün içindeki rota (otel -> duraklar -> otel) çizgiyle bağlanır.
# Noktaya basınca (bilgisayarda üzerine gelince) yerin adı, saati ve türü görünür.
#
# build_day_map() Streamlit'e ve pydeck'e bağlı değildir (test edilebilir); çizim app.py'de.
from __future__ import annotations

from app.formatting import transport_text

COLORS = {
    "sight": [31, 119, 180, 230],     # mavi: gezi yeri
    "meal": [255, 127, 14, 230],      # turuncu: yemek
    "hotel": [214, 39, 40, 240],      # kırmızı: otel
}
KIND_TR = {"sight": "Gezi", "meal": "Yemek", "hotel": "Otel"}
MEAL_TR = {"lunch": "Öğle yemeği", "dinner": "Akşam yemeği"}


def _point(node: dict) -> tuple[float, float]:
    # Tip 2 düğümde (başlangıç != bitiş) başlangıç noktası gösterilir
    return node["start_lon"], node["start_lat"]


def build_day_map(day: dict, nodes_by_id: dict, hotel: dict | None) -> dict | None:
    # Dönüş: {'points': [...], 'path': [[lon, lat], ...], 'center': (lat, lon)} ya da None
    if not day["stops"]:
        return None
    points, path = [], []
    if hotel:
        points.append({"lon": hotel["lon"], "lat": hotel["lat"], "label": "🏨",
                       "name": hotel["name"], "info": "Otel · günün başlangıç ve bitiş noktası",
                       "color": COLORS["hotel"]})
        path.append([hotel["lon"], hotel["lat"]])
    for i, s in enumerate(day["stops"], start=1):
        node = nodes_by_id[s["node_id"]]
        lon, lat = _point(node)
        kind = s.get("kind", "sight")
        title = MEAL_TR.get(s.get("meal"), KIND_TR[kind])
        info = f"{i}. durak · {s['start_time']}–{s['end_time']} · {title}"
        if s.get("category"):
            info += f" ({s['category']})"
        leg = transport_text(s.get("transport"))
        if leg:
            info += f"<br/>Buraya: {leg}"
        if s.get("hint"):
            info += f"<br/>💡 {s['hint']}"
        points.append({"lon": lon, "lat": lat, "label": str(i), "name": s["name"],
                       "info": info, "color": COLORS[kind]})
        path.append([lon, lat])
        if node.get("node_type") == 2:
            # Yürüyüş rotası gibi tip 2 düğümde rota bitiş noktasından devam eder
            path.append([node["end_lon"], node["end_lat"]])
    if hotel and day.get("return_transport"):
        path.append([hotel["lon"], hotel["lat"]])
    lats = [p["lat"] for p in points]
    lons = [p["lon"] for p in points]
    return {"points": points, "path": path,
            "center": ((min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2),
            "span": max(max(lats) - min(lats), max(lons) - min(lons))}


def zoom_for_span(span_deg: float) -> float:
    # Noktaların yayıldığı alana göre yaklaşık yakınlaştırma düzeyi
    for limit, zoom in ((0.01, 15), (0.02, 14), (0.05, 13), (0.1, 12), (0.2, 11), (0.4, 10)):
        if span_deg <= limit:
            return zoom
    return 9
