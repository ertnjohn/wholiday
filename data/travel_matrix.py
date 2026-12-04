# A3 — Süre matrisleri.
#
# Her düğüm çifti için yürüme ve araç (taksi) süresi + mesafesi hesaplanıp
# travel_matrix tablosuna yazılır. Bir kez çalıştırılır; düğümler değişince tekrar.
#
# Kural: süre, KAYNAĞIN BİTİŞ noktasından HEDEFİN BAŞLANGIÇ noktasına ölçülür.
# Bu yüzden tablo asimetriktir (A->B != B->A).
#
# Kullanım:
#     python -m data.travel_matrix --city istanbul            # OSRM ile (internet gerekir)
#     python -m data.travel_matrix --city istanbul --offline  # sadece tahmin
#
# OSRM erişilemezse ya da bir çift için sonuç dönmezse o çift için TAHMİN kullanılır:
#   * Aynı bölgede: mesafe = kuş uçuşu x DETOUR_FACTOR, süre = mesafe / hız
#   * Farklı bölgede (ör. İstanbul'da Avrupa -> Asya): araç en kısa geçiş noktasından
#     (köprü/tünel) geçer; yürüme mümkün sayılmaz (çok büyük süre yazılır, planlayıcı taksi seçer)
# Tahmini satırlar method='estimated' olarak işaretlenir.
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import time
import urllib.error
import urllib.request

import config
from data.database import create, get_city_settings, get_crossings, get_nodes

# Herkese açık OSRM sunucuları (deneme amaçlı; yoğun kullanımda kendi sunucunuzu kurun)
OSRM_URL = {
    "car": os.environ.get("OSRM_CAR_URL", "https://router.project-osrm.org/table/v1/driving"),
    "walk": os.environ.get("OSRM_WALK_URL", "https://routing.openstreetmap.de/routed-foot/table/v1/driving"),
}
CHUNK = 25                 # istek başına en fazla 25 kaynak x 25 hedef (50 koordinat)
REQUEST_DELAY_SEC = 1.0    # herkese açık sunucuya nezaket beklemesi
DETOUR_FACTOR = 1.3        # yol mesafesi ~ kuş uçuşu x 1.3
NO_WALK_MIN = 9999.0       # yürünemeyen çiftler için süre (eşiğin çok üstünde)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    # İki koordinat arasındaki kuş uçuşu mesafe (metre)
    r = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _road_distance_m(src_lat, src_lon, src_zone, tgt_lat, tgt_lon, tgt_zone, crossings) -> float | None:
    # Araçla yol mesafesi tahmini. Farklı bölgelerdeyse en kısa geçiş noktası kullanılır.
    if not src_zone or not tgt_zone or src_zone == tgt_zone or not crossings:
        return haversine_m(src_lat, src_lon, tgt_lat, tgt_lon) * DETOUR_FACTOR
    best = None
    for c in crossings:
        for (za, alat, alon), (zb, blat, blon) in (
            ((c["zone_a"], c["a_lat"], c["a_lon"]), (c["zone_b"], c["b_lat"], c["b_lon"])),
            ((c["zone_b"], c["b_lat"], c["b_lon"]), (c["zone_a"], c["a_lat"], c["a_lon"])),
        ):
            if za != src_zone or zb != tgt_zone:
                continue
            d = (haversine_m(src_lat, src_lon, alat, alon) * DETOUR_FACTOR + c["length_m"]
                 + haversine_m(blat, blon, tgt_lat, tgt_lon) * DETOUR_FACTOR)
            best = d if best is None else min(best, d)
    return best


def estimate(source: dict, target: dict, mode: str, speed_kmh: float,
             crossings: list[dict] | None = None) -> tuple[float, float]:
    # (duration_min, distance_m) — kaynağın bitişinden hedefin başlangıcına
    s_zone, t_zone = source.get("zone"), target.get("zone")
    if mode == "walk" and s_zone and t_zone and s_zone != t_zone and crossings:
        # Boğaz gibi bir engel varsa yürüyerek geçilemez kabul edilir
        straight = haversine_m(source["end_lat"], source["end_lon"],
                               target["start_lat"], target["start_lon"])
        return NO_WALK_MIN, straight * DETOUR_FACTOR
    m = _road_distance_m(source["end_lat"], source["end_lon"], s_zone,
                         target["start_lat"], target["start_lon"], t_zone, crossings)
    if m is None:   # uygun geçiş noktası tanımlanmamış
        m = haversine_m(source["end_lat"], source["end_lon"],
                        target["start_lat"], target["start_lon"]) * DETOUR_FACTOR
    return m / (speed_kmh * 1000 / 60), m


def _osrm_table(url: str, source_coords, target_coords, timeout=30):
    # OSRM table isteği. (süre_sn matrisi, mesafe_m matrisi) döndürür.
    coords = source_coords + target_coords
    path = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in coords)   # OSRM: boylam,enlem
    n = len(source_coords)
    query = (f"sources={';'.join(map(str, range(n)))}"
             f"&destinations={';'.join(map(str, range(n, len(coords))))}"
             f"&annotations=duration,distance")
    with urllib.request.urlopen(f"{url}/{path}?{query}", timeout=timeout,
                                context=config.ssl_context()) as resp:
        payload = json.load(resp)
    if payload.get("code") != "Ok":
        raise RuntimeError(f"OSRM hatası: {payload.get('code')} {payload.get('message', '')}")
    return payload["durations"], payload["distances"]


def _osrm_mode(nodes: list[dict], url: str) -> dict:
    # Bir mod için tüm çiftleri OSRM'den parça parça çeker. {(i, j): (sn, m)}
    result = {}
    ends = [(n["end_lat"], n["end_lon"]) for n in nodes]
    starts = [(n["start_lat"], n["start_lon"]) for n in nodes]
    count = len(nodes)
    for i0 in range(0, count, CHUNK):
        for j0 in range(0, count, CHUNK):
            durations, distances = _osrm_table(url, ends[i0:i0 + CHUNK], starts[j0:j0 + CHUNK])
            for a, row in enumerate(durations):
                for b, sec in enumerate(row):
                    m = distances[a][b]
                    if sec is not None and m is not None:
                        result[(i0 + a, j0 + b)] = (sec, m)
            time.sleep(REQUEST_DELAY_SEC)
    return result


def compute(conn: sqlite3.Connection, city: str, offline: bool = False) -> dict:
    # Matrisleri hesaplayıp yazar. Mod başına kaç çiftin OSRM / tahmin olduğunu döndürür.
    nodes = get_nodes(conn, city)
    if len(nodes) < 2:
        raise ValueError(f"'{city}' için en az 2 düğüm gerekli")
    settings = get_city_settings(conn, city)
    crossings = get_crossings(conn, city)
    speeds = {"walk": settings["walk_speed_kmh"], "car": settings["car_speed_kmh"]}

    rows, summary = [], {}
    for mode in ("walk", "car"):
        osrm = {}
        if not offline:
            try:
                osrm = _osrm_mode(nodes, OSRM_URL[mode])
            except (urllib.error.URLError, OSError, RuntimeError, ValueError) as ex:
                print(f"[{mode}] OSRM kullanılamadı ({ex}); tahmin kullanılacak.")
        counts = {"osrm": 0, "estimated": 0}
        for i, src in enumerate(nodes):
            for j, tgt in enumerate(nodes):
                if i == j:
                    continue
                if (i, j) in osrm:
                    sec, m = osrm[(i, j)]
                    duration_min, method = sec / 60, "osrm"
                else:
                    duration_min, m = estimate(src, tgt, mode, speeds[mode], crossings)
                    method = "estimated"
                counts[method] += 1
                rows.append((city, src["node_id"], tgt["node_id"], mode,
                             round(duration_min, 2), round(m, 1), method))
        summary[mode] = counts

    with conn:
        conn.execute("DELETE FROM travel_matrix WHERE city = ?", (city,))
        conn.executemany("INSERT INTO travel_matrix VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    return summary


MATRIX_COLUMNS = ("source_id", "target_id", "mode", "duration_min", "distance_m", "method")


def export_csv(conn: sqlite3.Connection, city: str, path) -> int:
    # Hesaplanan matrisi CSV'ye yazar (depoya konup her kurulumda yeniden hesaplanmasın diye)
    import csv
    rows = conn.execute(
        f"SELECT {', '.join(MATRIX_COLUMNS)} FROM travel_matrix WHERE city = ? "
        "ORDER BY source_id, target_id, mode", (city,)).fetchall()
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(MATRIX_COLUMNS)
        w.writerows(tuple(r) for r in rows)
    return len(rows)


def import_csv(conn: sqlite3.Connection, city: str, path) -> bool:
    # CSV'deki matris bu şehrin TÜM düğüm çiftlerini kapsıyorsa yükler ve True döner;
    # düğümler değişmişse (eksik çift varsa) False döner, matris yeniden hesaplanmalıdır
    import csv
    ids = [n["node_id"] for n in get_nodes(conn, city)]
    needed = {(a, b, m) for a in ids for b in ids if a != b for m in ("walk", "car")}
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f) if (r["source_id"], r["target_id"], r["mode"]) in needed]
    if {(r["source_id"], r["target_id"], r["mode"]) for r in rows} != needed:
        return False
    with conn:
        conn.execute("DELETE FROM travel_matrix WHERE city = ?", (city,))
        conn.executemany(
            "INSERT INTO travel_matrix VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(city, r["source_id"], r["target_id"], r["mode"], float(r["duration_min"]),
              float(r["distance_m"]), r["method"]) for r in rows])
    return True


def _main() -> None:
    p = argparse.ArgumentParser(description="Düğümler arası süre matrislerini hesaplar")
    p.add_argument("--city", required=True)
    p.add_argument("--db", default=None)
    p.add_argument("--offline", action="store_true", help="OSRM'ye gitme, sadece tahmin")
    a = p.parse_args()
    conn = create(a.db)
    summary = compute(conn, a.city.lower(), a.offline)
    for mode, c in summary.items():
        print(f"{mode}: {c['osrm']} çift OSRM, {c['estimated']} çift tahmini")


if __name__ == "__main__":
    _main()
