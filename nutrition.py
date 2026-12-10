"""Read-only access to imported YAZIO nutrition."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import health_export
import storage

KYIV = ZoneInfo("Europe/Kyiv")


def day_log(day: date, *, coach_format: bool = False) -> str:
    snapshot = storage.db_call("health_food_day", {"day": day.isoformat()})
    return health_export.summarize_day(snapshot, day, coach_format=coach_format)
