# Bir şehri tek komutla kurar: veritabanı + şehir ayarları + geçiş noktaları +
# düğümler + süre matrisi.
#
# Kullanım:
#     python -m data.setup_city istanbul               # kayıtlı matris varsa onu kullanır
#     python -m data.setup_city istanbul --recompute   # matrisi OSRM ile yeniden hesaplar
#     python -m data.setup_city istanbul --recompute --offline   # sadece tahmini süreler
#
# Şehrin dosyaları data/<şehir>/ klasöründe durur:
#     nodes.csv, city_settings.csv, crossings.csv ve traffic.csv (isteğe bağlı),
#     travel_matrix.csv (hesaplanan süreler; depoya konur ki her kurulumda OSRM'ye gidilmesin)
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from data.database import create
from data.node_loader import (load_city_settings, load_crossings, load_nodes, load_traffic,
                              read_csv)
from data.travel_matrix import compute, export_csv, import_csv

DATA_DIR = Path(__file__).resolve().parent


def setup_city(city: str, db=None, offline: bool = False, recompute: bool = False,
               quiet: bool = False):
    # Hata varsa ValueError fırlatır; başarılıysa bağlantıyı döndürür
    folder = DATA_DIR / city
    if not folder.is_dir():
        raise ValueError(f"{folder} klasörü yok")
    conn = create(db)
    load_city_settings(conn, folder / "city_settings.csv")
    if (folder / "crossings.csv").exists():
        load_crossings(conn, folder / "crossings.csv")
    if (folder / "traffic.csv").exists():
        load_traffic(conn, folder / "traffic.csv")
    records, errors = read_csv(folder / "nodes.csv")
    if errors:
        raise ValueError("Düğüm tablosunda hatalar var:\n  - " + "\n  - ".join(errors))
    counts = load_nodes(conn, records)
    matrix_file = folder / "travel_matrix.csv"
    loaded = (not recompute and matrix_file.exists() and import_csv(conn, city, matrix_file))
    if not loaded:
        summary = compute(conn, city, offline=offline)
        export_csv(conn, city, matrix_file)
    if not quiet:
        for c, n in counts.items():
            print(f"{c}: {n} düğüm yüklendi")
        if loaded:
            print(f"Süre matrisi {matrix_file.name} dosyasından yüklendi")
        else:
            for mode, s in summary.items():
                print(f"{mode}: {s['osrm']} çift OSRM, {s['estimated']} çift tahmini")
            print(f"Süre matrisi kaydedildi: {matrix_file}")
    return conn


def _main() -> int:
    p = argparse.ArgumentParser(description="Bir şehrin verisini veritabanına kurar")
    p.add_argument("city")
    p.add_argument("--db", default=None)
    p.add_argument("--offline", action="store_true", help="OSRM'ye gitme, sadece tahmin")
    p.add_argument("--recompute", action="store_true", help="kayıtlı matrisi kullanma, yeniden hesapla")
    a = p.parse_args()
    try:
        setup_city(a.city.lower(), a.db, offline=a.offline, recompute=a.recompute)
    except ValueError as ex:
        print(ex, file=sys.stderr)
        return 1
    print("Hazır. Uygulamayı başlatmak için: streamlit run app/app.py")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
