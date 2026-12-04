# C4 — Düğüm puanı çıkarım scripti (bir kez, çevrimdışı çalışır).
#
# Her düğümün Google Haritalar yorumlarını alır, dil modelinden 5 kategori puanı
# (doğa, tarih, macera, dinlenme, kalabalık) ve kısa bir ipucu ÖNERİSİ ister ve
# Google Sheets'e yapıştırılacak bir CSV'ye yazar.
#
# Veritabanına DOĞRUDAN YAZMAZ: öneriler EM'ciler tarafından kontrol edilip
# düğüm tablosuna elle aktarılır (raporda: "düğüm verisi kullanıcı yorumlarından
# beslenerek hazırlanmış ve ekipçe doğrulanmıştır").
#
# Kullanım (SERPAPI_API_KEY ve ANTHROPIC_API_KEY gerekir):
#     python -m llm.node_scoring data/istanbul/nodes.csv --out puan_onerileri.csv
#     python -m llm.node_scoring data/istanbul/nodes.csv --out deneme.csv --limit 3
#
# Kota: düğüm başına 2 SerpApi araması (yer arama + yorumlar); 46 düğüm ~ 92 arama.
from __future__ import annotations

import argparse
import csv
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

import config
from data.database import DNA
from llm.client import LLMClient, LLMUnavailable, extract_json
from llm.review_summary import recent_reviews

DNA_TR = {"nature": "doğa", "history": "tarih", "adventure": "macera",
          "relaxation": "dinlenme", "crowd": "kalabalık"}


def _serpapi(params: dict) -> dict:
    key = config.get_secret("SERPAPI_API_KEY")
    if not key:
        raise RuntimeError("SERPAPI_API_KEY tanımlı değil")
    url = f"{config.SERPAPI_URL}?{urllib.parse.urlencode({**params, 'api_key': key})}"
    with urllib.request.urlopen(url, timeout=config.SERPAPI_TIMEOUT_SEC,
                                context=config.ssl_context()) as resp:
        payload = json.load(resp)
    if "error" in payload:
        raise RuntimeError(f"SerpApi hatası: {payload['error']}")
    return payload


def fetch_place_reviews(query: str) -> list[dict]:
    # 1) Google Haritalar'da yeri bul (data_id), 2) en yeni yorumlarını al
    found = _serpapi({"engine": "google_maps", "type": "search", "q": query, "hl": "tr"})
    place = found.get("place_results") or (found.get("local_results") or [None])[0]
    if not place or not place.get("data_id"):
        return []
    payload = _serpapi({"engine": "google_maps_reviews", "data_id": place["data_id"],
                        "sort_by": "newestFirst", "hl": "tr"})
    out = []
    for r in payload.get("reviews", []):
        text = r.get("snippet") or (r.get("extracted_snippet") or {}).get("original")
        if text:
            out.append({"date_text": r.get("iso_date") or r.get("date"),
                        "snippet": text, "rating": r.get("rating")})
    return out


SYSTEM_PROMPT = (
    "Bir tatil planlama uygulaması için gezilecek yerleri puanlıyorsun. Yalnızca verilen "
    "ziyaretçi yorumlarına ve yerin türüne dayan. Yanıtın sadece JSON olsun."
)


def build_prompt(node: dict, reviews: list[dict]) -> str:
    lines = "\n".join(f"- {r['snippet']}" for r in reviews[:15])
    return (
        f"Yer: {node['name']} (tür: {node['category']}, şehir: {node['city']})\n\n"
        f"Ziyaretçi yorumları:\n{lines}\n\n"
        "Bu yeri 1-5 arası tam sayılarla puanla:\n"
        "- nature: doğa ile ne kadar iç içe (1 = hiç, 5 = tamamen)\n"
        "- history: tarihi ve kültürel değeri\n"
        "- adventure: macera, hareket, keşif hissi\n"
        "- relaxation: dinlendirici, sakin vakit geçirme\n"
        "- crowd: ne kadar kalabalık (1 = sakin, 5 = çok kalabalık)\n"
        "Ayrıca yorumlardan çıkan, 8 kelimeyi geçmeyen Türkçe bir ziyaret ipucu yaz (hint).\n"
        'Biçim: {"nature": 3, "history": 5, "adventure": 2, "relaxation": 2, "crowd": 4, '
        '"hint": "..."}'
    )


def parse_scores(text: str) -> dict:
    data = extract_json(text)
    out = {}
    for k in DNA:
        v = int(data[k])
        if not 1 <= v <= 5:
            raise ValueError(f"{k} 1–5 dışında: {v}")
        out[k] = v
    out["hint"] = str(data.get("hint") or "").strip()
    return out


OUT_COLUMNS = (["node_id", "name", "review_count"]
               + [f"current_{k}" for k in DNA] + [f"suggested_{k}" for k in DNA]
               + ["suggested_hint", "note"])


def score_nodes(rows: list[dict], city_name: str, *, reviews_fn=fetch_place_reviews,
                llm: LLMClient | None = None, today: date | None = None) -> list[dict]:
    llm = llm or LLMClient()
    today = today or date.today()
    results = []
    for node in rows:
        out = {"node_id": node["node_id"], "name": node["name"], "review_count": 0,
               **{f"current_{k}": node.get(k, "") for k in DNA},
               **{f"suggested_{k}": "" for k in DNA}, "suggested_hint": "", "note": ""}
        try:
            reviews = recent_reviews(reviews_fn(f"{node['name']}, {city_name}"), today)
            out["review_count"] = len(reviews)
            if not reviews:
                out["note"] = "son 2 yılda yorum bulunamadı"
            else:
                s = parse_scores(llm.complete(build_prompt(node, reviews),
                                              system=SYSTEM_PROMPT, max_tokens=200))
                out.update({f"suggested_{k}": s[k] for k in DNA})
                out["suggested_hint"] = s["hint"]
        except (LLMUnavailable, RuntimeError, ValueError, KeyError,
                urllib.error.URLError, OSError) as ex:
            out["note"] = f"hata: {ex}"
        results.append(out)
        print(f"{node['node_id']} {node['name']}: {out['note'] or 'tamam'}")
    return results


def _main() -> int:
    p = argparse.ArgumentParser(description="Düğüm DNA puanlarını yorumlardan önerir")
    p.add_argument("nodes_csv")
    p.add_argument("--out", required=True)
    p.add_argument("--city-name", default="İstanbul", help="aramada kullanılacak şehir adı")
    p.add_argument("--limit", type=int, default=None, help="yalnızca ilk N düğüm (deneme için)")
    a = p.parse_args()
    if not config.get_secret("SERPAPI_API_KEY") or not config.get_secret("ANTHROPIC_API_KEY"):
        print("SERPAPI_API_KEY ve ANTHROPIC_API_KEY tanımlı olmalı.", file=sys.stderr)
        return 1
    with open(a.nodes_csv, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))[: a.limit]
    results = score_nodes(rows, a.city_name)
    with open(a.out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=OUT_COLUMNS)
        w.writeheader()
        w.writerows(results)
    print(f"{len(results)} düğüm yazıldı: {a.out}. EM onayından sonra Sheets'e aktarın.")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
