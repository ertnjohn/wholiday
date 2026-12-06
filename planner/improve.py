# Planı iyileştirme (yerel arama). build_plan'ın açgözlü yöntemle kurduğu planı küçük
# değişikliklerle iyileştirir:
#
#   * Sırayı değiştir : gün içinde bir durağı başka bir sıraya taşı (geri dönüşleri düzeltir)
#   * Güne taşı       : bir gezi yerini başka bir güne taşı (yakın yerler aynı güne toplanır)
#   * Değiştir        : plandaki bir gezi yerini plan dışındaki bir yerle değiştir
#   * Ekle            : boşluk kaldıysa bir gezi yeri daha ekle
#   * Restoranı değiştir : aynı öğün için başka bir restoran (daha yakın / daha ucuz / daha uygun)
#
# upgrade_to_taxi: para artınca toplu taşıma yollarını taksiye çevirir (aşağıda).
#
# Her değişiklikten sonra değişen gün baştan zamanlanır (açılış saatleri, öğün pencereleri, yol
# süreleri, otele dönüş, gün sonu) ve toplam maliyet bütçeyle karşılaştırılır. Plan ancak
# kurallara uyuyorsa ve ölçü (plan_key: toplam uygunluk - yol cezası - taksi cezası) daha iyiyse
# kabul edilir; değilse geri alınır. Bu yüzden iyileştirme planı asla kötüleştiremez ve öğün
# sayısını azaltamaz (öğün durakları yalnızca aynı öğüne uygun bir restoranla değiştirilir).
# Değişiklik bulunamayınca ya da süre dolunca durur.
#
# Yöntem, literatürdeki "yapıcı sezgisel + yerel arama" yaklaşımıdır (Team Orienteering Problem
# with Time Windows için kullanılan Iterated Local Search ailesi). En iyiyi garanti etmez.
from __future__ import annotations

import time
from datetime import date

from data.node_loader import parse_time
from data.travel_matrix import haversine_m
from planner.build_plan import (COST_UNIT_TRY, HOTEL_ID, MAX_STOPS_PER_DAY, TAXI_PENALTY,
                                CityData, _hhmm, node_point, trip_cost)

TIME_LIMIT_SEC = 1.0      # iyileştirmeye ayrılan en fazla süre
CANDIDATES = 20           # her gün için denenen plan dışı gezi yeri / restoran sayısı


def _key(days: list[dict], travel_penalty: float) -> tuple:
    score = sum(s["score"] for d in days for s in d["stops"])
    legs = [s.get("transport") for d in days for s in d["stops"]] + \
           [d.get("return_transport") for d in days]
    travel = sum(tr["duration_min"] for tr in legs if tr)
    cost = trip_cost(days)
    return (round(score - travel_penalty * travel / 60
                  - TAXI_PENALTY * cost["taxi_try"] / COST_UNIT_TRY, 6), -cost["total_try"])


def schedule_day(day: dict, seq: list[tuple], *, data: CityData, nodes: dict, win: dict,
                 people: int, base: dict | None, score_of, taxi: frozenset = frozenset()
                 ) -> dict | None:
    # seq: [(node_id, kind, meal)] -> zamanlanmış gün; kurallara uymuyorsa None.
    # Zamanlama planlayıcı ve doğrulayıcıyla aynıdır: yola önceki durağın bitişinde çıkılır,
    # açılışı / öğün penceresini beklenir, ziyaret kapanmadan biter.
    # taxi: taksiyle gidilecek yollar {(nereden, nereye)}; otel HOTEL_ID ile gösterilir.
    start, end = win[day["date"]]
    weekday = date.fromisoformat(day["date"]).weekday()
    cur, t, stops = base, start, []
    for nid, kind, meal in seq:
        n = nodes[nid]
        window = data.opening(nid, weekday)
        if window is None:
            return None
        tr = (data.transport_fn(cur, n, people, at=(weekday, t),
                                taxi=(cur["node_id"], nid) in taxi) if cur else None)
        begin = max(t + (tr["duration_min"] if tr else 0), window[0])
        if meal:
            ms, me = data.meal_window(meal)
            begin = max(begin, ms)
            if begin > me:
                return None
        finish = begin + n["visit_duration_min"]
        if finish > window[1] or finish > end:
            return None
        stops.append({
            "node_id": nid, "name": n["name"], "kind": kind, "meal": meal,
            "start_time": _hhmm(begin), "end_time": _hhmm(finish),
            "fee_try": round(n["fee_try"] * people, 2), "transport": tr,
            "score": score_of(nid, kind),
            "node_type": n["node_type"], "category": n["category"], "hint": n.get("hint"),
        })
        cur, t = n, finish
    out = {**day, "stops": stops, "return_transport": None, "back_time": None}
    if base and stops:
        ret = data.transport_fn(cur, base, people, at=(weekday, t),
                                taxi=(cur["node_id"], base["node_id"]) in taxi)
        if t + ret["duration_min"] > end:
            return None
        out["return_transport"], out["back_time"] = ret, _hhmm(t + ret["duration_min"])
    return out


def _legs(day: dict) -> list[tuple]:
    # Günün yolları: (nereden, nereye, ulaşım). İlk durağın "nereden"i otel (ya da yok).
    out, prev = [], HOTEL_ID
    for s in day["stops"]:
        if s.get("transport"):
            out.append((prev, s["node_id"], s["transport"]))
        prev = s["node_id"]
    if day.get("return_transport"):
        out.append((prev, HOTEL_ID, day["return_transport"]))
    return out


def upgrade_to_taxi(plan: dict, extra_money: float, windows, *, data: CityData,
                    people: int = 1, base: dict | None = None) -> dict:
    # Para artınca toplu taşıma yolları taksiye çevrilir; amaç artan parayı az bırakmak.
    # extra_money: bu iş için harcanabilecek en fazla para. En çok zaman kazandıran yol önce
    # çevrilir (eşitse uzun süren). Taksi toplu taşımadan yavaşsa (trafik) çevrilmez.
    # Gün yeniden zamanlanır (sonraki duraklar erkene kayabilir); kurallara uymayan çevirme
    # yapılmaz. Duraklar ve sıraları değişmez.
    if extra_money <= 0:
        return plan
    nodes = {n["node_id"]: n for n in data.nodes}
    if base:
        nodes[HOTEL_ID] = base
    win = {d.isoformat(): (s, e) for d, s, e in windows}
    days = [dict(d) for d in plan["days"]]
    scores = {s["node_id"]: s["score"] for d in days for s in d["stops"]}
    taxi_sets = [frozenset() for _ in days]
    spent = 0.0

    def candidates():
        out = []
        for i, d in enumerate(days):
            weekday = date.fromisoformat(d["date"]).weekday()
            prev_end = {s["node_id"]: parse_time(s["end_time"]) for s in d["stops"]}
            for src, dst, tr in _legs(d):
                if tr["mode"] != "transit":
                    continue
                t = prev_end.get(src, win[d["date"]][0])
                taxi = data.transport_fn(nodes[src], nodes[dst], people, at=(weekday, t),
                                         taxi=True)
                saving = tr["duration_min"] - taxi["duration_min"]
                extra = taxi["fee_try"] - tr["fee_try"]
                if saving >= 0 and extra > 0:
                    out.append(((saving, tr["duration_min"]), i, (src, dst), extra))
        return sorted(out, reverse=True)

    for _, i, leg, extra in candidates():
        if spent + extra > extra_money + 1e-6:
            continue
        seq = [(s["node_id"], s["kind"], s.get("meal")) for s in days[i]["stops"]]
        before = trip_cost([days[i]])["total_try"]
        new = schedule_day(days[i], seq, data=data, nodes=nodes, win=win, people=people,
                           base=base, score_of=lambda nid, kind: scores[nid],
                           taxi=taxi_sets[i] | {leg})
        if new is None:
            continue
        cost = trip_cost([new])["total_try"] - before
        if spent + cost > extra_money + 1e-6:
            continue
        days[i], taxi_sets[i] = new, taxi_sets[i] | {leg}
        spent += cost
    if not spent:
        return plan
    legs = [s.get("transport") for d in days for s in d["stops"]] + \
           [d.get("return_transport") for d in days]
    return {**plan, "days": days, "cost": trip_cost(days),
            "travel_min": round(sum(tr["duration_min"] for tr in legs if tr)),
            "taxi_upgrade_try": round(spent, 2)}


def improve_plan(plan: dict, sightseeing_budget: float, windows, *, data: CityData,
                 scores: dict, meal_scores: dict, people: int = 1, base: dict | None = None,
                 travel_penalty: float, meal_cap: float | None = None,
                 time_limit: float = TIME_LIMIT_SEC) -> dict:
    nodes = {n["node_id"]: n for n in data.nodes}
    win = {d.isoformat(): (s, e) for d, s, e in windows}
    deadline = time.perf_counter() + time_limit

    def score_of(nid, kind):
        return meal_scores[nid] if kind == "meal" else scores[nid]

    def simulate(day: dict, seq: list[tuple]) -> dict | None:
        return schedule_day(day, seq, data=data, nodes=nodes, win=win, people=people, base=base,
                            score_of=score_of)

    def seq_of(day: dict) -> list[tuple]:
        return [(s["node_id"], s["kind"], s.get("meal")) for s in day["stops"]]

    days = [dict(d) for d in plan["days"]]
    best_key = _key(days, travel_penalty)

    def try_days(changed: dict[int, list[tuple]]) -> bool:
        # changed: {gün sırası: yeni dizi}. Kurallara uyuyor ve daha iyiyse uygular.
        nonlocal days, best_key
        new_days = list(days)
        for i, seq in changed.items():
            if sum(k == "sight" for _, k, _ in seq) > MAX_STOPS_PER_DAY:
                return False
            d = simulate(days[i], seq)
            if d is None or (not d["stops"] and days[i]["stops"]):
                return False
            new_days[i] = d
        cost = trip_cost(new_days)
        if cost["total_try"] > sightseeing_budget + 1e-6:
            return False
        if meal_cap is not None and cost["meal_try"] > max(meal_cap, trip_cost(days)["meal_try"]) + 1e-6:
            return False                   # yemek payını aşıyor (zaten aşılmışsa artırılmaz)
        key = _key(new_days, travel_penalty)
        if key > best_key:
            days, best_key = new_days, key
            return True
        return False

    def nearby(pool: dict, day: dict, used: set, weekday: int, meal: str | None = None) -> list:
        # Günün duraklarına yakın, o gün açık, planda olmayan en umut verici adaylar
        pts = [node_point(nodes[s["node_id"]]) for s in day["stops"]] or \
              ([(base["start_lat"], base["start_lon"])] if base else [])
        out = []
        for nid, sc in pool.items():
            n = nodes[nid]
            if nid in used or data.opening(nid, weekday) is None:
                continue
            if meal and n.get("meal") not in (meal, "both"):
                continue
            dist = min((haversine_m(*node_point(n), *p) for p in pts), default=0) / 1000
            out.append((sc - travel_penalty * dist / 15, nid))   # ~15 km/sa ile yol süresi
        out.sort(reverse=True)
        return [nid for _, nid in out[:CANDIDATES]]

    improved = True
    while improved and time.perf_counter() < deadline:
        improved = False
        used = {s["node_id"] for d in days for s in d["stops"]}
        for i, day in enumerate(days):
            if time.perf_counter() > deadline:
                break
            if not day["stops"]:
                continue
            seq = seq_of(day)
            weekday = date.fromisoformat(day["date"]).weekday()
            # 1. Sırayı değiştir
            for a in range(len(seq)):
                for b in range(len(seq)):
                    if a == b:
                        continue
                    s2 = seq[:a] + seq[a + 1:]
                    s2.insert(b, seq[a])
                    if try_days({i: s2}):
                        improved = True
                        break
                if improved:
                    break
            if improved:
                break
            # 2. Restoranı değiştir
            for a, (nid, kind, meal) in enumerate(seq):
                if kind != "meal":
                    continue
                for cand in nearby(meal_scores, day, used, weekday, meal):
                    if try_days({i: seq[:a] + [(cand, "meal", meal)] + seq[a + 1:]}):
                        improved = True
                        break
                if improved:
                    break
            if improved:
                break
            cands = nearby(scores, day, used, weekday)
            # 3. Değiştir
            for a, (nid, kind, meal) in enumerate(seq):
                if kind != "sight":
                    continue
                for cand in cands:
                    if try_days({i: seq[:a] + [(cand, "sight", None)] + seq[a + 1:]}):
                        improved = True
                        break
                if improved:
                    break
            if improved:
                break
            # 4. Ekle
            for cand in cands:
                for b in range(len(seq) + 1):
                    if try_days({i: seq[:b] + [(cand, "sight", None)] + seq[b:]}):
                        improved = True
                        break
                if improved:
                    break
            if improved:
                break
            # 5. Başka güne taşı
            for a, (nid, kind, meal) in enumerate(seq):
                if kind != "sight":
                    continue
                rest = seq[:a] + seq[a + 1:]
                for j, other in enumerate(days):
                    if j == i or not other["stops"]:
                        continue
                    oseq = seq_of(other)
                    for b in range(len(oseq) + 1):
                        if try_days({i: rest, j: oseq[:b] + [seq[a]] + oseq[b:]}):
                            improved = True
                            break
                    if improved:
                        break
                if improved:
                    break
            if improved:
                break

    legs = [s.get("transport") for d in days for s in d["stops"]] + \
           [d.get("return_transport") for d in days]
    return {**plan, "days": days, "cost": trip_cost(days),
            "total_score": round(sum(s["score"] for d in days for s in d["stops"]), 4),
            "travel_min": round(sum(tr["duration_min"] for tr in legs if tr))}
