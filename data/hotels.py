# B1 — Otel verisi sağlayıcıları (sağlayıcıdan bağımsız veri katmanı, madde 24).
#
# İki sağlayıcı var, ikisi de aynı biçimde otel listesi döndürür:
#   * SerpApiProvider : SerpApi Google Hotels (gerçek veri, API anahtarı gerekir)
#   * DemoProvider    : anahtar yokken geliştirme ve test için uydurma ama tutarlı oteller.
#                       Adlarında "(demo)" yazar; gerçek fiyat DEĞİLDİR.
#
# Ortak otel biçimi (Bölüm 12.3):
#   {hotel_id, name, lat, lon, nightly_price_try, total_price_try, rating, review_count}
# Fiyatı ya da koordinatı eksik oteller elenir (aday sayılmaz).
#
# Sağlayıcı değişirse yalnızca bu dosya değişir; geri kalan kod get_provider() kullanır.
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

import config


class HotelSourceError(Exception):
    # Otel kaynağına ulaşılamadı ya da beklenmeyen yanıt geldi
    pass


def _nights(check_in: date, check_out: date) -> int:
    return (check_out - check_in).days


# --------------------------------------------------------------------------------------
# SerpApi
# --------------------------------------------------------------------------------------

class SerpApiProvider:
    name = "serpapi"

    def __init__(self, api_key: str | None = None, timeout: int = config.SERPAPI_TIMEOUT_SEC):
        self.api_key = api_key or config.get_secret("SERPAPI_API_KEY")
        self.timeout = timeout
        if not self.api_key:
            raise HotelSourceError("SERPAPI_API_KEY tanımlı değil")

    def _get(self, params: dict) -> dict:
        params = {**params, "api_key": self.api_key}
        url = f"{config.SERPAPI_URL}?{urllib.parse.urlencode(params)}"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout,
                                        context=config.ssl_context()) as resp:
                payload = json.load(resp)
        except (urllib.error.URLError, OSError, ValueError) as ex:
            raise HotelSourceError(f"SerpApi'ye ulaşılamadı: {ex}") from ex
        if "error" in payload:
            raise HotelSourceError(f"SerpApi hatası: {payload['error']}")
        return payload

    def search(self, settings: dict, check_in: date, check_out: date, people: int) -> list[dict]:
        payload = self._get({
            "engine": "google_hotels",
            "q": settings["hotel_query"],
            "check_in_date": check_in.isoformat(),
            "check_out_date": check_out.isoformat(),
            "adults": people,
            "currency": "TRY",
            "gl": "tr",
            "hl": "tr",
        })
        return parse_serpapi_properties(payload, _nights(check_in, check_out))

    def reviews(self, hotel_id: str) -> list[dict]:
        # En yeni yorumlar önce (sort_by=2); istek başına ~10 yorum gelir
        payload = self._get({
            "engine": "google_hotels_reviews",
            "property_token": hotel_id,
            "sort_by": 2,
            "hl": "tr",
        })
        return [{"date_text": r.get("date"), "snippet": r.get("snippet") or "",
                 "rating": r.get("rating")}
                for r in payload.get("reviews", []) if r.get("snippet")]


def parse_serpapi_properties(payload: dict, nights: int) -> list[dict]:
    # SerpApi yanıtındaki 'properties' listesini ortak biçime çevirir
    hotels = []
    for p in payload.get("properties", []):
        gps = p.get("gps_coordinates") or {}
        nightly = (p.get("rate_per_night") or {}).get("extracted_lowest")
        total = (p.get("total_rate") or {}).get("extracted_lowest")
        token = p.get("property_token")
        if not token or gps.get("latitude") is None or gps.get("longitude") is None:
            continue                       # koordinatı olmayan aday sayılmaz
        if nightly is None and total is None:
            continue                       # fiyatı olmayan aday sayılmaz
        if total is None:
            total = nightly * max(nights, 1)
        if nightly is None:
            nightly = total / max(nights, 1)
        hotels.append({
            "hotel_id": token,
            "name": p.get("name") or "Adsız otel",
            "lat": float(gps["latitude"]),
            "lon": float(gps["longitude"]),
            "nightly_price_try": round(float(nightly), 2),
            "total_price_try": round(float(total), 2),
            "rating": p.get("overall_rating"),
            "review_count": p.get("reviews"),
        })
    return hotels


# --------------------------------------------------------------------------------------
# Demo
# --------------------------------------------------------------------------------------

# (ad, enlem, boylam, gecelik taban fiyat TL, puan, yorum sayısı) — hepsi uydurmadır
_DEMO_HOTELS = [
    ("Sultanahmet Konak (demo)", 41.0068, 28.9765, 3200, 4.5, 812),
    ("Ayasofya Butik Otel (demo)", 41.0079, 28.9815, 4800, 4.7, 455),
    ("Sirkeci Garden Otel (demo)", 41.0142, 28.9763, 2300, 4.1, 1290),
    ("Laleli Ekonomik Otel (demo)", 41.0087, 28.9562, 1500, 3.7, 640),
    ("Beyazıt Hostel (demo)", 41.0105, 28.9640, 1100, 4.0, 2210),
    ("Kumkapı Sahil Otel (demo)", 41.0028, 28.9640, 1900, 3.9, 377),
    ("Fener Taş Ev (demo)", 41.0300, 28.9500, 2100, 4.4, 154),
    ("Karaköy Liman Otel (demo)", 41.0240, 28.9780, 4200, 4.6, 980),
    ("Galata Teras Suites (demo)", 41.0262, 28.9730, 3700, 4.5, 702),
    ("Beyoğlu Pera Otel (demo)", 41.0320, 28.9770, 2900, 4.2, 1530),
    ("Taksim Meydan Otel (demo)", 41.0372, 28.9860, 2600, 4.0, 2400),
    ("Cihangir Apart (demo)", 41.0315, 28.9845, 2400, 4.3, 310),
    ("Nişantaşı Residence (demo)", 41.0510, 28.9930, 5600, 4.6, 520),
    ("Şişli Business Otel (demo)", 41.0600, 28.9880, 2200, 4.1, 1720),
    ("Beşiktaş Çarşı Otel (demo)", 41.0430, 29.0060, 2800, 4.2, 690),
    ("Ortaköy Boğaz Otel (demo)", 41.0480, 29.0250, 6500, 4.7, 410),
    ("Bebek Kıyı Otel (demo)", 41.0760, 29.0440, 9000, 4.8, 260),
    ("Eyüp Tepe Pansiyon (demo)", 41.0500, 28.9350, 1300, 4.0, 190),
    ("Bakırköy Sahil Otel (demo)", 40.9790, 28.8720, 1800, 4.0, 830),
    ("Kadıköy Moda Otel (demo)", 40.9850, 29.0270, 2700, 4.4, 940),
    ("Kadıköy İskele Hostel (demo)", 40.9920, 29.0230, 1200, 4.2, 1310),
    ("Üsküdar Sahil Konak (demo)", 41.0260, 29.0130, 3000, 4.5, 360),
    ("Kuzguncuk Bostan Ev (demo)", 41.0360, 29.0320, 3400, 4.6, 120),
    ("Ataşehir City Otel (demo)", 40.9920, 29.1120, 2000, 4.1, 1100),
    ("Çamlıca Manzara Otel (demo)", 41.0240, 29.0580, 2500, 4.0, 270),
]


def _noise(*parts) -> float:
    # Aynı girdi için hep aynı sayıyı verir (0..1); demo fiyatları tekrarlanabilir olsun diye
    h = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


class DemoProvider:
    name = "demo"

    def search(self, settings: dict, check_in: date, check_out: date, people: int) -> list[dict]:
        nights = _nights(check_in, check_out)
        if nights <= 0:
            return []
        hotels = []
        # Demo oteller yalnızca İstanbul için tanımlı; başka şehirde merkez etrafına kaydırılır
        dlat = settings["center_lat"] - 41.0082 if settings["city"] != "istanbul" else 0
        dlon = settings["center_lon"] - 28.9784 if settings["city"] != "istanbul" else 0
        for i, (name, lat, lon, base, rating, reviews) in enumerate(_DEMO_HOTELS):
            hotel_id = f"demo-{settings['city']}-{i:02d}"
            # Otelin bazı tarihlerde dolu olması (Fırsat Asistanı'nın atlama kuralı için)
            if _noise(hotel_id, check_in, "full") < 0.08:
                continue
            total = 0.0
            for k in range(nights):
                night = check_in + timedelta(days=k)
                factor = 1.25 if night.weekday() in (4, 5) else 1.0          # cuma-cumartesi
                factor *= 0.80 + 0.40 * _noise(hotel_id, night)               # %80–%120
                total += base * factor
            total *= 1 + 0.35 * (people - 1)                                  # kişi başı ek
            hotels.append({
                "hotel_id": hotel_id, "name": name,
                "lat": lat + dlat, "lon": lon + dlon,
                "nightly_price_try": round(total / nights, 2),
                "total_price_try": round(total, 2),
                "rating": rating, "review_count": reviews,
            })
        return hotels

    def reviews(self, hotel_id: str) -> list[dict]:
        samples = [
            ("2 hafta önce", "Konum çok iyi, gezilecek yerlere yürüyerek gittik. Kahvaltı sade ama yeterli.", 5),
            ("1 ay önce", "Odalar temiz fakat biraz küçük. Personel güler yüzlü ve yardımcı.", 4),
            ("3 ay önce", "Sokaktan gelen gürültü geceleri rahatsız etti, onun dışında fiyatına göre iyi.", 3),
            ("5 ay önce", "Resepsiyon her konuda yardımcı oldu, taksi ve tur ayarladılar.", 5),
            ("1 yıl önce", "Klima zaman zaman çalışmadı, ama sorun hızlı çözüldü.", 3),
            ("3 yıl önce", "Eski bir yorum: o zamanlar tadilattaydı.", 2),
        ]
        k = int(_noise(hotel_id, "reviews") * 3)
        return [{"date_text": d, "snippet": s, "rating": r} for d, s, r in samples[k:]]


def get_provider(name: str | None = None):
    # Ayara göre sağlayıcı döndürür ("serpapi" ya da "demo")
    name = name or config.hotel_source()
    if name == "serpapi":
        return SerpApiProvider()
    return DemoProvider()


def _main() -> int:
    # B1 ilk gün doğrulaması: tek bir arama yapıp koordinat ve TL fiyatın gelip gelmediğini gösterir
    #     python -m data.hotels --check
    import argparse
    import sys
    p = argparse.ArgumentParser(description="Otel kaynağını dener (1 arama harcar)")
    p.add_argument("--check", action="store_true")
    p.add_argument("--days-ahead", type=int, default=14)
    a = p.parse_args()
    if not a.check:
        p.print_help()
        return 0
    settings = {"city": "istanbul", "hotel_query": "İstanbul otelleri",
                "center_lat": 41.0082, "center_lon": 28.9784}
    check_in = date.today() + timedelta(days=a.days_ahead)
    try:
        provider = get_provider()
        hotels = provider.search(settings, check_in, check_in + timedelta(days=2), 1)
    except HotelSourceError as ex:
        print(f"Hata: {ex}", file=sys.stderr)
        return 1
    print(f"Kaynak: {provider.name} · {len(hotels)} otel (koordinatı ve fiyatı tam olanlar)")
    for h in hotels[:5]:
        print(f"  {h['name']}: {h['total_price_try']:.0f} TL (2 gece), "
              f"konum {h['lat']:.4f}, {h['lon']:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
