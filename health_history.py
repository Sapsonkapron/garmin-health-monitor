"""Read and summarize stored health history without treating missing data as zero."""
from __future__ import annotations

import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import mean
from zoneinfo import ZoneInfo

import storage

KYIV = ZoneInfo("Europe/Kyiv")
_cache = {"expires": 0.0, "text": ""}


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _average(rows, key: str) -> float | None:
    values = []
    for row in rows:
        value = row.get(key)
        if value is None and isinstance(row.get("data"), dict):
            value = row["data"].get(key)
        number = _number(value)
        if number is not None:
            values.append(number)
    return mean(values) if values else None


def _activity_line(activity: dict) -> str:
    values = [str(activity.get("name") or "активність")]
    for key, label, digits in (
        ("duration_min", "хв", 0), ("average_hr", "сер. пульс", 0),
        ("distance_km", "км", 1), ("calories", "ккал", 0),
    ):
        value = _number(activity.get(key))
        if value is not None:
            values.append(f"{label} {value:.{digits}f}" if key != "duration_min" else f"{value:.0f} хв")
    return ", ".join(values)


def _garmin_line(row: dict) -> str | None:
    data = row.get("data") or {}
    values = []
    for key, label, digits in (
        ("sleep_hours", "сон", 1), ("sleep_score", "оцінка сну", 0),
        ("hrv", "HRV мс", 0), ("resting_hr", "пульс спокою", 0),
        ("weight_kg", "вага кг", 1), ("steps", "кроки", 0),
        ("total_kcal", "загальні витрати ккал", 0), ("active_kcal", "активні ккал", 0),
        ("body_battery_max", "Body Battery макс.", 0),
    ):
        value = _number(data.get(key))
        if value is not None:
            values.append(f"{label} {value:.{digits}f}")
    activities = data.get("activities") or []
    if activities:
        values.append("тренування: " + "; ".join(_activity_line(activity) for activity in activities))
    return row["day"] + ": " + ", ".join(values) if values else None


def _food_line(row: dict) -> str:
    values = []
    for key, label in (("kcal", "ккал"), ("protein", "білок г"), ("fat", "жири г"), ("carbs", "вуглеводи г")):
        value = _number(row.get(key))
        values.append(f"{label} {value:.0f}" if value is not None else f"{label}: немає даних")
    return row["day"] + ": " + ", ".join(values) + "; записи імпортовані, повнота раціону не підтверджена"


def _monthly(label: str, rows: list[dict], keys: list[str]) -> list[str]:
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["day"][:7]].append(row)
    lines = []
    for month, items in sorted(grouped.items()):
        values = []
        for key in keys:
            average = _average(items, key)
            if average is not None:
                values.append(f"{key} середнє {average:.1f}")
        if label == "Garmin":
            count = sum(len((item.get("data") or {}).get("activities") or []) for item in items)
            weights = [(item["day"], _number((item.get("data") or {}).get("weight_kg"))) for item in items]
            weights = [(day, value) for day, value in weights if value is not None]
            if weights:
                values.append(f"вага остання {weights[-1][1]:.1f} кг ({weights[-1][0]})")
            values.append(f"тренувань {count}")
        lines.append(f"{label} {month}: " + ", ".join(values) + f"; днів із даними {len(items)}")
    return lines


def history_context() -> str:
    if _cache["text"] and _cache["expires"] > time.monotonic():
        return _cache["text"]
    cutoff = (datetime.now(KYIV).date() - timedelta(days=90)).isoformat()
    garmin = storage.db_call("garmin_history") or []
    food = storage.db_call("health_food_summary") or []
    recent_garmin = [row for row in garmin if row["day"] >= cutoff]
    old_garmin = [row for row in garmin if row["day"] < cutoff]
    recent_food = [row for row in food if row["day"] >= cutoff]
    old_food = [row for row in food if row["day"] < cutoff]
    complete_syncs = [row.get("synced_at") for row in garmin
                      if row.get("synced_at") and (row.get("data") or {}).get("_complete")]
    food_syncs = [row.get("received_at") for row in food if row.get("received_at")]
    lines = [
        f"Архів Garmin: {len(garmin)} днів із відповідями API, деталі за останні 90 днів, давніше — помісячно.",
        "Остання повна синхронізація Garmin: " + (max(complete_syncs) if complete_syncs else "ще не завершена") + ".",
        f"Архів YAZIO: {len(food)} днів із переданими записами; це не підтвердження повного раціону.",
        "Останній імпорт YAZIO: " + (max(food_syncs) if food_syncs else "немає підтвердженого імпорту") + ".",
    ]
    lines.extend(filter(None, (_garmin_line(row) for row in recent_garmin)))
    lines.extend(_monthly("Garmin", old_garmin, ["sleep_hours", "sleep_score", "hrv", "resting_hr"]))
    lines.extend(_food_line(row) for row in recent_food)
    for month, items in sorted(defaultdict(list, {month: [row for row in old_food if row["day"].startswith(month)] for month in {row["day"][:7] for row in old_food}}).items()):
        values = [f"{key} середнє {_average(items, key):.0f}" for key in ("kcal", "protein", "fat", "carbs") if _average(items, key) is not None]
        lines.append(f"YAZIO {month}: " + ", ".join(values) + f"; днів із записами {len(items)}")
    if not garmin:
        lines.append("Архів Garmin ще синхронізується; не вигадуй історичні дані.")
    if not food:
        lines.append("Архів харчування недоступний; не вигадуй історичні дані.")
    _cache.update(text="\n".join(lines), expires=time.monotonic() + 900)
    return _cache["text"]
