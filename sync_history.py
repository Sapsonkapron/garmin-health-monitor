#!/usr/bin/env python3
"""Incremental, bounded Garmin history backfill for the Render scheduler."""
from __future__ import annotations

import argparse
import os
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from garminconnect import Garmin

import assistant_state as state
import storage

KYIV = ZoneInfo("Europe/Kyiv")
EXCLUDED = {"fishing", "fishing_v2"}


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _activity(item: dict) -> dict:
    result = {
        "name": str(item.get("activityName") or item.get("activityType", {}).get("typeKey") or "Активність")[:120],
    }
    for source, target, divisor in (("duration", "duration_min", 60),
                                    ("averageHR", "average_hr", 1), ("maxHR", "max_hr", 1),
                                    ("distance", "distance_km", 1000), ("calories", "calories", 1)):
        value = _number(item.get(source))
        if value is not None:
            result[target] = value / divisor
    return result


def scan_activities(client: Garmin) -> tuple[dict[str, list], str | None]:
    known = state.read_state().get("garmin_activities_earliest")
    grouped = defaultdict(list)
    earliest = None
    page_size = 100
    for start in range(0, 10000, page_size):
        if known and start == page_size:
            break
        items = client.get_activities(start, page_size) or []
        for item in items:
            if item.get("activityType", {}).get("typeKey") in EXCLUDED:
                continue
            day = str(item.get("startTimeLocal") or "")[:10]
            try:
                date.fromisoformat(day)
            except ValueError:
                continue
            grouped[day].append(_activity(item))
            earliest = min(earliest or day, day)
        if len(items) < page_size:
            break
        time.sleep(0.3)
    if earliest:
        state.update_state(garmin_activities_earliest=earliest)
    return grouped, known or earliest


def day_data(client: Garmin, day: str) -> tuple[dict, bool]:
    data = {}
    complete = True

    def call(name, function):
        nonlocal complete
        try:
            return function()
        except Exception as error:
            complete = False
            print(f"Garmin {name}: {type(error).__name__}", flush=True)
            time.sleep(1)
            return None

    sleep = call("sleep", lambda: client.get_sleep_data(day)) or {}
    sleep_dto = sleep.get("dailySleepDTO", sleep) if isinstance(sleep, dict) else {}
    seconds = _number(sleep_dto.get("sleepTimeSeconds") or sleep_dto.get("totalSleepTimeInSeconds"))
    if seconds:
        data["sleep_hours"] = seconds / 3600
    scores = sleep.get("sleepScores") or sleep_dto.get("sleepScores") or {}
    score = (scores.get("overall") or {}).get("value") if isinstance(scores, dict) else None
    if score is None:
        score = sleep_dto.get("sleepScore") or sleep.get("sleepScore")
        if isinstance(score, dict):
            score = score.get("value")
    if _number(score) is not None:
        data["sleep_score"] = score

    hrv = call("hrv", lambda: client.get_hrv_data(day)) or {}
    summary = hrv.get("hrvSummary", {}) if isinstance(hrv, dict) else {}
    value = _number(summary.get("lastNightAvg") or summary.get("weeklyAvg"))
    if value is not None:
        data["hrv"] = value

    heart = call("heart", lambda: client.get_heart_rates(day)) or {}
    value = _number(heart.get("restingHeartRate"))
    if value is not None:
        data["resting_hr"] = value

    body = call("weight", lambda: client.get_body_composition(day, day)) or {}
    weights = body.get("dateWeightList", []) if isinstance(body, dict) else body
    for item in weights or []:
        value = _number(item.get("weight"))
        if value is not None:
            data["weight_kg"] = value / 1000 if value > 1000 else value

    stats = call("stats", lambda: client.get_stats(day)) or {}
    for source, target in (("totalKilocalories", "total_kcal"), ("activeKilocalories", "active_kcal"), ("totalSteps", "steps")):
        value = _number(stats.get(source))
        if value is not None:
            data[target] = value

    battery = call("battery", lambda: client.get_body_battery(day)) or []
    values = []
    if isinstance(battery, list):
        values = [_number(item.get("bodyBatteryLevel")) for item in battery if isinstance(item, dict)]
    elif isinstance(battery, dict):
        values = [_number(item[1]) for item in battery.get("bodyBatteryValuesArray", []) if isinstance(item, (list, tuple)) and len(item) > 1]
    values = [value for value in values if value is not None]
    if values:
        data["body_battery_max"] = max(values)
    data["_complete"] = complete
    return data, complete


def sync(batch_days: int = 14) -> None:
    client = Garmin(os.environ["GARMIN_EMAIL"], os.environ["GARMIN_PASSWORD"])
    client.login()
    activities, earliest = scan_activities(client)
    rows = storage.db_call("garmin_history") or []
    existing = {row["day"]: (row.get("data") or {}) for row in rows}
    if earliest is None:
        earliest = min(existing, default=(date.today() - timedelta(days=90)).isoformat())
    for day, items in activities.items():
        storage.db_call("garmin_day_set", {"day": day, "data": {**existing.get(day, {}), "activities": items}})
    incomplete = [day for day, data in existing.items() if not data.get("_complete") and day < date.today().isoformat()]
    start = date.fromisoformat(earliest)
    today = datetime.now(KYIV).date()
    missing = []
    while start < today and len(missing) < batch_days:
        day = start.isoformat()
        if day not in existing or day in incomplete:
            missing.append(day)
        start += timedelta(days=1)
    targets = list(dict.fromkeys([(today - timedelta(days=1)).isoformat(), today.isoformat(), *missing]))[:batch_days + 2]
    for day in targets:
        data, _ = day_data(client, day)
        previous = existing.get(day, {})
        data = {**previous, **data}
        data["activities"] = activities.get(day, previous.get("activities", []))
        storage.db_call("garmin_day_set", {"day": day, "data": data})
        time.sleep(0.3)
    print(f"Garmin history sync: {len(targets)} days processed; {len(rows)} previously stored", flush=True)


if __name__ == "__main__":
    import bot_listener
    bot_listener.load_env()
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-days", type=int, default=14)
    args = parser.parse_args()
    sync(max(1, min(args.batch_days, 30)))
