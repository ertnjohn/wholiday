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
# Öğünler: öğle ve akşam yemeği penceresine gelindiğinde yalnızca yemek mekânları aday olur;
# yemek penceresinden önceki duraklar, yemeğe yetişilecek şekilde seçilir.
# Birkaç farklı LAMBDA/MU denenir; şu değeri en yüksek plan döndürülür:
#     toplam uygunluk - TRAVEL_PENALTY x yolda geçen saat - TAXI_PENALTY x (taksi / 1000 TL)
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Iterable, Sequence

from data.database import (WEEKDAYS, connect, get_city_settings, get_crossings, get_nodes,
                           get_travel_matrix)
from data.node_loader import parse_time, parse_time_range
from data.travel_matrix import haversine_m
from planner.scoring import normalize_profile, suitability
from planner.transport import make_transport_fn

# Sezgisel yöntemin denediği ağırlık çiftleri (LAMBDA: zaman cezası/saat, MU: para cezası)
TRIALS: Sequence[tuple[float, float]] = (
    (0.05, 0.0), (0.1, 0.0), (0.2, 0.0), (0.4, 0.0),
    (0.1, 0.3), (0.2, 0.3), (0.2, 0.6), (0.4, 0.6), (0.2, 1.0), (0.4, 1.0),
)
MIN_SCORE = 0.25        # bunun altındaki gezi yerleri hiç önerilmez (yemek mekânları hariç)
MIN_DAY_WINDOW = 30     # dakika; daha kısa günler boş geçilir
MAX_STOPS_PER_DAY = 6   # yorucu olmasın diye günlük gezi durağı sınırı (yemekler hariç)
TRAVEL_PENALTY = 0.15   # denemeler karşılaştırılırken yolda geçen her saat için ceza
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
            transport_fn = make_transport_fn(matrix, settings, get_crossings(conn, city))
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

    def spent_total(self) -> float:
        return sum(self.spent.values())

    def _evaluate(self, n, current, t, end, weekday, meal=None, deadline=None):
        # Adayı dener; uygunsa (değer, ayrıntılar) döner, değilse None
        window = self.data.opening(n["node_id"], weekday)
        if window is None:
            return None
        tr = self.data.transport_fn(current, n, self.people) if current else None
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
        back = self.data.transport_fn(n, self.base, self.people) if self.base else None
        if finish + (back["duration_min"] if back else 0) > end:
            return None                    # gün bitmeden (otele dönüş dahil) bitmiyor
        entry = n["fee_try"] * self.people
        leg_fee = tr["fee_try"] if tr else 0.0
        back_fee = back["fee_try"] if back else 0.0
        if self.spent_total() + entry + leg_fee + back_fee > self.budget + 1e-6:
            return None                    # bütçeyi aşıyor
        score = (self.meal_scores if meal else self.scores)[n["node_id"]]
        value = score - self.lam * (begin - t) / 60 - self.mu * (entry + leg_fee) / COST_UNIT_TRY
        return value, (n, tr, begin, finish, entry, score)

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
        pending = needed_meals(self.data, start, end)
        sight_count = 0
        while True:
            due = next((m for m in pending if t >= self.data.meal_window(m)[0] - MEAL_LEAD_MIN), None)
            if due is None and pending and sight_count >= MAX_STOPS_PER_DAY:
                due = pending[0]           # gezi sınırı doldu; sıradaki yemeği bekle
            best = None
            if due:
                pool = [n for n in self.meal_nodes if n["node_id"] not in self.visited
                        and n["meal"] in (due, "both")]
                for n in pool:
                    r = self._evaluate(n, current, t, end, weekday, meal=due)
                    if r and (best is None or r[0] > best[0]):
                        best = r
                if best is None:
                    pending.remove(due)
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
                for n in self.sights:
                    if n["node_id"] in self.visited:
                        continue
                    r = self._evaluate(n, current, t, end, weekday, deadline=deadline)
                    if r and (best is None or r[0] > best[0]):
                        best = r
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
        ret, back_time = None, None
        if stops and self.base:
            ret = self.data.transport_fn(current, self.base, self.people)
            self._add_leg(ret)
            back_time = _hhmm(t + ret["duration_min"])
        return {"date": day.isoformat(), "stops": stops, "return_transport": ret,
                "back_time": back_time}

    def result(self, days) -> dict:
        cost = {k: round(v, 2) for k, v in self.spent.items()}
        cost["total_try"] = round(sum(self.spent.values()), 2)
        return {"days": days, "cost": cost, "total_score": round(self.total_score, 4),
                "travel_min": round(self.travel_min), "warnings": list(self.warnings)}


def build_plan(profile, sightseeing_budget: float, arrival, departure,
               exclude: Iterable[str] = (), *, city: str | None = None, people: int = 1,
               data: CityData | None = None, conn: sqlite3.Connection | None = None,
               base: dict | None = None) -> dict:
    # Gezi planı kurar. `data` verilmezse `city` için veritabanından yüklenir.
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

    # Her ağırlık çifti için ayrı plan kurulur; toplam puandan yol ve taksi cezası düşülür,
    # eşitlikte daha ucuz olan seçilir
    best = None
    for lam, mu in TRIALS:
        trial = _Trial(data, scores, meal_scores, sightseeing_budget, people, lam, mu, base)
        candidate = trial.result([trial.plan_day(*w) for w in windows])
        key = (round(candidate["total_score"]
                     - TRAVEL_PENALTY * candidate["travel_min"] / 60
                     - TAXI_PENALTY * candidate["cost"]["taxi_try"] / COST_UNIT_TRY, 6),
               -candidate["cost"]["total_try"])
        if best is None or key > best[0]:
            best = (key, candidate)
    plan = best[1]

    if not any(d["stops"] for d in plan["days"]):
        plan["warnings"].append(
            "Bu tarih aralığında açık, zevkinize uyan ve bütçeye sığan bir yer bulunamadı.")
    return plan


def lowest_scoring_stop(plan: dict) -> str | None:
    # B5'in 'otele para yetmezse düğüm çıkar' döngüsü için: en düşük puanlı gezi durağı
    # (gezi durağı kalmadıysa yemek durağı)
    stops = [s for d in plan["days"] for s in d["stops"]]
    sights = [s for s in stops if s.get("kind") != "meal"]
    pool = sights or stops
    return min(pool, key=lambda s: s["score"])["node_id"] if pool else None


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
