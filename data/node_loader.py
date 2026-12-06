# A2 — Düğüm tablosu yükleyici.
#
# Google Sheets'ten CSV olarak indirilen düğüm tablosunu kontrol eder ve
# veritabanına yükler. CSV'deki her şehrin eski düğümleri silinip yenileri
# yazılır; yani CSV değişince komutu tekrar çalıştırmak yeterli.
#
# Kullanım:
#     python -m data.node_loader data/istanbul/nodes.csv
#     python -m data.node_loader nodes.csv --settings city_settings.csv --crossings crossings.csv
#     python -m data.node_loader nodes.csv --strict   # tek hata varsa hiçbir şey yükleme
#
# Bir şehri baştan kurmak için tek komut: python -m data.setup_city istanbul
#
# Yemek mekânları: meal sütununa 'lunch', 'dinner' ya da 'both' yazılır; fee_try kişi başı
# ortalama hesaptır. Planlayıcı her güne öğle ve akşam yemeği durağı ekler.
#
# Açılış saati biçimi (her gün için ayrı sütun: open_mon ... open_sun):
#     "09:00-17:00"  açık aralık
#     "closed"       o gün kapalı ("kapali" / "kapalı" da kabul edilir)
#     "00:00-24:00"  her saat açık (park, manzara noktası vb.)
from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from pathlib import Path

from data.database import DNA, WEEKDAYS, create

REQUIRED_COLUMNS = (
    ["node_id", "name", "city", "category", "node_type",
     "start_lat", "start_lon", "end_lat", "end_lon"]
    + [f"open_{d}" for d in WEEKDAYS]
    + ["fee_try", "visit_duration_min"]
    + list(DNA)
    + ["google_rating", "hint"]
)
# Zorunlu olmayan sütunlar (yoksa boş kabul edilir)
OPTIONAL_COLUMNS = ("zone", "meal")
MEAL_VALUES = {"lunch", "dinner", "both"}
CLOSED = {"closed", "kapali", "kapalı", "-", "x"}


def parse_time(text: str) -> int:
    # '09:30' -> 570 (gece yarısından itibaren dakika). '24:00' kabul edilir.
    h, m = text.strip().split(":")
    h, m = int(h), int(m)
    if not (0 <= h <= 24 and 0 <= m < 60) or (h == 24 and m != 0):
        raise ValueError(text)
    return h * 60 + m


def parse_time_range(text: str) -> tuple[int, int] | None:
    # '09:00-17:00' -> (540, 1020); 'closed' -> None. Hatalıysa ValueError.
    t = (text or "").strip().lower()
    if t in CLOSED:
        return None
    if "-" not in t:
        raise ValueError(f"'{text}' saat aralığı değil (ör. 09:00-17:00 ya da closed)")
    start, end = t.split("-", 1)
    a, b = parse_time(start), parse_time(end)
    if a >= b:
        raise ValueError(f"'{text}': açılış kapanıştan önce olmalı")
    return a, b


def _number(value: str, name: str, errors: list[str], optional=False) -> float | None:
    # Virgüllü ondalıkları da (Sheets Türkçe ayarı) kabul eder
    value = (value or "").strip().replace(",", ".")
    if value == "":
        if not optional:
            errors.append(f"{name} boş")
        return None
    try:
        return float(value)
    except ValueError:
        errors.append(f"{name} sayı değil: '{value}'")
        return None


def validate_row(row: dict) -> tuple[dict | None, list[str]]:
    # Bir CSV satırını kontrol eder. (temiz_kayıt, hata_listesi) döndürür.
    e: list[str] = []
    rec: dict = {}

    for field in ("node_id", "name", "city", "category"):
        v = (row.get(field) or "").strip()
        if not v:
            e.append(f"{field} boş")
        rec[field] = v
    rec["city"] = rec["city"].lower()
    rec["zone"] = (row.get("zone") or "").strip().lower() or None

    nt = (row.get("node_type") or "").strip()
    if nt not in ("1", "2"):
        e.append(f"node_type 1 ya da 2 olmalı: '{nt}'")
    rec["node_type"] = int(nt) if nt in ("1", "2") else None

    slat = _number(row.get("start_lat"), "start_lat", e)
    slon = _number(row.get("start_lon"), "start_lon", e)
    elat = _number(row.get("end_lat"), "end_lat", e, optional=True)
    elon = _number(row.get("end_lon"), "end_lon", e, optional=True)
    # Tip 1: bitiş = başlangıç (bitiş boş bırakılabilir)
    if rec["node_type"] == 1 and elat is None and elon is None:
        elat, elon = slat, slon
    if rec["node_type"] == 2 and (elat is None or elon is None):
        e.append("tip 2 düğümde bitiş koordinatı zorunlu")
    for name, v, limit in (("start_lat", slat, 90), ("end_lat", elat, 90),
                           ("start_lon", slon, 180), ("end_lon", elon, 180)):
        if v is not None and not -limit <= v <= limit:
            e.append(f"{name} geçersiz: {v}")
    if slat == 0 and slon == 0:
        e.append("koordinat 0,0 (boş bırakılmış olabilir)")
    rec.update(start_lat=slat, start_lon=slon, end_lat=elat, end_lon=elon)

    open_days = 0
    for d in WEEKDAYS:
        field = f"open_{d}"
        v = (row.get(field) or "").strip()
        if not v:
            e.append(f"{field} boş (kapalıysa 'closed' yazın)")
            continue
        try:
            if parse_time_range(v) is not None:
                open_days += 1
            rec[field] = "closed" if v.lower() in CLOSED else v.replace(" ", "")
        except ValueError as ex:
            e.append(f"{field}: {ex}")
    if open_days == 0 and not any(x.startswith("open_") for x in e):
        e.append("düğüm haftanın hiçbir günü açık değil")

    fee = _number(row.get("fee_try"), "fee_try", e)
    if fee is not None and fee < 0:
        e.append("fee_try negatif")
    rec["fee_try"] = fee

    dur = _number(row.get("visit_duration_min"), "visit_duration_min", e)
    if dur is not None and dur <= 0:
        e.append("visit_duration_min 0'dan büyük olmalı")
    rec["visit_duration_min"] = int(dur) if dur else None

    for cat in DNA:
        v = (row.get(cat) or "").strip()
        if v not in {"1", "2", "3", "4", "5"}:
            e.append(f"{cat} 1–5 arası tam sayı olmalı: '{v}'")
            rec[cat] = None
        else:
            rec[cat] = int(v)

    gr = _number(row.get("google_rating"), "google_rating", e, optional=True)
    if gr is not None and not 0 <= gr <= 5:
        e.append(f"google_rating 0–5 arası olmalı: {gr}")
    rec["google_rating"] = gr
    rec["hint"] = (row.get("hint") or "").strip() or None
    meal = (row.get("meal") or "").strip().lower() or None
    if meal is not None and meal not in MEAL_VALUES:
        e.append(f"meal 'lunch', 'dinner', 'both' ya da boş olmalı: '{meal}'")
    rec["meal"] = meal

    return (None if e else rec), e


def read_csv(path: str | Path) -> tuple[list[dict], list[str]]:
    # CSV'yi okur ve doğrular. (geçerli_kayıtlar, hata_mesajları) döndürür.
    # utf-8-sig: Sheets dosyanın başına BOM ekleyebilir
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            return [], [f"CSV'de eksik sütunlar: {', '.join(missing)}"]
        records, errors, seen = [], [], set()
        for line_no, row in enumerate(reader, start=2):      # 1. satır başlık
            if not any((v or "").strip() for v in row.values()):
                continue                                     # boş satır
            rec, e = validate_row(row)
            nid = (row.get("node_id") or "").strip()
            if nid and nid in seen:
                e.append(f"node_id tekrar ediyor: '{nid}'")
                rec = None
            seen.add(nid)
            if e:
                errors.append(f"Satır {line_no} ({nid or '?'}): " + "; ".join(e))
            else:
                records.append(rec)
    return records, errors


def load_nodes(conn: sqlite3.Connection, records: list[dict]) -> dict[str, int]:
    # Kayıtları yazar; CSV'deki şehirlerin eski düğümlerini önce siler
    cities = sorted({r["city"] for r in records})
    with conn:
        for c in cities:
            conn.execute("DELETE FROM node WHERE city = ?", (c,))
        columns = list(records[0].keys()) if records else []
        if columns:
            conn.executemany(
                f"INSERT INTO node ({', '.join(columns)}) "
                f"VALUES ({', '.join(':' + c for c in columns)})",
                records,
            )
    return {c: sum(1 for r in records if r["city"] == c) for c in cities}


def _load_simple_csv(conn: sqlite3.Connection, path: str | Path, table: str) -> int:
    # Sütun adları tabloyla aynı olan küçük CSV'leri yükler/günceller.
    # Yorum satırları (# ile başlayan) atlanır.
    with open(path, newline="", encoding="utf-8-sig") as f:
        lines = [ln for ln in f if not ln.lstrip().startswith("#")]
    rows = [{k: (v.strip() if v else v) for k, v in r.items() if v not in (None, "")}
            for r in csv.DictReader(lines)]
    with conn:
        for r in rows:
            r["city"] = r["city"].lower()
            cols = list(r.keys())
            conn.execute(
                f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) "
                f"VALUES ({', '.join(':' + c for c in cols)})", r)
    return len(rows)


def load_city_settings(conn: sqlite3.Connection, path: str | Path) -> int:
    return _load_simple_csv(conn, path, "city_settings")


def load_crossings(conn: sqlite3.Connection, path: str | Path) -> int:
    # Bir şehrin geçiş noktalarını tamamen yeniler
    with open(path, newline="", encoding="utf-8-sig") as f:
        lines = [ln for ln in f if not ln.lstrip().startswith("#")]
    cities = {r["city"].strip().lower() for r in csv.DictReader(lines) if r.get("city")}
    with conn:
        for c in cities:
            conn.execute("DELETE FROM zone_crossing WHERE city = ?", (c,))
    return _load_simple_csv(conn, path, "zone_crossing")


def load_traffic(conn: sqlite3.Connection, path: str | Path) -> int:
    # Bir şehrin trafik katsayılarını tamamen yeniler
    with open(path, newline="", encoding="utf-8-sig") as f:
        lines = [ln for ln in f if not ln.lstrip().startswith("#")]
    cities = {r["city"].strip().lower() for r in csv.DictReader(lines) if r.get("city")}
    with conn:
        for c in cities:
            conn.execute("DELETE FROM traffic_factor WHERE city = ?", (c,))
    return _load_simple_csv(conn, path, "traffic_factor")


def _main() -> int:
    p = argparse.ArgumentParser(description="Düğüm CSV'sini doğrulayıp yükler")
    p.add_argument("csv")
    p.add_argument("--settings", help="city_settings CSV'si")
    p.add_argument("--crossings", help="zone_crossing CSV'si (ör. Boğaz köprüleri)")
    p.add_argument("--db", default=None)
    p.add_argument("--strict", action="store_true", help="hata varsa hiçbir satırı yükleme")
    a = p.parse_args()

    conn = create(a.db)
    if a.settings:
        print(f"Şehir ayarları yüklendi: {load_city_settings(conn, a.settings)} şehir")
    if a.crossings:
        print(f"Geçiş noktaları yüklendi: {load_crossings(conn, a.crossings)} kayıt")

    records, errors = read_csv(a.csv)
    if errors:
        print(f"\n{len(errors)} hatalı satır:", file=sys.stderr)
        for m in errors:
            print("  - " + m, file=sys.stderr)
        if a.strict or not records:
            print("\nHiçbir şey yüklenmedi.", file=sys.stderr)
            return 1
    counts = load_nodes(conn, records)
    for c, n in counts.items():
        print(f"{c}: {n} düğüm yüklendi")
    print("Not: düğümler değiştiyse süre matrisini yeniden hesaplayın (python -m data.travel_matrix).")
    return 0 if not errors else 2


if __name__ == "__main__":
    sys.exit(_main())
