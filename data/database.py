# A1 — Veritabanı şeması (SQLite).
#
# Kullanım:
#     python -m data.database          # wholiday.db oluşturur (varsa dokunmaz)
#     python -m data.database --reset  # tüm tabloları silip yeniden kurar
#
# Veritabanı yolu WHOLIDAY_DB ortam değişkeniyle değiştirilebilir.
from __future__ import annotations

import argparse
import os
import sqlite3
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = Path(os.environ.get("WHOLIDAY_DB", PROJECT_ROOT / "wholiday.db"))

# datetime.weekday() sırası: 0 = Pazartesi ... 6 = Pazar
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# Tatil DNA'sı kategorileri: doğa, tarih, macera, dinlenme, kalabalık
DNA = ("nature", "history", "adventure", "relaxation", "crowd")

_opening_columns = ",\n    ".join(f"open_{d} TEXT NOT NULL" for d in WEEKDAYS)
_dna_columns = ",\n    ".join(
    f"{k} INTEGER NOT NULL CHECK ({k} BETWEEN 1 AND 5)" for k in DNA
)

# Tablolar:
#   node           gezilecek yerler, deneyimler ve yemek mekânları (A).
#                  zone: ör. İstanbul'da 'europe' / 'asia'; meal: yemek mekânıysa 'lunch',
#                  'dinner' ya da 'both' (o mekânda hangi öğün yenebilir), değilse boş.
#                  Yemek mekânlarında fee_try kişi başı ortalama hesaptır.
#   travel_matrix  düğümler arası süreler (A); asimetrik: kaynağın BİTİŞİNDEN hedefin BAŞLANGICINA
#   city_settings  şehre özgü ayarlar: görünen ad, otel arama metni, taksi tarifesi
#                  (taxi_min_fare_try = kısa mesafe alt sınırı), yürüme eşiği, gün sınırları,
#                  toplu taşıma tahmini (transit_*: ücret, aktarma ücreti, ortalama hız, durağa
#                  yürüme + bekleme süresi, yaka değiştirme ek süresi, aktarma mesafesi, taksiye
#                  göre en fazla kaç dk yavaş olabileceği) ve öğün pencereleri (lunch_*, dinner_*)
#   zone_crossing  bölgeler arası geçiş noktaları (ör. Boğaz köprüleri); yalnızca tahmini süre için
#   traffic_factor gün tipi ve saate göre trafik katsayısı (taksi / otobüs süresi çarpanı)
#   hotel_cache    otel önbelleği (B); search_key = city|check_in|check_out|people|source,
#                  hotel_id = SerpApi property_token, fetched_at = ISO 8601
#   hotel_search   yapılan aramalar (sonuçsuz arama da "çekildi" sayılsın diye ayrı tutulur)
#   review_summary otel yorum özetleri (C5)
#   plan_log       plan kayıtları (A7)
#   price_check    "Son fiyatı kontrol et" kayıtları (C6)
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS node (
    node_id            TEXT PRIMARY KEY,
    name               TEXT NOT NULL,
    city               TEXT NOT NULL,
    zone               TEXT,
    category           TEXT NOT NULL,
    node_type          INTEGER NOT NULL CHECK (node_type IN (1, 2)),
    start_lat          REAL NOT NULL,
    start_lon          REAL NOT NULL,
    end_lat            REAL NOT NULL,
    end_lon            REAL NOT NULL,
    {_opening_columns},
    fee_try            REAL NOT NULL CHECK (fee_try >= 0),
    visit_duration_min INTEGER NOT NULL CHECK (visit_duration_min > 0),
    {_dna_columns},
    google_rating      REAL,
    hint               TEXT,
    meal               TEXT CHECK (meal IN ('lunch', 'dinner', 'both'))
);
CREATE INDEX IF NOT EXISTS ix_node_city ON node (city);

CREATE TABLE IF NOT EXISTS travel_matrix (
    city         TEXT NOT NULL,
    source_id    TEXT NOT NULL,
    target_id    TEXT NOT NULL,
    mode         TEXT NOT NULL CHECK (mode IN ('walk', 'car')),
    duration_min REAL NOT NULL,
    distance_m   REAL NOT NULL,
    method       TEXT NOT NULL CHECK (method IN ('osrm', 'estimated')),
    PRIMARY KEY (source_id, target_id, mode)
);
CREATE INDEX IF NOT EXISTS ix_travel_city ON travel_matrix (city);

CREATE TABLE IF NOT EXISTS city_settings (
    city                 TEXT PRIMARY KEY,
    display_name         TEXT NOT NULL,
    hotel_query          TEXT NOT NULL,
    center_lat           REAL NOT NULL,
    center_lon           REAL NOT NULL,
    taxi_base_fare_try   REAL NOT NULL,
    taxi_per_km_try      REAL NOT NULL,
    taxi_min_fare_try    REAL NOT NULL DEFAULT 0,
    walk_threshold_min   REAL NOT NULL DEFAULT 20,
    walk_speed_kmh       REAL NOT NULL DEFAULT 4.5,
    car_speed_kmh        REAL NOT NULL DEFAULT 25,
    day_start            TEXT NOT NULL DEFAULT '09:00',
    day_end              TEXT NOT NULL DEFAULT '21:00',
    arrival_buffer_min   INTEGER NOT NULL DEFAULT 60,
    departure_buffer_min INTEGER NOT NULL DEFAULT 90,
    taxi_capacity        INTEGER NOT NULL DEFAULT 4,
    transit_fare_try          REAL NOT NULL DEFAULT 0,
    transit_transfer_fare_try REAL NOT NULL DEFAULT 0,
    transit_speed_kmh         REAL NOT NULL DEFAULT 18,
    transit_access_min        REAL NOT NULL DEFAULT 12,
    transit_cross_extra_min   REAL NOT NULL DEFAULT 15,
    transit_transfer_km       REAL NOT NULL DEFAULT 6,
    transit_max_extra_min     REAL NOT NULL DEFAULT 20,
    lunch_start          TEXT NOT NULL DEFAULT '12:00',
    lunch_end            TEXT NOT NULL DEFAULT '14:30',
    dinner_start         TEXT NOT NULL DEFAULT '19:00',
    dinner_end           TEXT NOT NULL DEFAULT '21:30'
);

CREATE TABLE IF NOT EXISTS zone_crossing (
    city        TEXT NOT NULL,
    name        TEXT NOT NULL,
    zone_a      TEXT NOT NULL,
    a_lat       REAL NOT NULL,
    a_lon       REAL NOT NULL,
    zone_b      TEXT NOT NULL,
    b_lat       REAL NOT NULL,
    b_lon       REAL NOT NULL,
    length_m    REAL NOT NULL,
    PRIMARY KEY (city, name)
);

CREATE TABLE IF NOT EXISTS traffic_factor (
    city        TEXT NOT NULL,
    day_type    TEXT NOT NULL CHECK (day_type IN ('weekday', 'friday', 'saturday', 'sunday')),
    start_time  TEXT NOT NULL,
    end_time    TEXT NOT NULL,
    factor      REAL NOT NULL CHECK (factor > 0),
    PRIMARY KEY (city, day_type, start_time)
);

CREATE TABLE IF NOT EXISTS hotel_cache (
    search_key        TEXT NOT NULL,
    hotel_id          TEXT NOT NULL,
    name              TEXT NOT NULL,
    lat               REAL NOT NULL,
    lon               REAL NOT NULL,
    nightly_price_try REAL NOT NULL,
    total_price_try   REAL NOT NULL,
    rating            REAL,
    review_count      INTEGER,
    fetched_at        TEXT NOT NULL,
    PRIMARY KEY (search_key, hotel_id)
);
CREATE TABLE IF NOT EXISTS hotel_search (
    search_key  TEXT PRIMARY KEY,
    fetched_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_summary (
    hotel_id           TEXT PRIMARY KEY,
    summary            TEXT NOT NULL,
    source             TEXT NOT NULL DEFAULT 'Google',
    latest_review_date TEXT,
    review_count       INTEGER NOT NULL DEFAULT 0,
    used_llm           INTEGER NOT NULL DEFAULT 0,
    created_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plan_log (
    plan_id      TEXT PRIMARY KEY,
    created_at   TEXT NOT NULL,
    duration_sec REAL NOT NULL,
    budget_try   REAL,
    total_try    REAL,
    inputs_json  TEXT NOT NULL,
    plan_json    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS price_check (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    hotel_id       TEXT NOT NULL,
    check_in       TEXT NOT NULL,
    check_out      TEXT NOT NULL,
    old_price_try  REAL NOT NULL,
    new_price_try  REAL NOT NULL,
    diff_percent   REAL NOT NULL,
    checked_at     TEXT NOT NULL
);
"""

TABLES = (
    "node", "travel_matrix", "city_settings", "zone_crossing", "traffic_factor", "hotel_cache",
    "hotel_search", "review_summary", "plan_log", "price_check",
)


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    # Streamlit her oturumu ayrı iş parçacığında çalıştırdığı için check_same_thread kapalı
    conn = sqlite3.connect(str(path or DEFAULT_DB), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def create(path: str | Path | None = None, reset: bool = False) -> sqlite3.Connection:
    # Tabloları oluşturur; reset=True ise önce hepsini siler
    conn = connect(path)
    if reset:
        for t in TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {t}")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


# ---- Okuma yardımcıları ----

def get_nodes(conn: sqlite3.Connection, city: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM node WHERE city = ? ORDER BY node_id", (city,))
    return [dict(r) for r in rows]


def get_city_settings(conn: sqlite3.Connection, city: str) -> dict:
    r = conn.execute("SELECT * FROM city_settings WHERE city = ?", (city,)).fetchone()
    if r is None:
        raise LookupError(f"'{city}' için city_settings kaydı yok")
    return dict(r)


def list_cities(conn: sqlite3.Connection) -> list[dict]:
    # Arama ekranındaki açılır liste için: yalnızca düğümü olan şehirler
    rows = conn.execute(
        "SELECT s.city, s.display_name FROM city_settings s "
        "WHERE EXISTS (SELECT 1 FROM node n WHERE n.city = s.city) ORDER BY s.display_name")
    return [dict(r) for r in rows]


def get_crossings(conn: sqlite3.Connection, city: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM zone_crossing WHERE city = ?", (city,))
    return [dict(r) for r in rows]


def get_traffic(conn: sqlite3.Connection, city: str) -> list[dict]:
    rows = conn.execute("SELECT day_type, start_time, end_time, factor FROM traffic_factor "
                        "WHERE city = ? ORDER BY day_type, start_time", (city,))
    return [dict(r) for r in rows]


def get_travel_matrix(conn: sqlite3.Connection, city: str) -> dict:
    # Dönüş: {(source_id, target_id, mode): {'duration_min': ..., 'distance_m': ...}}
    rows = conn.execute(
        "SELECT source_id, target_id, mode, duration_min, distance_m "
        "FROM travel_matrix WHERE city = ?",
        (city,),
    )
    return {
        (r["source_id"], r["target_id"], r["mode"]):
            {"duration_min": r["duration_min"], "distance_m": r["distance_m"]}
        for r in rows
    }


def _main() -> None:
    p = argparse.ArgumentParser(description="Wholiday veritabanını oluşturur")
    p.add_argument("--db", default=None, help="veritabanı dosyası")
    p.add_argument("--reset", action="store_true", help="tabloları silip yeniden kur")
    a = p.parse_args()
    create(a.db, a.reset).close()
    print(f"Veritabanı hazır: {a.db or DEFAULT_DB}")


if __name__ == "__main__":
    _main()
