from __future__ import annotations

import math
from datetime import datetime, timezone


METRICS = {
    "dietary_energy": ("kcal", "kcal"),
    "protein": ("protein", "g"),
    "total_fat": ("fat", "g"),
    "carbohydrates": ("carbs", "g"),
}


def parse_nutrition_export(payload: dict) -> list[dict]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise ValueError("Некоректний формат експорту Health Auto Export")
    metrics = payload["data"].get("metrics")
    if not isinstance(metrics, list):
        raise ValueError("У експорті немає списку показників")

    records = []
    for metric in metrics:
        if not isinstance(metric, dict):
            raise ValueError("Некоректний показник експорту")
        definition = METRICS.get(metric.get("name"))
        if definition is None:
            continue
        field, expected_unit = definition
        if metric.get("units") != expected_unit or not isinstance(metric.get("data"), list):
            raise ValueError("Непідтримувані одиниці або формат показника")
        for sample in metric["data"]:
            if not isinstance(sample, dict):
                raise ValueError("Некоректний запис показника")
            source = sample.get("source")
            if not isinstance(source, str) or source.casefold() != "yazio":
                continue
            quantity = sample.get("qty")
            if isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or not math.isfinite(quantity) or quantity < 0:
                raise ValueError("Некоректна кількість поживної речовини")
            try:
                timestamp = datetime.fromisoformat(sample["date"])
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError("Некоректна дата запису") from error
            if timestamp.utcoffset() is None:
                raise ValueError("У записі відсутній часовий пояс")
            food_name = sample.get("foodType")
            if food_name is not None and (not isinstance(food_name, str) or len(food_name) > 200):
                raise ValueError("Некоректна назва продукту")
            records.append({
                "timestamp": timestamp.astimezone(timezone.utc).isoformat(),
                "source": "Yazio",
                "food_name": food_name.strip() or None if food_name is not None else None,
                "metric": field,
                "quantity": quantity,
                "unit": expected_unit,
            })
    return records
