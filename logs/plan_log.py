# A7 — Plan kayıtları.
#
# Her plan (girdi, çıktı, hesaplama süresi) plan_log tablosuna yazılır.
# Kullanıcı testi analizi için CSV'ye dökülebilir:
#
#     python -m logs.plan_log --csv plan_logs.csv
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import uuid
from datetime import datetime

from data.database import create

PROFILE_KEYS = ("nature", "history", "adventure", "relaxation", "crowd")


def _to_json(x) -> str:
    # Türkçe karakterler bozulmasın, datetime gibi tipler metne çevrilsin
    return json.dumps(x, ensure_ascii=False, default=str)


def save_plan(conn: sqlite3.Connection, inputs: dict, plan: dict, duration_sec: float) -> str:
    plan_id = plan.get("plan_id") or uuid.uuid4().hex[:12]
    cost = plan.get("cost", {})
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO plan_log VALUES (?, ?, ?, ?, ?, ?, ?)",
            (plan_id, datetime.now().isoformat(timespec="seconds"), round(duration_sec, 3),
             inputs.get("budget_try"), cost.get("total_try"), _to_json(inputs), _to_json(plan)),
        )
    return plan_id


def export_csv(conn: sqlite3.Connection, path: str) -> int:
    # Her plan bir satır: özet sütunlar + tam JSON
    rows = conn.execute("SELECT * FROM plan_log ORDER BY created_at").fetchall()
    fields = ["plan_id", "created_at", "duration_sec", "city", "arrival", "departure", "people",
              "hotel_priority", *PROFILE_KEYS, "budget_try", "total_try", "stop_count",
              "inputs_json", "plan_json"]
    # utf-8-sig: Excel Türkçe karakterleri doğru göstersin diye BOM eklenir
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            inp, plan = json.loads(r["inputs_json"]), json.loads(r["plan_json"])
            profile = inp.get("profile") or {}
            if isinstance(profile, list):
                profile = dict(zip(PROFILE_KEYS, profile))
            w.writerow({
                "plan_id": r["plan_id"], "created_at": r["created_at"],
                "duration_sec": r["duration_sec"], "city": inp.get("city"),
                "arrival": inp.get("arrival"), "departure": inp.get("departure"),
                "people": inp.get("people"), "hotel_priority": inp.get("hotel_priority"),
                **{k: profile.get(k) for k in PROFILE_KEYS},
                "budget_try": r["budget_try"], "total_try": r["total_try"],
                "stop_count": sum(len(d["stops"]) for d in plan.get("days", [])),
                "inputs_json": r["inputs_json"], "plan_json": r["plan_json"],
            })
    return len(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Plan kayıtlarını CSV'ye döker")
    ap.add_argument("--csv", required=True)
    ap.add_argument("--db", default=None)
    a = ap.parse_args()
    print(f"{export_csv(create(a.db), a.csv)} plan yazıldı: {a.csv}")
