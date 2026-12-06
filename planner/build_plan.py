# A5 + A6 — Gezi planını kurma.
#
#     build_plan(profile, sightseeing_budget, arrival, departure, exclude=[], city=..., people=1,
#                base=None)
#
# Girdi
#   profile            : {'nature':1-5, 'history':..., 'adventure':..., 'relaxation':..., 'crowd':...}
#                        ya da aynı sırada 5 elemanlı liste
#   sightseeing_budget : giriş ücretleri + yemek + şehir içi ulaşım için kalan para (TL).
#                        Otel parası B'de ayrılmış olmalı.
#   arrival/departure  : datetime ya da ISO metin ('2026-09-12T10:30')
#   exclude            : planda olmaması gereken node_id'ler ("bu yeri çıkar", A6)
#   city               : düğüm tablosundaki şehir adı
#   people             : giriş ve yemek ücretleri ile toplu taşıma kişi sayısıyla çarpılır
#   base               : günün başlangıç ve bitiş noktası (otel). Verilirse her gün otelden
#                        çıkılır ve otele dönülür; bu yolların süresi ve ücreti plana dahildir.
#                        hotel_base() ile otelden üretilir.
#
# Çıktı (Bölüm 12.3 Plan formatının gezi kısmı; B otel ve toplam maliyeti ekler)
#   {
#     'days':  [{'date': 'YYYY-MM-DD',
#                'stops': [{'node_id', 'name', 'kind': 'sight' | 'meal', 'meal': 'lunch'|'dinner'|None,
#                           'start_time', 'end_time', 'fee_try',
#                           'transport': {'mode', 'duration_min', 'fee_try'} | None,
#                           'score', 'node_type', 'category', 'hint'}],
#                'return_transport': {...} | None,     # son duraktan otele
#                'back_time': 'HH:MM' | None}],        # otele varış saati
#     'cost': {'sightseeing_try', 'meal_try', 'taxi_try', 'transit_try', 'total_try'},
#     'total_score': float, 'travel_min': int,
#     'warnings': [metin]
#   }
#   base verilmemişse günün ilk durağında 'transport' ve gün sonunda 'return_transport' None'dır.
#
# Yöntem (sezgisel / greedy): her gün, şu anki konumdan gidilebilecek tüm düğümler
# denenir; o gün o saatte açık olan, kapanmadan ve (otele dönüş dahil) gün bitmeden
# ziyareti biten, bütçeye sığan adaylar içinden "değer" en yüksek olan seçilir:
#     değer = uygunluk - LAMBDA x (yol + bekleme saati) - MU x (maliyet / 1000 TL)
#     (kümeleme açıksa: - RHO x o günün bölge merkezine uzaklık km)
# Öğünler önceliklidir: öğle ve akşam yemeği penceresine gelindiğinde yalnızca yemek mekânları
# aday olur; kalan öğünlerin parası (her biri farklı en ucuz restoranda) baştan ayrılır ve
# hiçbir gezi yeri bir öğünü kaçırtamaz.
# Günlere bölme: en uygun yerler gün sayısı kadar bölgeye ayrılır (day_centers).
# Birkaç farklı LAMBDA/MU/RHO denenir; şu değeri en yüksek plan seçilir:
#     toplam uygunluk - TRAVEL_PENALTY x yolda geçen saat - TAXI_PENALTY x (taksi / 1000 TL)
# Seçilen plan yerel aramayla iyileştirilir (planner/improve.py).
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Iterable, Sequence

from data.database import (WEEKDAYS, connect, get_city_settings, get_crossings, get_nodes,
                           get_traffic, get_travel_matrix)
from data.node_loader import parse_time, parse_time_range
from data.travel_matrix import haversine_m
from planner.scoring import normalize_profile, suitability
from planner.transport import make_transport_fn

# Sezgisel yöntemin denediği ağırlık çiftleri (LAMBDA: zaman cezası/saat, MU: para cezası)
TRIALS: Sequence[tuple[float, float]] = (
    (0.05, 0.0), (0.1, 0.0), (0.2, 0.0), (0.4, 0.0),
    (0.1, 0.3), (0.2, 0.3), (0.2, 0.6), (0.4, 0.6), (0.2, 1.0), (0.4, 1.0),
)
# Günlere bölme (kümeleme) ağırlıkları: gezi yerinin o günün bölge merkezine her km uzaklığı
# için değerden düşülen ceza. 0 = kümeleme yok; en iyi sonucu veren deneme seçilir.
CLUSTER_WEIGHTS: Sequence[float] = (0.0, 0.03, 0.06)
CLUSTER_CANDIDATES_PER_DAY = 8   # bölge merkezleri, gün başına bu kadar en uygun yerden çıkarılır
MIN_SCORE = 0.25        # bunun altındaki gezi yerleri hiç önerilmez (yemek mekânları hariç)
MIN_DAY_WINDOW = 30     # dakika; daha kısa günler boş geçilir
MAX_STOPS_PER_DAY = 6   # yorucu olmasın diye günlük gezi durağı sınırı (yemekler hariç)
TRAVEL_PENALTY = 0.3    # denemeler karşılaştırılırken yolda geçen her saat için ceza
TAXI_PENALTY = 0.10     # denemeler karşılaştırılırken her 1000 TL taksi için ceza
COST_UNIT_TRY = 1000.0  # MU'nun ölçeği
MEAL_LEAD_MIN = 30      # yemek penceresi açılmadan bu kadar önce yemek moduna geçilir
MEAL_SLACK_MIN = 20     # yemekten önceki durak, yemeğe yetişmek için bu kadar pay bırakır
MIN_MEAL_MIN = 30       # bir öğün için pencerede en az bu kadar süre kalmalı
MEALS = ("lunch", "dinner")
MEAL_TR = {"lunch": "öğle yemeği", "dinner": "akşam yemeği"}
HOTEL_ID = "__hotel__"


@dataclass
class CityData:
    # Bir şehrin planlama verisi. Bir kez yüklenip build_plan'a tekrar tekrar verilebilir.
    city: str
    nodes: list[dict]
    settings: dict
    transport_fn: Callable[..., dict]
    _opening: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        # Açılış saatleri her çağrıda yeniden çözülmesin diye bir kez önbelleğe alınır
        for n in self.nodes:
            self._opening[n["node_id"]] = [parse_time_range(n[f"open_{d}"]) for d in WEEKDAYS]

    def opening(self, node_id: str, weekday: int):
        return self._opening[node_id][weekday]

    def meal_window(self, meal: str) -> tuple[int, int]:
        return parse_time(self.settings[f"{meal}_start"]), parse_time(self.settings[f"{meal}_end"])


def load_city_data(city: str, conn: sqlite3.Connection | None = None,
                   transport_fn: Callable | None = None) -> CityData:
    # Bağlantı verilmezse kendisi açıp kapatır
    owns_conn = conn is None
    conn = conn or connect()
    try:
        city = city.lower()
        nodes = get_nodes(conn, city)
        if not nodes:
            raise LookupError(f"'{city}' için düğüm yok")
        settings = get_city_settings(conn, city)
        if transport_fn is None:
            matrix = get_travel_matrix(conn, city)
            if not matrix:
                raise LookupError(f"'{city}' için süre matrisi yok (python -m data.travel_matrix)")
            transport_fn = make_transport_fn(matrix, settings, get_crossings(conn, city),
                                             get_traffic(conn, city))
        return CityData(city, nodes, settings, transport_fn)
    finally:
        if owns_conn:
            conn.close()


def hotel_base(hotel: dict, nodes: list[dict]) -> dict:
    # Oteli planlayıcının başlangıç/bitiş noktasına çevirir. Otelin yakası (zone),
    # kendisine en yakın düğümün yakası kabul edilir.
    nearest = min(nodes, key=lambda n: haversine_m(hotel["lat"], hotel["lon"],
                                                   n["start_lat"], n["start_lon"]))
    return {"node_id": HOTEL_ID, "name": hotel.get("name", "Otel"),
            "start_lat": hotel["lat"], "start_lon": hotel["lon"],
            "end_lat": hotel["lat"], "end_lon": hotel["lon"], "zone": nearest.get("zone")}


def _to_datetime(x) -> datetime:
    return x if isinstance(x, datetime) else datetime.fromisoformat(str(x))


def _hhmm(minutes: float) -> str:
    minutes = int(round(minutes))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def day_windows(arrival: datetime, departure: datetime, settings: dict) -> list[tuple[date, int, int]]:
    # Her gün için (tarih, başlangıç_dk, bitiş_dk). Varış/ayrılış tamponları uygulanır.
    day_start, day_end = parse_time(settings["day_start"]), parse_time(settings["day_end"])
    first = arrival + timedelta(minutes=settings["arrival_buffer_min"])
    last = departure - timedelta(minutes=settings["departure_buffer_min"])
    windows, d = [], arrival.date()
    while d <= departure.date():
        start, end = day_start, day_end
        if d == first.date():
            start = max(start, first.hour * 60 + first.minute)
        elif d < first.date():
            start = end                                   # tampon ertesi güne taştı
        if d == last.date():
            end = min(end, last.hour * 60 + last.minute)
        elif d > last.date():
            end = start
        windows.append((d, start, end))
        d += timedelta(days=1)
    return windows


def needed_meals(data: CityData, start: int, end: int) -> list[str]:
    # Gün penceresi bir öğün penceresiyle yeterince örtüşüyorsa o öğün plana konmalı
    out = []
    for m in MEALS:
        ms, me = data.meal_window(m)
        if max(ms, start) + MIN_MEAL_MIN <= min(me, end):
            out.append(m)
    return out


def leg_reserve(data: CityData, people: int) -> float:
    # Bir yolculuk için ayrılan para: toplu taşıma bileti + bir aktarma (kişi başı). Para darken
    # planlayıcı taksi yerine toplu taşımaya geçtiği için bir yolculuk bundan pahalıya gelmez.
    s = data.settings
    return (s.get("transit_fare_try", 0) + s.get("transit_transfer_fare_try", 0)) * people


def cheapest_meal_fees(restaurants: Iterable[dict], meals: Sequence[str]) -> float:
    # Verilen öğün listesi (ör. ['lunch', 'dinner', 'lunch']) için kişi başı en az yemek parası.
    # Her restoran planda en fazla BİR kez kullanılabildiği için öğünlere birbirinden farklı
    # restoranlar atanır. Ucuzdan pahalıya gidilir; bir restoran, öğünlerin hepsi hâlâ
    # doldurulabiliyorsa alınır (yalnızca öğle / yalnızca akşam / ikisi de). Bu açgözlü seçim
    # bu yapıdaki atama probleminde en ucuz sonucu verir.
    need = {"lunch": sum(m == "lunch" for m in meals), "dinner": sum(m == "dinner" for m in meals)}
    total_slots = need["lunch"] + need["dinner"]
    taken = {"lunch": 0, "dinner": 0, "both": 0}
    total = 0.0
    for r in sorted(restaurants, key=lambda r: r["fee_try"]):
        if sum(taken.values()) >= total_slots:
            break
        kind = r.get("meal")
        if kind not in taken:
            continue
        if kind in need and taken[kind] >= need[kind]:
            continue
        taken[kind] += 1
        total += r["fee_try"]
    return total


def trip_meals(data: CityData, arrival, departure) -> list[list[str]]:
    # Her gün için plana konması gereken öğünler (kısa günler boş)
    out = []
    for _, s, e in day_windows(_to_datetime(arrival), _to_datetime(departure), data.settings):
        out.append(needed_meals(data, s, e) if e - s >= MIN_DAY_WINDOW else [])
    return out


def hotel_legs_budget(data: CityData, arrival, departure, people: int = 1) -> float:
    # Otel varsa her aktif gün için otelden çıkış ve otele dönüş yolu
    windows = day_windows(_to_datetime(arrival), _to_datetime(departure), data.settings)
    return round(2 * leg_reserve(data, people) * sum(e - s >= MIN_DAY_WINDOW for _, s, e in windows), 2)


def minimum_meal_budget(data: CityData, arrival, departure, people: int = 1,
                        with_hotel: bool = True) -> float:
    # Gezinin bütün öğünleri (her öğün farklı bir restoranda, her birine bir yolculukla) ve otel
    # varsa her günün otelden çıkış/dönüş yolu için gereken en az para. Öğünler zorunludur:
    # bütçe buna yetmiyorsa plan kurulmaz, "en az X TL" denir.
    meals = [m for day in trip_meals(data, arrival, departure) for m in day]
    restaurants = [n for n in data.nodes if n.get("meal")]
    total = (cheapest_meal_fees(restaurants, meals) * people
             + len(meals) * leg_reserve(data, people))
    if with_hotel:
        total += hotel_legs_budget(data, arrival, departure, people)
    return round(total, 2)


class _Trial:
    # Tek bir LAMBDA/MU denemesinin durumu
    def __init__(self, data, scores, meal_scores, budget, people, lam, mu, base):
        self.data, self.scores, self.meal_scores = data, scores, meal_scores
        self.budget, self.people, self.lam, self.mu, self.base = budget, people, lam, mu, base
        self.sights = [n for n in data.nodes if n["node_id"] in scores]
        self.meal_nodes = [n for n in data.nodes if n["node_id"] in meal_scores]
        self.visited: set[str] = set()
        self.spent = {"sightseeing_try": 0.0, "meal_try": 0.0, "taxi_try": 0.0, "transit_try": 0.0}
        self.total_score = 0.0
        self.travel_min = 0.0
        self.warnings: list[str] = []
        # Gelecek öğünler için ayrılan para: kalan her öğün için o öğüne uygun en ucuz
        # yemek mekânının ücreti + oraya bir toplu taşıma yolculuğu (bilet + aktarma).
        # Sonraki günlerin otelden çıkış ve otele dönüş yolları için de pay ayrılır
        # (build_plan her günden önce kalan gün sayısını yazar). Böylece para önce gezi
        # yerlerine ve yollara harcanıp öğünlere yetmemezlik olmaz (öğünler önceliklidir).
        # Her restoran en fazla bir kez kullanılabildiği için pay, henüz gidilmemiş FARKLI
        # restoranların en ucuzlarıyla hesaplanır (cheapest_meal_fees).
        self.day_leg = leg_reserve(data, people)
        self.meal_nodes.sort(key=lambda n: n["fee_try"])
        self.meals_left: list[str] = []
        self.future_day_legs = 0
        self.pending_today: list[str] = []
        self._reserve_cache: dict = {}
        self.meal_cap = None            # yemek ücretleri için üst sınır (TL) | None
        self.cap_on = True              # öğün payla bulunamazsa pay geçici olarak kapatılır
        self.rho = 0.0                  # bölge merkezine uzaklık cezası (km başına)
        self.center = None              # bugünün bölge merkezi (enlem, boylam) | None

    def meal_reserve(self, skip_one: str | None = None) -> float:
        # Kalan öğünler için ayrılması gereken para (skip_one: şu an planlanan öğün hariç):
        # her öğün için gidilmemiş farklı bir restoran + oraya bir yolculuk; sonraki günlerin
        # otel yolları
        left = list(self.meals_left)
        if skip_one in left:
            left.remove(skip_one)
        return (self.meal_fee_reserve(skip_one) + len(left) * self.day_leg
                + self.future_day_legs * self.day_leg)

    def meal_fee_reserve(self, skip_one: str | None = None) -> float:
        # Kalan öğünlerin yalnızca yemek ücreti payı (gidilmemiş farklı en ucuz restoranlar)
        key = (len(self.visited), self.meals_left.count("lunch"), self.meals_left.count("dinner"),
               skip_one)
        if key not in self._reserve_cache:
            left = list(self.meals_left)
            if skip_one in left:
                left.remove(skip_one)
            free = (r for r in self.meal_nodes if r["node_id"] not in self.visited)
            self._reserve_cache[key] = cheapest_meal_fees(free, left) * self.people
        return self._reserve_cache[key]

    def meal_fits_cap(self, entry: float, meal: str) -> bool:
        # Yemek payı (meal_cap) varsa: bu öğün + kalan öğünlerin en ucuz payı payı aşmamalı
        if self.meal_cap is None or not self.cap_on:
            return True
        return (self.spent["meal_try"] + entry + self.meal_fee_reserve(skip_one=meal)
                <= self.meal_cap + 1e-6)

    def return_money(self, back: dict | None, meal: str | None) -> float:
        # Gün sonunda otele dönüş için ayrılan para. Bu durak günün son öğününden sonra ise
        # dönüş buradan olur (gerçek ücret); bugün hâlâ öğün varsa dönüş son restorandan olacağı
        # için bir yolculuk payı ayrılır.
        if not self.base:
            return 0.0
        today_left = list(self.pending_today)
        if meal in today_left:
            today_left.remove(meal)
        if today_left:
            return self.day_leg
        return back["fee_try"] if back else 0.0

    def spent_total(self) -> float:
        return sum(self.spent.values())

    def _go(self, src, dst, when, cheap=False):
        # Ulaşım ayağı; cheap=True ise taksi yerine toplu taşıma (para darken öğün ve dönüş için)
        if cheap:
            return self.data.transport_fn(src, dst, self.people, at=when, cheap=True)
        return self.data.transport_fn(src, dst, self.people, at=when)

    def _evaluate(self, n, current, t, end, weekday, meal=None, deadline=None, leave=None,
                  cheap=False):
        # Adayı dener; uygunsa (değer, ayrıntılar) döner, değilse None.
        # leave: önceki yerden çıkış saati (trafik katsayısı için; yemek beklerken t ileri alınsa
        # da yola çıkış saati önceki durağın bitişi sayılır, doğrulama da böyle hesaplar)
        window = self.data.opening(n["node_id"], weekday)
        if window is None:
            return None
        depart = t if leave is None else leave
        tr = self._go(current, n, (weekday, depart), cheap) if current else None
        travel = tr["duration_min"] if tr else 0
        begin = max(t + travel, window[0])
        if meal:
            ms, me = self.data.meal_window(meal)
            begin = max(begin, ms)
            if begin > me:
                return None
        finish = begin + n["visit_duration_min"]
        if finish > window[1]:
            return None
        if deadline is not None and finish > deadline:
            return None                    # sonraki yemeğe yetişilemez
        back = self._go(n, self.base, (weekday, finish), cheap) if self.base else None
        if finish + (back["duration_min"] if back else 0) > end:
            return None                    # gün bitmeden (otele dönüş dahil) bitmiyor
        entry = n["fee_try"] * self.people
        if meal and not self.meal_fits_cap(entry, meal):
            return None                    # yemek payını aşıyor
        leg_fee = tr["fee_try"] if tr else 0.0
        back_fee = self.return_money(back, meal)
        reserve = self.meal_reserve(skip_one=meal)
        if self.spent_total() + entry + leg_fee + back_fee + reserve > self.budget + 1e-6:
            return None                    # bütçeyi (ya da sonraki öğünlerin payını) aşıyor
        score = (self.meal_scores if meal else self.scores)[n["node_id"]]
        value = score - self.lam * (begin - t) / 60 - self.mu * (entry + leg_fee) / COST_UNIT_TRY
        if self.center is not None and not meal and self.rho:
            value -= self.rho * haversine_m(*self.center, *node_point(n)) / 1000
        return value, (n, tr, begin, finish, entry, score)

    def _meal_reachable(self, n, finish, meal, weekday, end, spent_extra) -> bool:
        # Öğün önceliği: n gezildikten sonra (finish) sıradaki öğün için gerçekten gidilebilecek
        # en az bir restoran kalıyor mu? Restoran açık olmalı, öğün penceresinde başlamalı,
        # yemekten sonra gün bitmeden otele dönülebilmeli ve parası (yolu dahil) kalmalı.
        # Böylece hiçbir gezi yeri bir öğünü kaçırtamaz.
        ms, me = self.data.meal_window(meal)
        money = (self.budget - self.spent_total() - spent_extra
                 - self.meal_reserve(skip_one=meal) + 1e-6)
        for r in self.meal_nodes:
            if r["node_id"] in self.visited or r["meal"] not in (meal, "both"):
                continue
            window = self.data.opening(r["node_id"], weekday)
            if window is None:
                continue
            for cheap in (False, True):
                tr = self._go(n, r, (weekday, finish), cheap)
                begin = max(finish + tr["duration_min"], window[0], ms)
                done = begin + r["visit_duration_min"]
                if begin > me or done > window[1]:
                    continue
                back = self._go(r, self.base, (weekday, done), cheap) if self.base else None
                if done + (back["duration_min"] if back else 0) > end:
                    continue
                cost = r["fee_try"] * self.people + tr["fee_try"] + self.return_money(back, meal)
                if cost <= money:
                    return True
        return False

    def _meal_fits_day(self, meal, weekday, start, end) -> bool:
        # Varış/ayrılış saatlerine göre bu öğüne o gün hiç zaman var mı (otelden çıkıp yiyip
        # gün bitmeden otele dönülebilen en az bir açık restoran)? Yoksa öğün "eksik" sayılmaz.
        ms, me = self.data.meal_window(meal)
        for r in self.meal_nodes:
            if r["meal"] not in (meal, "both"):
                continue
            window = self.data.opening(r["node_id"], weekday)
            if window is None:
                continue
            go = self._go(self.base, r, (weekday, start))
            begin = max(start + go["duration_min"], window[0], ms)
            done = begin + r["visit_duration_min"]
            if begin > me or done > window[1]:
                continue
            if done + self._go(r, self.base, (weekday, done))["duration_min"] <= end:
                return True
        return False

    def _add_leg(self, tr):
        if tr:
            key = "taxi_try" if tr["mode"] == "taxi" else "transit_try" if tr["mode"] == "transit" else None
            if key:
                self.spent[key] += tr["fee_try"]
            self.travel_min += tr["duration_min"]

    def plan_day(self, day: date, start: int, end: int) -> dict:
        stops = []
        if end - start < MIN_DAY_WINDOW:
            return {"date": day.isoformat(), "stops": [], "return_transport": None, "back_time": None}
        weekday = day.weekday()
        current, t = self.base, start
        leave = start
        pending = needed_meals(self.data, start, end)
        self.pending_today = pending              # aynı liste: öğün eklendikçe/atlandıkça güncel
        if self.base:
            for m in list(pending):
                if not self._meal_fits_day(m, weekday, start, end):
                    pending.remove(m)
                    if m in self.meals_left:
                        self.meals_left.remove(m)
                    self.warnings.append(f"{day.isoformat()}: {MEAL_TR[m]} plana konmadı; varış "
                                         "ya da ayrılış saati yemeğe zaman bırakmıyor.")
        sight_count = 0
        while True:
            due = next((m for m in pending if t >= self.data.meal_window(m)[0] - MEAL_LEAD_MIN), None)
            if due is None and pending and sight_count >= MAX_STOPS_PER_DAY:
                due = pending[0]           # gezi sınırı doldu; sıradaki yemeği bekle
            best = None
            if due:
                pool = [n for n in self.meal_nodes if n["node_id"] not in self.visited
                        and n["meal"] in (due, "both")]
                # Önce yemek payı içinde, para darsa taksi yerine toplu taşımayla; yine olmuyorsa
                # öğün paydan önemli olduğu için pay aşılarak (bütçe yine aşılmaz)
                for cheap, cap_on in ((False, True), (True, True), (False, False), (True, False)):
                    self.cap_on = cap_on
                    for n in pool:
                        r = self._evaluate(n, current, t, end, weekday, meal=due, leave=leave,
                                           cheap=cheap)
                        if r and (best is None or r[0] > best[0]):
                            best = r
                    if best is not None:
                        break
                self.cap_on = True
                if best is None:
                    pending.remove(due)
                    if due in self.meals_left:
                        self.meals_left.remove(due)
                    self.warnings.append(f"{day.isoformat()}: {MEAL_TR[due]} için saatlere ve "
                                         "bütçeye uyan bir yer bulunamadı.")
                    continue
            else:
                if sight_count >= MAX_STOPS_PER_DAY:
                    break
                deadline = None
                if pending:
                    # Sıradaki yemeğe, penceresi kapanmadan yetişilecek şekilde bitmeli
                    deadline = self.data.meal_window(pending[0])[1] - MEAL_SLACK_MIN
                options = []
                for n in self.sights:
                    if n["node_id"] in self.visited:
                        continue
                    r = self._evaluate(n, current, t, end, weekday, deadline=deadline, leave=leave)
                    if r:
                        options.append(r)
                # En değerliden başlayarak, sonrasında sıradaki öğüne yetişilebilen ilk yer seçilir
                # (öğünler gezi yerlerinden önceliklidir)
                options.sort(key=lambda r: r[0], reverse=True)
                for r in options:
                    n, tr, _, finish, entry, _ = r[1]
                    if not pending or self._meal_reachable(
                            n, finish, pending[0], weekday, end,
                            entry + (tr["fee_try"] if tr else 0.0)):
                        best = r
                        break
                if best is None:
                    if pending:
                        # Uygun gezi yeri kalmadı ama yemek var: yemek moduna geç
                        t = max(t, self.data.meal_window(pending[0])[0] - MEAL_LEAD_MIN)
                        continue
                    break
            _, (n, tr, begin, finish, entry, score) = best
            self.visited.add(n["node_id"])
            self._add_leg(tr)
            kind = "meal" if due else "sight"
            self.spent["meal_try" if due else "sightseeing_try"] += entry
            self.total_score += score
            if due:
                pending.remove(due)
                if due in self.meals_left:
                    self.meals_left.remove(due)
            else:
                sight_count += 1
            stops.append({
                "node_id": n["node_id"], "name": n["name"], "kind": kind, "meal": due,
                "start_time": _hhmm(begin), "end_time": _hhmm(finish),
                "fee_try": round(entry, 2), "transport": tr,
                "score": score, "node_type": n["node_type"],
                "category": n["category"], "hint": n.get("hint"),
            })
            current, t = n, finish
            leave = finish
        ret, back_time = None, None
        if stops and self.base:
            ret = self._go(current, self.base, (weekday, t))
            if self.spent_total() + ret["fee_try"] > self.budget + 1e-6:
                ret = self._go(current, self.base, (weekday, t), cheap=True)   # para darsa
            self._add_leg(ret)
            back_time = _hhmm(t + ret["duration_min"])
        return {"date": day.isoformat(), "stops": stops, "return_transport": ret,
                "back_time": back_time}

    def result(self, days) -> dict:
        cost = {k: round(v, 2) for k, v in self.spent.items()}
        cost["total_try"] = round(sum(self.spent.values()), 2)
        return {"days": days, "cost": cost, "total_score": round(self.total_score, 4),
                "travel_min": round(self.travel_min), "warnings": list(self.warnings)}


def node_point(n: dict) -> tuple[float, float]:
    # Düğümün temsil noktası (tip 2'de başlangıç ile bitişin ortası)
    return (n["start_lat"] + n["end_lat"]) / 2, (n["start_lon"] + n["end_lon"]) / 2


def day_centers(data: CityData, scores: dict, windows) -> list:
    # Günlere bölme (kümeleme): en uygun gezi yerleri, aktif gün sayısı kadar bölgeye ayrılır
    # (puan ağırlıklı k-ortalamalar). Her güne bir bölge merkezi düşer; planlayıcı o gün
    # merkezden uzak yerleri cezalandırır. Böylece birbirine yakın yerler aynı güne toplanır.
    # Uzun günlere toplam puanı yüksek bölgeler verilir. Döner: her pencere için merkez | None
    active = [i for i, (_, s, e) in enumerate(windows) if e - s >= MIN_DAY_WINDOW]
    k = len(active)
    if k == 0 or not scores:
        return [None] * len(windows)
    nodes = {n["node_id"]: n for n in data.nodes}
    top = sorted(scores, key=lambda nid: (-scores[nid], nid))[:CLUSTER_CANDIDATES_PER_DAY * k]
    pts = [(node_point(nodes[nid]), scores[nid]) for nid in top]
    # Başlangıç merkezleri: en uygun yer, sonra seçilmişlere en uzak olanlar (deterministik)
    centers = [pts[0][0]]
    while len(centers) < min(k, len(pts)):
        far = max(pts, key=lambda p: min(haversine_m(*p[0], *c) for c in centers) * p[1])
        centers.append(far[0])
    groups = []
    for _ in range(15):
        groups = [[] for _ in centers]
        for p, w in pts:
            j = min(range(len(centers)), key=lambda j: haversine_m(*p, *centers[j]))
            groups[j].append((p, w))
        new = [(sum(p[0] * w for p, w in g) / sum(w for _, w in g),
                sum(p[1] * w for p, w in g) / sum(w for _, w in g)) if g else c
               for g, c in zip(groups, centers)]
        if new == centers:
            break
        centers = new
    weight = [sum(w for _, w in g) for g in groups]
    order = sorted(range(len(centers)), key=lambda j: -weight[j])
    days_by_len = sorted(active, key=lambda i: -(windows[i][2] - windows[i][1]))
    out = [None] * len(windows)
    for rank, i in enumerate(days_by_len):
        out[i] = centers[order[rank % len(order)]]
    return out


def plan_key(plan: dict) -> tuple:
    # Denemeleri karşılaştırma ölçüsü: toplam uygunluk - yol ve taksi cezası; eşitse ucuz olan
    return (round(plan["total_score"]
                  - TRAVEL_PENALTY * plan["travel_min"] / 60
                  - TAXI_PENALTY * plan["cost"]["taxi_try"] / COST_UNIT_TRY, 6),
            -plan["cost"]["total_try"])


def build_plan(profile, sightseeing_budget: float, arrival, departure,
               exclude: Iterable[str] = (), *, city: str | None = None, people: int = 1,
               data: CityData | None = None, conn: sqlite3.Connection | None = None,
               base: dict | None = None, improve: bool = True,
               meal_cap: float | None = None) -> dict:
    # Gezi planı kurar. `data` verilmezse `city` için veritabanından yüklenir.
    # improve=True ise açgözlü plan, yerel aramayla iyileştirilir (planner/improve.py).
    # meal_cap: yemek ücretlerinin toplamı için üst sınır (bütçe payı); None = sınır yok.
    p = normalize_profile(profile)
    arrival, departure = _to_datetime(arrival), _to_datetime(departure)
    if departure <= arrival:
        raise ValueError("Ayrılış, varıştan sonra olmalı")
    if sightseeing_budget < 0:
        raise ValueError("Gezi bütçesi negatif olamaz")
    if people < 1:
        raise ValueError("Kişi sayısı en az 1 olmalı")
    if data is None:
        if city is None:
            raise ValueError("city ya da data verilmeli")
        data = load_city_data(city, conn)

    exclude = set(exclude)
    scores = {n["node_id"]: suitability(p, n) for n in data.nodes
              if n["node_id"] not in exclude and not n.get("meal")}
    scores = {k: v for k, v in scores.items() if v >= MIN_SCORE}
    meal_scores = {n["node_id"]: suitability(p, n) for n in data.nodes
                   if n["node_id"] not in exclude and n.get("meal")}
    windows = day_windows(arrival, departure, data.settings)

    centers = day_centers(data, scores, windows)

    # Her ağırlık üçlüsü (zaman, para, bölge) için ayrı plan kurulur; toplam puandan yol ve taksi
    # cezası düşülür, eşitlikte daha ucuz olan seçilir
    best = None
    for rho in CLUSTER_WEIGHTS:
        for lam, mu in TRIALS:
            trial = _Trial(data, scores, meal_scores, sightseeing_budget, people, lam, mu, base)
            trial.rho = rho
            trial.meal_cap = meal_cap
            trial.meals_left = [m for _, s, e in windows if e - s >= MIN_DAY_WINDOW
                                for m in needed_meals(data, s, e)]
            active = [e - s >= MIN_DAY_WINDOW for _, s, e in windows]
            days = []
            for i, w in enumerate(windows):
                trial.future_day_legs = 2 * sum(active[i + 1:]) if base else 0
                trial.center = centers[i]
                days.append(trial.plan_day(*w))
            candidate = trial.result(days)
            key = plan_key(candidate)
            if best is None or key > best[0]:
                best = (key, candidate)
    plan = best[1]
    if improve and any(d["stops"] for d in plan["days"]):
        from planner.improve import improve_plan
        plan = improve_plan(plan, sightseeing_budget, windows, data=data, scores=scores,
                            meal_scores=meal_scores, people=people, base=base,
                            travel_penalty=TRAVEL_PENALTY, meal_cap=meal_cap)

    if not any(d["stops"] for d in plan["days"]):
        plan["warnings"].append(
            "Bu tarih aralığında açık, zevkinize uyan ve bütçeye sığan bir yer bulunamadı.")
    return plan


def trip_cost(days: list[dict]) -> dict:
    # Gün listesinden gezi maliyetini yeniden hesaplar (giriş, yemek, taksi, toplu taşıma)
    spent = {"sightseeing_try": 0.0, "meal_try": 0.0, "taxi_try": 0.0, "transit_try": 0.0}
    for d in days:
        legs = [s.get("transport") for s in d["stops"]] + [d.get("return_transport")]
        for s in d["stops"]:
            spent["meal_try" if s.get("kind") == "meal" else "sightseeing_try"] += s["fee_try"]
        for tr in legs:
            if tr and tr["mode"] in ("taxi", "transit"):
                spent[f"{tr['mode']}_try"] += tr["fee_try"]
    cost = {k: round(v, 2) for k, v in spent.items()}
    cost["total_try"] = round(sum(spent.values()), 2)
    return cost


def _travel_min(days: list[dict]) -> int:
    legs = [s.get("transport") for d in days for s in d["stops"]] + \
           [d.get("return_transport") for d in days]
    return sum(tr["duration_min"] for tr in legs if tr)


def replace_stop(days: list[dict], node_id: str, profile, sightseeing_budget: float,
                 arrival, departure, exclude: Iterable[str] = (), *, data: CityData,
                 people: int = 1, base: dict | None = None) -> dict | None:
    # "Bu yeri çıkar" (A6): planın geri kalanına dokunmadan yalnızca o durağı değiştirir.
    #   * Yemek durağı -> aynı öğüne uygun başka bir yemek mekânı
    #   * Gezi durağı  -> başka bir gezi yeri; sığan yoksa durak boş bırakılır (serbest zaman)
    # Diğer günler, otel ve o günün diğer durakları (yer ve sıra) değişmez; yalnızca boşluğa
    # giriş ve çıkış yolu yeniden hesaplanır. Yeni durak sonraki durağa yetişmiyorsa sonraki
    # durakların saati gerektiği kadar ileri kayar (açılış saati, öğün penceresi ve gün sonu
    # içinde kalmak şartıyla). Toplam gezi maliyeti bütçeyi aşmamalı. Adaylar arasından
    # uygunluk puanı yüksek, yol süresi, taksi parası ve kayma az olan seçilir.
    #
    # Hiçbir aday sığmazsa (ve gezi durağı boş da bırakılamıyorsa) yalnızca o gün yeniden
    # kurulur; diğer günler ve otel yine değişmez.
    #
    # Döner: {'days', 'removed': eski durak, 'added': yeni durak | None, 'date',
    #         'day_rebuilt': True (yalnızca o gün yeniden kurulduysa)}
    #        Bunların hiçbiri olmuyorsa None (o zaman plan baştan kurulmalı).
    loc = next(((di, si) for di, d in enumerate(days)
                for si, s in enumerate(d["stops"]) if s["node_id"] == node_id), None)
    if loc is None:
        return None
    di, si = loc
    day = days[di]
    stops = day["stops"]
    old = stops[si]
    weekday = date.fromisoformat(day["date"]).weekday()
    windows = {d.isoformat(): (s, e) for d, s, e in
               day_windows(_to_datetime(arrival), _to_datetime(departure), data.settings)}
    day_start, day_end = windows[day["date"]]
    nodes = {n["node_id"]: n for n in data.nodes}

    prev = nodes[stops[si - 1]["node_id"]] if si > 0 else base
    ready = parse_time(stops[si - 1]["end_time"]) if si > 0 else day_start
    p = normalize_profile(profile)
    exclude = set(exclude) | {node_id}
    in_plan = {s["node_id"] for d in days for s in d["stops"]}
    meal = old.get("meal") if old.get("kind") == "meal" else None

    def with_gap(new_stop: dict | None, finish: int):
        # Durağı new_stop ile değiştirir (None ise boş bırakır). Sonraki durakların yeri ve
        # sırası aynı kalır; yetişilemiyorsa saatleri gerektiği kadar ileri kaydırılır
        # (açılış saati, öğün penceresi ve gün sonu yine kontrol edilir).
        # Döner: (yeni günler, kaydırılan toplam dakika) | None
        new_stops = [dict(s) for s in stops]
        if new_stop is None:
            del new_stops[si]
            cur, t, j = prev, finish, si
        else:
            new_stops[si] = new_stop
            cur, t, j = nodes[new_stop["node_id"]], finish, si + 1
        shift = 0
        for k in range(j, len(new_stops)):
            s = new_stops[k]
            n = nodes[s["node_id"]]
            leg = data.transport_fn(cur, n, people, at=(weekday, t)) if cur else None
            begin0 = parse_time(s["start_time"])
            begin = max(begin0, t + (leg["duration_min"] if leg else 0))
            if begin > begin0:
                window = data.opening(n["node_id"], weekday)
                if s.get("kind") == "meal" and begin > data.meal_window(s["meal"])[1]:
                    return None
                if begin + n["visit_duration_min"] > window[1]:
                    return None
                shift += begin - begin0
            new_stops[k] = {**s, "transport": leg, "start_time": _hhmm(begin),
                            "end_time": _hhmm(begin + n["visit_duration_min"])}
            cur, t = n, begin + n["visit_duration_min"]
            if begin == begin0:
                break                              # bundan sonrası hiç değişmiyor
        new_day = {**day, "stops": new_stops}
        if not new_stops:
            return None                            # gün tamamen boşalmasın
        last_end = parse_time(new_stops[-1]["end_time"])
        if base:
            ret = data.transport_fn(nodes[new_stops[-1]["node_id"]], base, people,
                                     at=(weekday, last_end))
            if last_end + ret["duration_min"] > day_end:
                return None
            new_day["return_transport"] = ret
            new_day["back_time"] = _hhmm(last_end + ret["duration_min"])
        elif last_end > day_end:
            return None
        new_days = [dict(d) for d in days]
        new_days[di] = new_day
        if trip_cost(new_days)["total_try"] > sightseeing_budget + 1e-6:
            return None
        return new_days, shift

    def penalty(new_days: list[dict], shift: int) -> float:
        # Yolda geçen süre, taksi parası ve diğer durakların kayması cezalandırılır
        return (TRAVEL_PENALTY * (_travel_min(new_days) + shift) / 60
                + TAXI_PENALTY * trip_cost(new_days)["taxi_try"] / COST_UNIT_TRY)

    if meal:
        pool = [n for n in data.nodes if n.get("meal") in (meal, "both")]
    else:
        pool = [n for n in data.nodes if not n.get("meal")]
    best = None
    for n in pool:
        if n["node_id"] in exclude or n["node_id"] in in_plan:
            continue
        score = suitability(p, n)
        if not meal and score < MIN_SCORE:
            continue
        window = data.opening(n["node_id"], weekday)
        if window is None:
            continue
        leg_in = data.transport_fn(prev, n, people, at=(weekday, ready)) if prev else None
        begin = max(ready + (leg_in["duration_min"] if leg_in else 0), window[0])
        if meal:
            ms, me = data.meal_window(meal)
            begin = max(begin, ms)
            if begin > me:
                continue
        finish = begin + n["visit_duration_min"]
        if finish > window[1]:
            continue
        new_stop = {
            "node_id": n["node_id"], "name": n["name"], "kind": old["kind"], "meal": meal,
            "start_time": _hhmm(begin), "end_time": _hhmm(finish),
            "fee_try": round(n["fee_try"] * people, 2), "transport": leg_in,
            "score": score, "node_type": n["node_type"], "category": n["category"],
            "hint": n.get("hint"),
        }
        res = with_gap(new_stop, finish)
        if res is None:
            continue
        new_days, shift = res
        key = (round(score - penalty(new_days, shift), 6), -trip_cost(new_days)["total_try"])
        if best is None or key > best[0]:
            best = (key, new_days, new_stop)
    if best:
        return {"days": best[1], "removed": old, "added": best[2], "date": day["date"]}

    if not meal:
        # Gezi durağı: yerine bir şey sığmıyorsa boş bırakılır (önceki noktadan sonrakine gidilir)
        res = with_gap(None, ready)
        if res is not None:
            return {"days": res[0], "removed": old, "added": None, "date": day["date"]}

    # Son çare: yalnızca o gün yeniden kurulur (otel ve diğer günler aynı kalır). Gün eskisinden
    # daha az öğün içeriyorsa kabul edilmez; o zaman çağıran planı baştan kurar.
    redone = _replan_day(days, di, p, sightseeing_budget, day_start, day_end, exclude,
                         data=data, people=people, base=base)
    if redone is None:
        return None
    meals_before = sorted(s["meal"] for s in stops if s.get("kind") == "meal")
    meals_after = sorted(s["meal"] for s in redone["stops"] if s.get("kind") == "meal")
    if meals_after != meals_before or not redone["stops"]:
        return None
    new_days = [dict(d) for d in days]
    new_days[di] = redone
    return {"days": new_days, "removed": old, "added": None, "date": day["date"],
            "day_rebuilt": True}


def _replan_day(days: list[dict], di: int, profile: dict, sightseeing_budget: float,
                start: int, end: int, exclude: set, *, data: CityData, people: int,
                base: dict | None) -> dict | None:
    # Bir günü, diğer günlerin harcaması ve yerleri sabit tutularak yeniden kurar
    others = [d for i, d in enumerate(days) if i != di]
    budget = sightseeing_budget - trip_cost(others)["total_try"]
    used = {s["node_id"] for d in others for s in d["stops"]}
    scores = {n["node_id"]: suitability(profile, n) for n in data.nodes
              if n["node_id"] not in exclude and not n.get("meal")}
    scores = {k: v for k, v in scores.items() if v >= MIN_SCORE}
    meal_scores = {n["node_id"]: suitability(profile, n) for n in data.nodes
                   if n["node_id"] not in exclude and n.get("meal")}
    day = date.fromisoformat(days[di]["date"])
    best = None
    for lam, mu in TRIALS:
        trial = _Trial(data, scores, meal_scores, budget, people, lam, mu, base)
        trial.visited = set(used)
        trial.meals_left = needed_meals(data, start, end) if end - start >= MIN_DAY_WINDOW else []
        result = trial.plan_day(day, start, end)
        key = (round(trial.total_score - TRAVEL_PENALTY * trial.travel_min / 60
                     - TAXI_PENALTY * trial.spent["taxi_try"] / COST_UNIT_TRY, 6),
               -trial.spent_total())
        if best is None or key > best[0]:
            best = (key, result)
    return best[1] if best else None


MODE_TR = {"walk": "yürüme", "transit": "toplu taşıma", "taxi": "taksi"}


def plan_to_text(plan: dict) -> str:
    # Hata ayıklama için okunur çıktı
    lines = []
    for d in plan["days"]:
        lines.append(f"== {d['date']} ==")
        for s in d["stops"]:
            tr = s["transport"]
            leg = f"  [{MODE_TR[tr['mode']]} {tr['duration_min']} dk, {tr['fee_try']:.0f} TL]" if tr else ""
            icon = "🍽 " if s.get("kind") == "meal" else ""
            lines.append(f"  {s['start_time']}-{s['end_time']}  {icon}{s['name']} "
                         f"({s['fee_try']:.0f} TL, uygunluk {s['score']:.2f}){leg}")
        r = d.get("return_transport")
        if r:
            lines.append(f"  -> otele dönüş {d['back_time']} [{MODE_TR[r['mode']]} "
                         f"{r['duration_min']} dk, {r['fee_try']:.0f} TL]")
    c = plan["cost"]
    lines.append(f"Giriş {c['sightseeing_try']:.0f} + yemek {c['meal_try']:.0f} + taksi "
                 f"{c['taxi_try']:.0f} + toplu taşıma {c['transit_try']:.0f} = {c['total_try']:.0f} TL")
    lines += [f"UYARI: {w}" for w in plan["warnings"]]
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Örnek gezi planı kurar (otelsiz)")
    ap.add_argument("--city", default="istanbul")
    ap.add_argument("--profile", default="3,4,2,3,3",
                    help="nature,history,adventure,relaxation,crowd")
    ap.add_argument("--budget", type=float, default=5000)
    ap.add_argument("--arrival", default="2026-12-12T10:30")
    ap.add_argument("--departure", default="2026-12-14T18:00")
    ap.add_argument("--exclude", default="", help="virgülle ayrılmış node_id'ler")
    ap.add_argument("--people", type=int, default=1)
    a = ap.parse_args()
    result = build_plan([int(x) for x in a.profile.split(",")], a.budget, a.arrival, a.departure,
                        [x for x in a.exclude.split(",") if x], city=a.city, people=a.people)
    print(plan_to_text(result))
