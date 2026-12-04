# Testlerin ortak hazırlıkları.
#
# Testler İstanbul verisiyle, geçici bir veritabanında ve internete çıkmadan çalışır:
# otel verisi için sahte sağlayıcılar, dil modeli için sahte istemci kullanılır.
from __future__ import annotations

import sys
import threading
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data.setup_city import setup_city  # noqa: E402
from planner.build_plan import load_city_data  # noqa: E402


@pytest.fixture(scope="session")
def ist(tmp_path_factory):
    # (bağlantı, CityData) — İstanbul kurulu geçici veritabanı
    db = tmp_path_factory.mktemp("db") / "test.db"
    conn = setup_city("istanbul", db=db, quiet=True)
    return conn, load_city_data("istanbul", conn)


@pytest.fixture()
def fresh_db(tmp_path):
    # Her test için temiz veritabanı (önbellek testleri birbirini etkilemesin)
    conn = setup_city("istanbul", db=tmp_path / "fresh.db", quiet=True)
    return conn, load_city_data("istanbul", conn)


class FakeHotelProvider:
    # Kontrol edilebilir sahte otel kaynağı.
    #   prices: {hotel_id: gecelik fiyat}; price_fn(hotel_id, check_in) ile tarihe göre değiştirilebilir
    #   missing: {(hotel_id, check_in)} — o tarihte listede olmayan oteller
    name = "fake"

    def __init__(self, hotels=None, price_fn=None, missing=(), fail=False, reviews=None):
        self.hotels = hotels or [
            # (id, ad, enlem, boylam, gecelik)
            ("h-cheap-far", "Uzak Ucuz Otel", 40.9900, 29.1100, 1000),
            ("h-mid-center", "Merkez Otel", 41.0100, 28.9750, 1600),
            ("h-lux", "Lüks Otel", 41.0400, 29.0000, 6000),
        ]
        self.price_fn = price_fn
        self.missing = set(missing)
        self.fail = fail
        self.calls = 0
        self._lock = threading.Lock()
        self._reviews = reviews

    def search(self, settings, check_in, check_out, people):
        from data.hotels import HotelSourceError
        with self._lock:
            self.calls += 1
        if self.fail:
            raise HotelSourceError("sahte hata")
        nights = (check_out - check_in).days
        out = []
        for hid, name, lat, lon, nightly in self.hotels:
            if (hid, check_in) in self.missing:
                continue
            n = self.price_fn(hid, check_in) if self.price_fn else nightly
            out.append({"hotel_id": hid, "name": name, "lat": lat, "lon": lon,
                        "nightly_price_try": n, "total_price_try": n * nights * people,
                        "rating": 4.2, "review_count": 100})
        return out

    def property_price(self, hotel_id, check_in, check_out, people):
        # Tek otelin fiyatı (Fırsat Asistanı, son fiyat kontrolü); listeyle aynı kurallar
        from data.hotels import HotelSourceError
        with self._lock:
            self.calls += 1
        if self.fail:
            raise HotelSourceError("sahte hata")
        row = next((h for h in self.hotels if h[0] == hotel_id), None)
        if row is None or (hotel_id, check_in) in self.missing:
            return None
        hid, name, lat, lon, nightly = row
        n = self.price_fn(hid, check_in) if self.price_fn else nightly
        nights = (check_out - check_in).days
        return {"hotel_id": hid, "name": name, "lat": lat, "lon": lon,
                "nightly_price_try": n, "total_price_try": n * nights * people,
                "rating": 4.2, "review_count": 100}

    def reviews(self, hotel_id):
        from data.hotels import HotelSourceError
        if self.fail:
            raise HotelSourceError("sahte hata")
        return self._reviews if self._reviews is not None else [
            {"date_text": "2 hafta önce", "snippet": "Temiz ve merkezi. Personel ilgili.", "rating": 5},
            {"date_text": "3 yıl önce", "snippet": "Çok eski yorum.", "rating": 1},
        ]


class FakeLLM:
    def __init__(self, reply="Misafirler konumu ve temizliği övüyor; gürültüden yakınanlar var.",
                 available=True):
        self.reply = reply
        self.available = available
        self.prompts = []

    def complete(self, prompt, system=None, max_tokens=400):
        from llm.client import LLMUnavailable
        if not self.available:
            raise LLMUnavailable("anahtar yok")
        self.prompts.append(prompt)
        return self.reply


def next_weekday(weekday: int, after: date | None = None) -> date:
    # Bugünden sonraki ilk belirli gün (0 = Pazartesi)
    d = (after or date.today()) + timedelta(days=1)
    while d.weekday() != weekday:
        d += timedelta(days=1)
    return d
