"""Reports assembled from stored YAZIO history and read-only Garmin data."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import nutrition

KYIV = ZoneInfo("Europe/Kyiv")


def garmin_day(client, day: date) -> str:
    lines = [f"⌚ Garmin за {day:%d.%m.%Y}:"]
    try:
        activities = client.get_activities_by_date(day.isoformat(), day.isoformat()) or []
    except Exception:
        activities = None
    if activities is None:
        lines.append("Тренування: дані недоступні.")
    else:
        training = [a for a in activities if a.get("activityType", {}).get("typeKey") not in ("fishing", "fishing_v2")]
        if not training:
            lines.append("Тренування: записів немає.")
        for activity in training:
            name = activity.get("activityName") or activity.get("activityType", {}).get("typeKey") or "Активність"
            start = activity.get("startTimeLocal", "")
            try:
                start = datetime.fromisoformat(start).strftime("%H:%M")
            except ValueError:
                start = "час невідомий"
            values = [start, f"{(activity.get('duration') or 0) / 60:.0f} хв"]
            if activity.get("averageHR") is not None:
                values.append(f"сер. пульс {activity['averageHR']:.0f}")
            if activity.get("maxHR") is not None:
                values.append(f"макс. {activity['maxHR']:.0f}")
            if activity.get("calories") is not None:
                values.append(f"~{activity['calories']:.0f} ккал")
            lines.append(f"• {name}: " + ", ".join(values) + ".")
    try:
        stats = client.get_stats(day.isoformat()) or {}
        parts = [f"{label} ~{stats[key]:.0f} ккал" for key, label in
                 (("totalKilocalories", "загальні витрати"), ("activeKilocalories", "активні"))
                 if isinstance(stats.get(key), (int, float))]
        lines.append(("Витрати: " + "; ".join(parts) + "." if parts else "Витрати: немає даних.") +
                     " Активні вже входять до загальних.")
    except Exception:
        lines.append("Витрати за день: дані недоступні.")
    lines.append("Показники Garmin — оцінки, не медичні вимірювання.")
    return "\n".join(lines)


def last_night(client, today: date) -> str:
    lines = ["😴 Сон за минулу ніч:"]
    try:
        data = client.get_sleep_data(today.isoformat()) or {}
        sleep = data.get("dailySleepDTO", data) if isinstance(data, dict) else {}
        seconds = sleep.get("sleepTimeSeconds") or sleep.get("totalSleepTimeInSeconds")
        if seconds:
            lines.append(f"Тривалість: {seconds / 3600:.1f} год.")
        else:
            lines.append("Тривалість: немає даних.")
        score = sleep.get("sleepScore") or data.get("sleepScore")
        if isinstance(score, dict):
            score = score.get("overallScore", {}).get("value") if isinstance(score.get("overallScore"), dict) else score.get("value")
        scores = sleep.get("sleepScores") or data.get("sleepScores") or {}
        if isinstance(scores, dict):
            overall = scores.get("overall") or {}
            if isinstance(overall, dict) and overall.get("value") is not None:
                score = overall["value"]
        lines.append(f"Оцінка: {score}/100." if score is not None else "Оцінка сну: немає даних.")
    except Exception:
        lines.append("Дані сну недоступні.")
    try:
        hrv = client.get_hrv_data(today.isoformat()) or {}
        summary = hrv.get("hrvSummary", {})
        if summary.get("lastNightAvg") is not None:
            lines.append(f"HRV вночі: {summary['lastNightAvg']} мс" +
                         (f", статус {summary['status']}" if summary.get("status") else "") + ".")
    except Exception:
        lines.append("HRV: недоступно.")
    try:
        hr = client.get_heart_rates(today.isoformat()) or {}
        if hr.get("restingHeartRate") is not None:
            lines.append(f"Пульс у спокої: {hr['restingHeartRate']} уд/хв.")
    except Exception:
        lines.append("Пульс у спокої: недоступно.")
    try:
        body_battery = client.get_body_battery(today.isoformat()) or []
        values = []
        if isinstance(body_battery, list):
            values = [item.get("bodyBatteryLevel") for item in body_battery if isinstance(item, dict)]
        elif isinstance(body_battery, dict):
            values = [item[1] for item in body_battery.get("bodyBatteryValuesArray", [])
                      if isinstance(item, (list, tuple)) and len(item) > 1]
        values = [value for value in values if isinstance(value, (int, float))]
        if values:
            lines.append(f"Body Battery: максимум {max(values):.0f}/100.")
    except Exception:
        lines.append("Body Battery: недоступно.")
    return "\n".join(lines)


def coach_report(client, day: date | None = None) -> str:
    day = day or datetime.now(KYIV).date() - timedelta(days=1)
    garmin = garmin_day(client, day)
    garmin = garmin.replace("\n• ", "\nТренування:\n• ", 1)
    garmin = garmin.replace("\nВитрати:", "\n\nВитрати:")
    return "\n\n".join([
        f"Звіт для тренера — {day:%d.%m.%Y}",
        garmin,
        last_night(client, day + timedelta(days=1)),
        nutrition.day_log(day, coach_format=True),
        "Дані зібрано автоматично; повноту раціону підтверджує лише користувач.",
    ])


def food_for_ai() -> str:
    today = datetime.now(KYIV).date()
    return "\n".join(nutrition.day_log(today - timedelta(days=offset)) for offset in (1, 0))
