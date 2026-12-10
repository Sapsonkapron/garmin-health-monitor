from __future__ import annotations

import math
from collections import Counter
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo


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


def meal_by_time(timestamp: datetime) -> str:
    hour = timestamp.astimezone(ZoneInfo("Europe/Kyiv")).hour
    if 5 <= hour < 10:
        return "Сніданок"
    if 12 <= hour < 15:
        return "Обід"
    if 18 <= hour < 22:
        return "Вечеря"
    return "Перекуси"


def day_entries(snapshot: dict | None, day: date) -> list[dict]:
    if not snapshot:
        return []
    return [record for record in parse_nutrition_export({"data": {"metrics": snapshot["metrics"]}})
            if datetime.fromisoformat(record["timestamp"]).astimezone(ZoneInfo("Europe/Kyiv")).date() == day]


def summarize_day(snapshot: dict | None, day: date, *, coach_format: bool = False) -> str:
    entries = day_entries(snapshot, day)
    if not snapshot:
        return "YAZIO: за цей день дані не отримано; харчування невідоме."
    received = datetime.fromisoformat(snapshot["received_at"].replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/Kyiv"))
    if not entries:
        return f"YAZIO: записів за цей день немає; харчування невідоме. Знімок: {received:%d.%m.%Y %H:%M}."

    def amounts(items: list[dict]) -> str:
        counters = {field: Counter() for field in ("kcal", "protein", "fat", "carbs")}
        totals = {field: 0.0 for field in counters}
        for item in items:
            counters[item["metric"]][(item["timestamp"], item["food_name"])] += 1
            totals[item["metric"]] += item["quantity"]
        expected = counters["kcal"] | counters["protein"] | counters["fat"] | counters["carbs"]
        def amount(field: str, unit: str) -> str:
            if not counters[field]:
                return "немає даних"
            partial = " (частково)" if counters[field] != expected else ""
            return f"{totals[field]:.0f} {unit}{partial}"
        return (f"{amount('kcal', 'ккал')}; Б {amount('protein', 'г')} / "
                f"Ж {amount('fat', 'г')} / В {amount('carbs', 'г')}")

    heading = "🍽 YAZIO" if coach_format else "YAZIO"
    lines = [f"{heading} за {day:%d.%m.%Y}; прийоми визначено орієнтовно за часом:"]
    for meal in ("Сніданок", "Обід", "Вечеря", "Перекуси"):
        meal_entries = [item for item in entries if meal_by_time(datetime.fromisoformat(item["timestamp"])) == meal]
        if not meal_entries:
            continue
        names = list(dict.fromkeys(item["food_name"] for item in meal_entries if item["food_name"]))
        times = sorted({datetime.fromisoformat(item["timestamp"]).astimezone(ZoneInfo("Europe/Kyiv")).strftime("%H:%M") for item in meal_entries})
        if coach_format:
            lines.append(f"\n{meal}\n{amounts(meal_entries)}")
            lines.extend(f"• {name}" for name in names)
            if not names:
                lines.append("Назви продуктів не передані.")
            lines.append("Час: " + ", ".join(times) + ".")
        else:
            detail = "; ".join(filter(None, [", ".join(names), "час " + ", ".join(times)]))
            lines.append(f"{meal}: {amounts(meal_entries)}." + (f" {detail}." if detail else " Назви продуктів не передані."))
    if coach_format:
        lines.append("")
    lines.append(f"Разом з переданих записів: {amounts(entries)}.")
    if received.date() <= day:
        lines.append(f"Знімок {received:%d.%m %H:%M} може не включати весь день.")
    lines.append("Це імпортовані записи, не підтвердження повного раціону. Відсутній прийом не означає, що його не було.")
    return "\n".join(lines)
