# A4 — Düğüm puanlama (profil ile düğümün eşleşmesi).
#
# GEÇİCİ FORMÜL — EM (Furkan) ile kesinleşecek. Değiştirmek için sadece
# `suitability` fonksiyonunu ve aşağıdaki ağırlıkları değiştirmek yeterli.
#
# Mantık:
#   * Doğa, Tarih, Macera, Dinlenme "ilgi" kategorileridir: kullanıcı bir
#     kategoriye ne kadar yüksek puan verdiyse, düğümün o kategorideki puanı
#     o kadar ağırlıklı sayılır (ağırlıklı ortalama).
#   * Kalabalık bir "tercih"tir: yüksek = kalabalık sever, düşük = sakin sever.
#     Burada önemli olan kullanıcı ile düğümün birbirine yakınlığıdır.
#   * Sonuç 0 ile 1 arasındadır (1 = mükemmel uyum).
from __future__ import annotations

from typing import Iterable, Mapping, Sequence

CATEGORIES = ("nature", "history", "adventure", "relaxation", "crowd")
INTEREST = ("nature", "history", "adventure", "relaxation")
WEIGHT_INTEREST = 0.8
WEIGHT_CROWD = 0.2


def normalize_profile(profile: Mapping[str, int] | Sequence[int]) -> dict[str, int]:
    # Profil sözlük ya da 5 elemanlı liste olabilir; 1–5 dışını reddeder
    if not isinstance(profile, Mapping):
        profile = dict(zip(CATEGORIES, profile))
    missing = [k for k in CATEGORIES if k not in profile]
    if missing:
        raise ValueError(f"Profilde eksik kategori: {missing}")
    p = {k: int(profile[k]) for k in CATEGORIES}
    if any(not 1 <= v <= 5 for v in p.values()):
        raise ValueError(f"Profil değerleri 1–5 arası olmalı: {p}")
    return p


def suitability(profile: Mapping[str, int], node: Mapping) -> float:
    p = normalize_profile(profile)
    raw = sum(p[k] * node[k] for k in INTEREST) / sum(p[k] for k in INTEREST)   # 1..5
    interest = (raw - 1) / 4                                                     # 0..1
    crowd = 1 - abs(p["crowd"] - node["crowd"]) / 4                              # 0..1
    return round(WEIGHT_INTEREST * interest + WEIGHT_CROWD * crowd, 4)


def rank(profile, nodes: Iterable[Mapping]) -> list[tuple[float, dict]]:
    # [(puan, düğüm), ...] en uygundan en aza
    return sorted(((suitability(profile, n), dict(n)) for n in nodes),
                  key=lambda x: (-x[0], x[1]["node_id"]))
