# B3 — Bütçe mantığı.
#
# Plan sınırı = bütçe x (1 - güvenlik payı). Güvenlik payı (%15) yemek, alışveriş ve
# fiyat değişimleri için ayrılır ve plana harcanmaz.
# Örnek: bütçe 12.000 TL -> pay 1.800 TL -> plan sınırı 10.200 TL.
from __future__ import annotations

import math

import config


def plan_limit(budget_try: float, margin: float = config.SAFETY_MARGIN) -> float:
    return round(budget_try * (1 - margin), 2)


def minimum_budget(floor_try: float, margin: float = config.SAFETY_MARGIN) -> float:
    # "Bu tarihler için en az X TL gerekiyor": X = taban / 0,85, 10 TL'ye yukarı yuvarlanır.
    # Taban = en ucuz otel + bütün öğünler ve yolları (create_plan).
    return float(math.ceil(floor_try / (1 - margin) / 10) * 10)


def free_money(budget_try: float, total_try: float) -> float:
    # Serbest para = bütçe - planın gerçek maliyeti
    return round(budget_try - total_try, 2)
