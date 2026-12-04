# B2 — Otel listesi önbelleği ve hata durumu.
#
#     get_hotels(conn, city, check_in, check_out, people, use_cache=True) -> HotelResult
#
# * Aynı arama 60 dk içinde yapıldıysa liste veritabanından gelir (kota harcanmaz).
# * Her kayıtta çekilme zamanı tutulur; ekranda "x dk önce güncellendi" bundan hesaplanır.
# * Kaynak hata verirse aynı aramanın EN SON kaydedilen listesi döner (stale=True).
#   Hiç kayıt yoksa HotelSourceError fırlar.
# * use_cache=False: önbelleğe bakmadan yeniden çeker ("Son fiyatı kontrol et", C6).
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import config
from data.database import get_city_settings
from data.hotels import HotelSourceError, get_provider

HOTEL_COLUMNS = ("hotel_id", "name", "lat", "lon", "nightly_price_try", "total_price_try",
                 "rating", "review_count")


@dataclass
class HotelResult:
    hotels: list[dict]
    fetched_at: datetime
    source: str          # 'serpapi' | 'demo'
    from_cache: bool
    stale: bool          # kaynak hata verdi, eski liste kullanıldı

    def minutes_ago(self, now: datetime | None = None) -> int:
        return max(0, int(((now or datetime.now()) - self.fetched_at).total_seconds() // 60))


def search_key(city: str, check_in: date, check_out: date, people: int, source: str) -> str:
    return f"{city}|{check_in.isoformat()}|{check_out.isoformat()}|{people}|{source}"


def _load_cached(conn: sqlite3.Connection, key: str):
    r = conn.execute("SELECT fetched_at FROM hotel_search WHERE search_key = ?", (key,)).fetchone()
    if r is None:
        return None
    rows = conn.execute(
        f"SELECT {', '.join(HOTEL_COLUMNS)} FROM hotel_cache WHERE search_key = ? "
        "ORDER BY total_price_try", (key,))
    return [dict(x) for x in rows], datetime.fromisoformat(r["fetched_at"])


def _store(conn: sqlite3.Connection, key: str, hotels: list[dict], fetched_at: datetime) -> None:
    with conn:
        conn.execute("DELETE FROM hotel_cache WHERE search_key = ?", (key,))
        conn.executemany(
            f"INSERT OR REPLACE INTO hotel_cache (search_key, {', '.join(HOTEL_COLUMNS)}, fetched_at) "
            f"VALUES (?, {', '.join('?' for _ in HOTEL_COLUMNS)}, ?)",
            [(key, *(h.get(c) for c in HOTEL_COLUMNS), fetched_at.isoformat(timespec="seconds"))
             for h in hotels])
        conn.execute("INSERT OR REPLACE INTO hotel_search VALUES (?, ?)",
                     (key, fetched_at.isoformat(timespec="seconds")))


def _is_fresh(fetched_at: datetime, now: datetime) -> bool:
    return now - fetched_at < timedelta(minutes=config.HOTEL_CACHE_MINUTES)


def get_hotels(conn: sqlite3.Connection, city: str, check_in: date, check_out: date,
               people: int = 1, use_cache: bool = True, provider=None,
               now: datetime | None = None) -> HotelResult:
    provider = provider or get_provider()
    now = now or datetime.now()
    key = search_key(city, check_in, check_out, people, provider.name)
    cached = _load_cached(conn, key)
    if use_cache and cached and _is_fresh(cached[1], now):
        return HotelResult(cached[0], cached[1], provider.name, True, False)
    try:
        hotels = provider.search(get_city_settings(conn, city), check_in, check_out, people)
    except HotelSourceError:
        if cached:
            return HotelResult(cached[0], cached[1], provider.name, True, True)
        raise
    _store(conn, key, hotels, now)
    return HotelResult(sorted(hotels, key=lambda h: h["total_price_try"]), now,
                       provider.name, False, False)


def get_hotel_prices(conn: sqlite3.Connection, city: str, hotel_id: str,
                     date_pairs: list[tuple[date, date]], people: int = 1, provider=None,
                     now: datetime | None = None, use_cache: bool = True,
                     max_workers: int = 6) -> dict:
    # Tek bir otelin birden çok tarih aralığındaki fiyatı, PARALEL (Fırsat Asistanı, madde 25).
    # Otel kimliğiyle sorulduğu için otel her tarihte bulunur (genel listede çıkmasına gerek yok).
    # Aynı 60 dk önbellek kuralı geçerlidir; "fiyat yok" sonucu da saklanır.
    # Dönüş: {(check_in, check_out): otel sözlüğü | None}   None = o tarihte fiyat yok / ulaşılamadı
    provider = provider or get_provider()
    now = now or datetime.now()
    results, misses = {}, []
    for pair in date_pairs:
        key = search_key(city, *pair, people, provider.name) + f"|property:{hotel_id}"
        cached = _load_cached(conn, key)
        if use_cache and cached and _is_fresh(cached[1], now):
            results[pair] = cached[0][0] if cached[0] else None
        else:
            misses.append((pair, key, cached))

    def fetch(pair):
        try:
            return True, provider.property_price(hotel_id, pair[0], pair[1], people)
        except HotelSourceError:
            return False, None

    if misses:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            fetched = list(pool.map(fetch, [p for p, _, _ in misses]))
        for (pair, key, cached), (ok, hotel) in zip(misses, fetched):
            if ok:
                _store(conn, key, [hotel] if hotel else [], now)
                results[pair] = hotel
            else:
                # Kaynak hata verdi: varsa son kayıtlı fiyat, yoksa "bilinmiyor"
                results[pair] = cached[0][0] if cached and cached[0] else None
    return results


def get_hotels_many(conn: sqlite3.Connection, city: str, date_pairs: list[tuple[date, date]],
                    people: int = 1, provider=None, now: datetime | None = None,
                    max_workers: int = 6) -> dict:
    # Fırsat Asistanı için: birden çok tarih aralığını PARALEL arar (madde 25).
    # Veritabanı işlemleri ana iş parçacığında, ağ istekleri paralel yapılır
    # (SQLite bağlantısı iş parçacıkları arasında paylaşılmamalı).
    # Dönüş: {(check_in, check_out): HotelResult | None}
    provider = provider or get_provider()
    now = now or datetime.now()
    settings = get_city_settings(conn, city)
    results, misses = {}, []
    for pair in date_pairs:
        cached = _load_cached(conn, search_key(city, *pair, people, provider.name))
        if cached and _is_fresh(cached[1], now):
            results[pair] = HotelResult(cached[0], cached[1], provider.name, True, False)
        else:
            misses.append((pair, cached))

    def fetch(pair):
        try:
            return provider.search(settings, pair[0], pair[1], people)
        except HotelSourceError:
            return None

    if misses:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            fetched = list(pool.map(fetch, [p for p, _ in misses]))
        for (pair, cached), hotels in zip(misses, fetched):
            if hotels is None:
                results[pair] = (HotelResult(cached[0], cached[1], provider.name, True, True)
                                 if cached else None)
            else:
                _store(conn, search_key(city, *pair, people, provider.name), hotels, now)
                results[pair] = HotelResult(sorted(hotels, key=lambda h: h["total_price_try"]),
                                            now, provider.name, False, False)
    return results
