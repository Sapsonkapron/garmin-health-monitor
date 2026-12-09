#!/usr/bin/env python3
"""
Однопрохідний слухач Telegram-команд для GitHub Actions.
Обробляє: вагу, тиск, відповіді на челендж (так/ні/стоп).
Offset зберігається в assistant_state.json (кеш actions/cache).

Команди (регістронезалежні):
  вага 92.5 / 92.5 кг        → запис ваги в Garmin
  тиск 130/80 / 130/80/72    → запис тиску в Garmin
  (130/80/72)                → запис тиску в Garmin
  так                        → прийняти запропонований челендж
  ні                         → відхилити челендж
  стоп                       → скасувати активний челендж
  агент                      → увімкнути/вимкнути AI-режим (Gemini з контекстом здоров'я)
"""

import os
import re
import sys
import json
import time
import argparse
import logging
import subprocess
import threading
import urllib.request
import urllib.parse
import urllib.error
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

import assistant_content as ac
import assistant_state as ast
import nutrition
import storage

LOG_DIR = Path(__file__).parent / "logs"
LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    filename=LOG_DIR / "bot_listener.log",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

KEYBOARD = {
    "keyboard": [
        [{"text": "Харчування за вчора"}, {"text": "Звіт для тренера"}],
        [{"text": "Профіль"}, {"text": "Аналіз тренування"}],
        [{"text": "Показники"}],
        [{"text": "Ввести вагу"}, {"text": "Ввести тиск"}],
        [{"text": "AI-асистент"}, {"text": "Довідка"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}

BUTTON_COMMANDS = {
    "Харчування за вчора": "/food_yesterday",
    "Звіт для тренера": "/coach_report",
    "Профіль": "/profile",
    "Аналіз тренування": "/analyze",
    "Показники": "/legend",
    "AI-асистент": "/agent",
    "Довідка": "/menu",
}

INPUT_BUTTONS = {
    "Ввести вагу": ("weight", "Надішли вагу в кілограмах, наприклад: 95,5 кг."),
    "Ввести тиск": ("pressure", "Надішли тиск, наприклад: 120/80 або 120/80/70."),
}

try:
    from zoneinfo import ZoneInfo
    KYIV_TZ = ZoneInfo("Europe/Kyiv")
except Exception:
    KYIV_TZ = timezone(timedelta(hours=3))


def load_env():
    env_path = Path(__file__).parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def send_telegram(text: str, reply_markup: dict | None = None) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        logger.error("Telegram не налаштований")
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = ac.telegram_chunks(text)
    for index, chunk in enumerate(chunks):
        payload = {"chat_id": chat_id, "text": chunk}
        if index == len(chunks) - 1:
            payload["reply_markup"] = json.dumps(reply_markup or KEYBOARD, ensure_ascii=False)
        data = urllib.parse.urlencode(payload).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=data, method="POST")
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read()
        except Exception as e:
            logger.error(f"Помилка відправки: {e}")
            return False
    return True


def get_updates(offset: int | None, long_poll_sec: int = 0):
    """Отримує updates. long_poll_sec>0 — Telegram тримає з'єднання до появи update."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    params = {}
    if offset is not None:
        params["offset"] = offset + 1
    if long_poll_sec:
        params["timeout"] = long_poll_sec
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=long_poll_sec + 30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        logger.error(f"Помилка getUpdates: {e}")
        return {"ok": False}


def parse_weight(text: str) -> float | None:
    t = text.lower().strip()
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*кг", t)
    if match:
        return float(match.group(1).replace(",", "."))
    match = re.search(r"вага\s+(\d+(?:[.,]\d+)?)", t)
    if match:
        return float(match.group(1).replace(",", "."))
    # Голе число в межах ваги тіла (30-250 кг) — теж вага
    if re.fullmatch(r"\d{2,3}(?:[.,]\d{1,2})?", t):
        w = float(t.replace(",", "."))
        if 30 <= w <= 250:
            return w
    return None


def parse_bp(text: str) -> tuple[int, int, int] | None:
    t = text.lower()
    match = re.search(r"\(?(\d{2,3})/(\d{2,3})(?:/(\d{2,3}))?\)?", t)
    if match and ("тиск" in t or "(" in text or "/" in t):
        systolic = int(match.group(1))
        diastolic = int(match.group(2))
        pulse = int(match.group(3)) if match.group(3) else 0
        if 60 <= systolic <= 250 and 30 <= diastolic <= 150:
            return systolic, diastolic, pulse
    return None


def log_weight_to_garmin(weight: float) -> str:
    from garminconnect import Garmin
    client = Garmin(os.environ["GARMIN_EMAIL"], os.environ["GARMIN_PASSWORD"])
    client.login()
    client.add_weigh_in(weight=weight, unitKey="kg")
    storage.add_metrics(weight_kg=weight)
    return f"⚖️ Вага {weight} кг — записано в Garmin ✅"


def log_bp_to_garmin(systolic: int, diastolic: int, pulse: int) -> str:
    from garminconnect import Garmin
    client = Garmin(os.environ["GARMIN_EMAIL"], os.environ["GARMIN_PASSWORD"])
    client.login()
    client.add_blood_pressure(systolic=systolic, diastolic=diastolic, pulse=pulse)
    pulse_str = f", пульс {pulse}" if pulse else ""
    return f"🩸 Тиск {systolic}/{diastolic}{pulse_str} — записано в Garmin ✅"


def handle_challenge_answer(answer: str) -> str | None:
    """Обробка так/ні/стоп. Повертає текст відповіді або None."""
    pending = ast.get_pending_challenge()
    active = ast.get_active_challenge()

    if answer == "так":
        if not pending:
            return "Немає запропонованого челенджу. Нова пропозиція — у завтрашньому ранковому звіті 🙂"
        if active:
            return f"Вже є активний челендж: {active.get('challenge', {}).get('title')}. Надішли 'стоп', щоб скасувати."
        ast.set_active_challenge({
            "challenge": pending,
            "start_date": date.today().isoformat(),
        })
        ast.set_pending_challenge(None)
        return f"🏆 Челендж прийнято: {pending.get('title')}!\nСтарт сьогодні. Прогрес показуватиму в ранковому звіті. Вперед!"

    if answer == "ні":
        if not pending:
            return "Ок, запропонованого челенджу поки немає. Нова пропозиція — у ранковому звіті 🙂"
        ast.set_pending_challenge(None)
        return "Ок, цей челендж пропускаємо. Завтра вранці запропоную інший."

    if answer == "стоп":
        if not active:
            return "Немає активного челенджу."
        title = active.get("challenge", {}).get("title", "Челендж")
        ast.set_active_challenge(None)
        return f"Челендж '{title}' скасовано. Нова пропозиція — у ранковому звіті."

    return None


def analyze_last_workout() -> str:
    """Rule-based аналіз останнього тренування з Garmin (еко-режим, без LLM)."""
    from garminconnect import Garmin
    try:
        client = Garmin(os.environ["GARMIN_EMAIL"], os.environ["GARMIN_PASSWORD"])
        client.login()
        all_activities = client.get_activities(0, 15) or []
    except Exception as e:
        logger.error(f"Garmin недоступний: {e}")
        return "❌ Не вдалось підключитись до Garmin Connect"
    # Пропускаємо нетренувальні активності (риболовля тощо)
    activities = [a for a in all_activities
                  if a.get("activityType", {}).get("typeKey", "") not in ast.EXCLUDED_ACTIVITY_TYPES]
    if not activities:
        return "На Garmin поки немає доступних записів тренувань."

    act = activities[0]
    name = act.get("activityName", "Тренування")
    type_key = act.get("activityType", {}).get("typeKey", "")
    start = act.get("startTimeLocal", "")[:16]
    duration_min = (act.get("duration") or 0) / 60
    distance_km = (act.get("distance") or 0) / 1000
    avg_hr = act.get("averageHR")
    max_hr = act.get("maxHR")
    calories = act.get("calories")

    lines = [f"🏋️ Останнє тренування: {name} ({start})"]
    parts = [f"⏱ {duration_min:.0f} хв"]
    if distance_km > 0.1:
        parts.append(f"📏 {distance_km:.1f} км")
    if avg_hr:
        parts.append(f"❤️ сер. {avg_hr:.0f} bpm")
    if max_hr:
        parts.append(f"макс {max_hr:.0f}")
    if calories:
        parts.append(f"🔥 {calories:.0f} ккал")
    lines.append(" | ".join(parts))

    if type_key in ("hiit", "crossfit", "strength_training"):
        lines.append("💪 Для силових та інтервальних занять середній пульс не визначає якість тренування. Орієнтуйся на план тренера та самопочуття.")
        lines.append("🍽 Після тренування: звичайний прийом їжі з білком, достатньо рідини та відпочинок.")
        return "\n".join(lines)

    lines.append("ℹ️ Пульс і тривалість оцінюй відповідно до мети заняття, самопочуття та плану тренера.")

    # Порівняння з попередньою активністю того ж типу
    prev_same = next((a for a in activities[1:]
                      if a.get("activityType", {}).get("typeKey", "") == type_key), None)
    if prev_same and avg_hr and prev_same.get("averageHR"):
        prev_speed = prev_same.get("averageSpeed")
        curr_speed = act.get("averageSpeed")
        hr_diff = avg_hr - prev_same["averageHR"]
        if prev_speed and curr_speed and abs(curr_speed - prev_speed) / prev_speed < 0.05:
            if hr_diff < -2:
                lines.append(f"📈 Прогрес: той самий темп при пульсі на {abs(hr_diff):.0f} bpm нижче, ніж минулого разу!")
            elif hr_diff > 3:
                lines.append(f"ℹ️ Той самий темп, але пульс на {hr_diff:.0f} bpm вище — можлива втома або спека. Слідкуй за відновленням.")

    lines.append("💤 Наступне навантаження узгоджуй із тренером і самопочуттям; за нездужання відпочинь.")

    return "\n".join(lines)


def answer_callback_query(query_id: str):
    """Знімає 'годинник' на кнопці після натискання."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    url = f"https://api.telegram.org/bot{token}/answerCallbackQuery"
    data = urllib.parse.urlencode({"callback_query_id": query_id}).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
    except Exception as e:
        logger.warning(f"answerCallbackQuery не вдався: {e}")


def handle_callback(data: str) -> str | None:
    """Обробка натискань inline-кнопок."""
    if data == "legend":
        return ac.LEGEND_TEXT
    if data == "analyze_workout":
        return analyze_last_workout()
    if data == "menu":
        return ac.MENU_TEXT
    return None


def edit_callback_message(callback: dict):
    """Прибирає кнопки зі старого повідомлення після натискання."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    message = callback.get("message", {})
    message_id = message.get("message_id")
    chat_id = message.get("chat", {}).get("id")
    if not token or not message_id or not chat_id:
        return
    url = f"https://api.telegram.org/bot{token}/editMessageReplyMarkup"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "reply_markup": json.dumps({"inline_keyboard": []}),
    }
    data = urllib.parse.urlencode(payload).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
    except Exception as e:
        logger.warning(f"Не вдалось оновити кнопки: {e}")


# ============================================================
# AI-режим: звернення до бота як до AI-агента (Gemini, безкоштовний tier)
# ============================================================
_garmin_cache = {"client": None, "ts": 0.0}
_ai_context_cache = {"text": None, "ts": 0.0}

AI_TOGGLE_WORDS = {"агент", "/агент", "ai", "/ai", "штучний інтелект"}


def _get_garmin_cached():
    """Garmin-клієнт з кешем на 1 годину (loop-процес живе 5+ годин)."""
    if _garmin_cache["client"] and time.time() - _garmin_cache["ts"] < 3600:
        return _garmin_cache["client"]
    from garminconnect import Garmin
    client = Garmin(os.environ["GARMIN_EMAIL"], os.environ["GARMIN_PASSWORD"])
    client.login()
    _garmin_cache.update(client=client, ts=time.time())
    return client


def _get_weight_cached() -> float | None:
    """Остання вага з Garmin (кг) або None."""
    client = _get_garmin_cached()
    end = date.today().isoformat()
    start = (date.today() - timedelta(days=10)).isoformat()
    bc = client.get_body_composition(start, end)
    entries = bc.get("dateWeightList", []) if isinstance(bc, dict) else (bc or [])
    parsed = []
    for e in entries:
        w = e.get("weight")
        if w:
            parsed.append((str(e.get("calendarDate") or ""), w / 1000 if w > 1000 else float(w)))
    if not parsed:
        return None
    parsed.sort(key=lambda x: x[0])
    return parsed[-1][1]


def _garmin_snapshot() -> str:
    """Компактний знімок метрик за сьогодні/вчора для контексту LLM."""
    client = _get_garmin_cached()
    today = datetime.now(KYIV_TZ).date().isoformat()
    yesterday = (datetime.now(KYIV_TZ).date() - timedelta(days=1)).isoformat()
    lines = []
    try:
        from coach_report import last_night
        lines.append(last_night(client, datetime.now(KYIV_TZ).date()))
    except Exception:
        lines.append("Сон за минулу ніч: дані недоступні.")
    try:
        for d in (today, yesterday):
            hr = client.get_heart_rates(d) or {}
            rhr = hr.get("restingHeartRate")
            if rhr:
                lines.append(f"RHR {d}: {rhr} bpm")
                break
    except Exception:
        pass
    try:
        for d in (today, yesterday):
            hrv = client.get_hrv_data(d) or {}
            hrv_val = hrv.get("hrvSummary", {}).get("weeklyAvg") or hrv.get("lastNightAvg")
            status = hrv.get("hrvSummary", {}).get("status")
            if hrv_val or status:
                if hrv_val:
                    lines.append(f"HRV: {hrv_val:.0f} ms" + (f" ({status})" if status else ""))
                break
    except Exception:
        pass
    try:
        bc = client.get_body_composition(yesterday, today)
        weights = bc.get("dateWeightList", []) if isinstance(bc, dict) else bc
        if weights:
            w = weights[-1].get("weight")
            if w:
                w = w / 1000 if w > 1000 else float(w)
                lines.append(f"Вага остання: {w:.1f} кг")
    except Exception:
        pass
    try:
        acts = client.get_activities(0, 3) or []
        for a in acts:
            tk = a.get("activityType", {}).get("typeKey", "")
            if tk not in ast.EXCLUDED_ACTIVITY_TYPES:
                dur = (a.get("duration") or 0) / 60
                hr = a.get("averageHR")
                lines.append(f"Останнє тренування: {a.get('activityName')} ({a.get('startTimeLocal','')[:10]}), "
                             f"{dur:.0f} хв" + (f", сер. пульс {hr}" if hr else ""))
                break
    except Exception:
        pass
    return "\n".join(lines)


def get_ai_context() -> str:
    """Контекст користувача для LLM (кеш 30 хв)."""
    if _ai_context_cache["text"] and time.time() - _ai_context_cache["ts"] < 1800:
        return _ai_context_cache["text"]
    parts = [
        f"Дата й час: {datetime.now(ZoneInfo('Europe/Kyiv')).isoformat()} (Europe/Kyiv)",
        "Основна активність — силові тренування в залі та кардіо з Garmin Connect; не змінюй програму тренера.",
        "Челенджі вимкнені: не пропонуй їх і не нагадуй про них.",
        "Мета — поступове зниження ваги; зріст, вік і цільову вагу потрібно підтвердити перед розрахунками.",
        "Не нагадуй про прийом ліків. BJJ поки не займається. Риболовля — не тренування.",
    ]
    try:
        snap = _garmin_snapshot()
        if snap:
            parts.append(snap)
    except Exception as e:
        logger.warning(f"Garmin-контекст недоступний: {e}")
    try:
        from coach_report import food_for_ai
        parts.append(food_for_ai())
    except Exception as error:
        logger.warning("YAZIO-контекст недоступний: %s", type(error).__name__)
        parts.append("YAZIO: дані недоступні; не вигадуй харчування.")
    text = "\n".join(parts)
    _ai_context_cache.update(text=text, ts=time.time())
    return text


AI_SYSTEM_PROMPT = (
    "Ти — персональний асистент здоров'я українською мовою. Тон: підтримуючий, дружній, конкретний. "
    "Відповідай СТІСЛО (до 6 речень), без watermark'ів і пояснень про те, що ти ІІ. "
    "Не став медичних діагнозів і не призначай ліки — при серйозних питаннях радь лікаря. "
    "Спиратись на контекст користувача нижче. Це режим тільки для читання: не створюй, не редагуй і не видаляй записи; "
    "харчування змінюється лише в YAZIO. Відповідай про дати й час за Europe/Kyiv, не вигадуй відсутні дані."
)


def ask_gemini(text: str) -> str:
    """Запит до Gemini (безкоштовний tier). Повертає текст відповіді."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return "⚠️ AI-режим тимчасово не налаштований. Не надсилай ключі у чат."
    model = (os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
    if model == "gemini-2.5-flash":
        model = "gemini-3.5-flash-lite"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "system_instruction": {"parts": [{"text": AI_SYSTEM_PROMPT + "\n\nКонтекст:\n" + get_ai_context()}]},
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {"maxOutputTokens": 1024},
    }
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("x-goog-api-key", api_key)
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        reply = (result.get("candidates", [{}])[0]
                 .get("content", {}).get("parts", [{}])[0].get("text", "")).strip()
        if not reply:
            return "⚠️ Порожня відповідь від AI. Спробуй ще раз."
        return reply
    except urllib.error.HTTPError as e:
        logger.error(f"Gemini HTTP {e.code}: {e.read()[:200]}")
        if e.code == 429:
            return "⏳ Ліміт запитів AI вичерпано (оновлюється щохвилини). Спробуй за хвилину."
        if e.code == 400 and "API key" in str(e):
            return "⚠️ Ключ Gemini невірний. Перезапиши GEMINI_API_KEY."
        return f"⚠️ Помилка AI ({e.code}). Спробуй пізніше."
    except Exception as e:
        logger.error(f"Помилка Gemini: {e}")
        return "⚠️ AI тимчасово недоступний. Спробуй пізніше."


def process_food_command(text: str) -> str | None:
    command, _, description = text.strip().partition(" ")
    if command.lower().split("@", 1)[0] != "/food_yesterday" or description.strip():
        return None
    try:
        yesterday = datetime.now(KYIV_TZ).date() - timedelta(days=1)
        return nutrition.day_log(yesterday)
    except Exception as error:
        logger.warning("YAZIO-архів недоступний: %s", type(error).__name__)
        return "⚠️ Не вдалося отримати харчування за вчора. Спробуй пізніше."


def process_profile_command(text: str) -> str | None:
    command = text.strip().split(maxsplit=1)[0].lower().split("@", 1)[0] if text.strip() else ""
    if command != "/profile":
        return None
    parts = text.strip().split()
    try:
        if len(parts) == 1:
            profile = storage.get_profile()
            if not profile.get("confirmed_at"):
                return "Профіль ще не підтверджено. Формат: /profile ч 37 179 95 — стать (ч/ж), вік, зріст у см, цільова вага у кг. Необов’язково п’ятим числом — коефіцієнт активності 1.2–1.6."
            sex = "ч" if profile["sex"] == "male" else "ж"
            return (f"Профіль підтверджено: {sex}, {profile['age_years']} років, {profile['height_cm']} см, "
                    f"ціль {float(profile['target_weight_kg']):g} кг, активність {float(profile['activity_factor']):g}. "
                    "Для зміни надішли новий /profile з параметрами.")
        if len(parts) not in (5, 6) or parts[1].lower() not in ("ч", "ж", "male", "female"):
            return "Формат: /profile ч 37 179 95 або /profile ж 37 165 60 1.3"
        if ast.is_ai_mode():
            return "🤖 AI-режим лише читає дані. Вимкни його кнопкою «AI-асистент», щоб змінити профіль."
        sex = "male" if parts[1].lower() in ("ч", "male") else "female"
        age = int(parts[2])
        height = int(parts[3])
        target = float(parts[4].replace(",", "."))
        activity = float(parts[5].replace(",", ".")) if len(parts) == 6 else 1.3
        if not 18 <= age <= 120 or not 100 <= height <= 250 or not 35 <= target <= 300 or not 1 <= activity <= 2.5:
            return "Перевір параметри: вік 18–120, зріст 100–250 см, вага 35–300 кг, активність 1–2.5."
        storage.update_profile(sex, age, height, target, activity)
        return "✅ Профіль підтверджено. Наступний ранковий звіт використає його для орієнтовних BMR, TDEE, калорій і БЖВ."
    except (ValueError, TypeError):
        return "Не вдалося прочитати параметри. Приклад: /profile ч 37 179 95 1.3"
    except Exception as error:
        logger.warning("Профіль недоступний: %s", type(error).__name__)
        return "⚠️ Не вдалося зберегти профіль. Спробуй ще раз."


def process_text(text: str) -> str | None:
    """Обробка одного повідомлення. Повертає відповідь або None (ігнор)."""
    profile_reply = process_profile_command(text)
    if profile_reply is not None:
        return profile_reply
    food_reply = process_food_command(text)
    if food_reply is not None:
        return food_reply
    t = text.strip().lower()
    if t == "/coach_report":
        try:
            from coach_report import coach_report
            return coach_report(_get_garmin_cached())
        except Exception as error:
            logger.warning("Звіт для тренера недоступний: %s", type(error).__name__)
            return "⚠️ Не вдалося сформувати звіт для тренера. Спробуй пізніше."
    # /-команди (нативне меню Telegram) → мапінг на текстові
    SLASH_MAP = {
        "/menu": "меню", "/help": "меню", "/start": "меню",
        "/analyze": "аналіз", "/legend": "показники",
        "/agent": "агент", "/stop": "стоп",
    }
    if t in SLASH_MAP:
        t = SLASH_MAP[t]

    # Меню
    if t == "меню":
        return ac.MENU_TEXT

    # Перемикач AI-режиму (працює завжди, в обох режимах)
    if t in AI_TOGGLE_WORDS:
        if ast.is_ai_mode():
            ast.set_ai_mode(False)
            return ("🔄 AI-режим ВИМКНЕНО.\n"
                    "Знову як до AI-агента: надішли 'агент'.")
        ast.set_ai_mode(True)
        return ("🤖 AI-режим УВІМКНЕНО!\n"
                "Тепер пиши запитання — я читатиму YAZIO й Garmin і відповідатиму. "
                "Нічого не записуватиму в AI-режимі.\n"
                "Звіти й аналіз доступні; зміна ваги, тиску й профілю заблокована до виходу.\n"
                "Вимкнути: надішли 'агент' ще раз.")

    if t == "стоп" or re.fullmatch(r"/done(?:\s+\d{1,4})?", t):
        return "Челенджі вимкнені. Відстежую силові та кардіо з Garmin Connect."

    # Текстові дублі кнопок
    if t in ("показники", "легенда"):
        return ac.LEGEND_TEXT
    if t in ("аналіз", "аналіз тренування", "останнє тренування"):
        return analyze_last_workout()

    # AI-режим: усі неформальні запити лише читають дані, без записів
    if ast.is_ai_mode():
        return ask_gemini(text)

    # Вага
    weight = parse_weight(text)
    if weight is not None:
        try:
            return log_weight_to_garmin(weight)
        except Exception as e:
            logger.error(f"Помилка запису ваги: {e}")
            return f"❌ Не вдалось записати вагу в Garmin: {e}"

    # Тиск
    bp = parse_bp(text)
    if bp is not None:
        systolic, diastolic, pulse = bp
        try:
            return log_bp_to_garmin(systolic, diastolic, pulse)
        except Exception as e:
            logger.error(f"Помилка запису тиску: {e}")
            # fallback: локальний запис
            ast.add_local_bp(systolic, diastolic, pulse,
                             datetime.now(KYIV_TZ).isoformat())
            return (f"🩸 Тиск {systolic}/{diastolic} збережено локально "
                    f"(Garmin недоступний). Врахую в звітах.")

    # Невідоме повідомлення — підказка, щоб бот ніколи не мовчав
    return ("🤔 Не зрозумів. Ось що я вмію:\n"
            "• вага: 106,7 або 106,7 кг\n"
            "• тиск: 130/80 або 130/80/72\n"
            "• аналіз — розбір останнього тренування\n"
            "• показники — легенда метрик\n"
            "• агент — AI-режим (звертайся як до AI-асистента)")


def handle_update(update: dict, allowed_chat: str) -> bool:
    """Обробляє один update (callback або повідомлення). True якщо була відповідь."""
    # Натискання inline-кнопки
    callback = update.get("callback_query")
    if callback:
        chat_id = str(callback.get("message", {}).get("chat", {}).get("id", ""))
        data = callback.get("data", "")
        answer_callback_query(callback.get("id", ""))
        if chat_id == allowed_chat and data:
            edit_callback_message(callback)
            logger.info(f"Callback: {data}")
            reply = handle_callback(data)
            if reply:
                send_telegram(reply)
                return True
        return False

    message = update.get("message", {})
    chat_id = str(message.get("chat", {}).get("id", ""))
    text = message.get("text", "")
    if chat_id != allowed_chat:
        return False
    if message.get("photo"):
        send_telegram("Фото не обробляю. Скористайся кнопками або постав запитання в AI-режимі.")
        return True
    if not text:
        if message:
            send_telegram("🤔 Надішли текст або скористайся кнопками внизу чату.")
            return True
        return False
    logger.info("Отримано текстове повідомлення")
    text = text.strip()
    try:
        if text in {"Додати їжу", "Штрихкод", "Підтвердити страву", "Скасувати оцінку", "Видалити останній запис", "Їжа за день", "Змінити профіль"}:
            ast.update_state(bot_input_mode=None, barcode_product=None)
            send_telegram("Скористайся оновленими кнопками внизу чату.")
            return True
        if text in INPUT_BUTTONS:
            mode, reply = INPUT_BUTTONS[text]
            ast.update_state(bot_input_mode=mode, barcode_product=None)
            send_telegram(reply)
            return True
        state = ast.read_state()
        mode = state.get("bot_input_mode")
        if mode in ("food", "barcode", "barcode_weight"):
            ast.update_state(bot_input_mode=None, barcode_product=None)
            if text not in BUTTON_COMMANDS and not text.startswith("/"):
                return False
            mode = None
        if text in BUTTON_COMMANDS or text.startswith("/"):
            if mode:
                ast.update_state(bot_input_mode=None, barcode_product=None)
            text = BUTTON_COMMANDS.get(text, text)
        elif mode:
            if mode == "weight" and parse_weight(text) is None:
                send_telegram("Не вдалося прочитати вагу. Надішли, наприклад, 95,5 кг.")
                return True
            if mode == "pressure" and parse_bp(text) is None:
                send_telegram("Не вдалося прочитати тиск. Надішли, наприклад, 120/80.")
                return True
            ast.update_state(bot_input_mode=None, barcode_product=None)
            if mode == "profile":
                text = "/profile " + text
    except Exception as error:
        logger.warning("Не вдалося обробити режим введення: %s", type(error).__name__)
        send_telegram("⚠️ Тимчасово недоступне сховище. Спробуй пізніше.")
        return True
    reply = process_text(text)
    if reply:
        send_telegram(reply)
        return True
    return False


def run_once():
    """Одноразовий прохід getUpdates (поточний режим bot_poll)."""
    offset = ast.get_telegram_offset()
    updates = get_updates(offset)
    if not updates.get("ok"):
        logger.warning("getUpdates повернув помилку — пропуск циклу")
        return

    processed = 0
    new_offset = offset
    for update in updates.get("result", []):
        new_offset = update["update_id"]
        if handle_update(update, str(os.environ["TELEGRAM_CHAT_ID"])):
            processed += 1

    if new_offset is not None:
        ast.set_telegram_offset(new_offset)

    logger.info(f"Цикл завершено. Оброблено повідомлень: {processed}")
    print(f"Оброблено: {processed}")


def scheduled_report_jobs(now: datetime, completed: dict) -> list[tuple[str, str, list[str]]]:
    jobs = []
    day = now.date().isoformat()
    if now.hour >= 8 and completed.get("render_daily_finished") != day:
        jobs.append(("daily", day, ["daily_check.py", "--telegram"]))
    week = now.date().isocalendar()
    week_key = f"{week.year}-w{week.week:02d}"
    if now.weekday() == 6 and now.hour >= 18 and completed.get("render_weekly_finished") != week_key:
        jobs.append(("weekly", week_key, ["weekly_report.py"]))
    return jobs


def report_failure(kind: str):
    if kind != "daily":
        return
    try:
        if storage.claim_notification("daily_failure_active"):
            ast.update_state(daily_failure_active=True)
            if not send_telegram("⚠️ Не вдалося доставити ранковий звіт. Повторю спробу за годину."):
                storage.release_notification("daily_failure_active")
                ast.update_state(daily_failure_active=False)
    except Exception as error:
        logger.warning("Не вдалося повідомити про збій звіту: %s", type(error).__name__)


def run_report_scheduler(stop: threading.Event):
    completed = None
    next_attempt = {"daily": 0.0, "weekly": 0.0}
    while not stop.is_set():
        try:
            if completed is None:
                completed = ast.read_state()
            now = datetime.now(KYIV_TZ)
            for kind, period, command in scheduled_report_jobs(now, completed):
                if stop.is_set() or time.monotonic() < next_attempt[kind]:
                    continue
                next_attempt[kind] = time.monotonic() + 3600
                try:
                    print(f"Render scheduler: running {kind} report for {period}", flush=True)
                    result = subprocess.run(
                        [sys.executable, "-u", *command],
                        cwd=Path(__file__).parent,
                        env={**os.environ, "TZ": "Europe/Kyiv"},
                        timeout=900,
                        check=False,
                    )
                    if result.returncode != 0:
                        print(f"Render scheduler: {kind} report failed; retrying within one hour", flush=True)
                        logger.warning("Звіт %s завершився з кодом %s", kind, result.returncode)
                        report_failure(kind)
                        continue
                    key = f"render_{kind}_finished"
                    ast.update_state(**{key: period})
                    completed[key] = period
                    print(f"Render scheduler: {kind} report completed for {period}", flush=True)
                except (OSError, subprocess.TimeoutExpired) as error:
                    print(f"Render scheduler: {kind} report failed; retrying within one hour", flush=True)
                    logger.warning("Звіт %s не виконано: %s", kind, type(error).__name__)
                    report_failure(kind)
        except Exception as error:
            print(f"Render scheduler: unavailable ({type(error).__name__}); retrying", flush=True)
            logger.warning("Планувальник звітів недоступний: %s", type(error).__name__)
        stop.wait(20)


def run_loop(max_seconds: int):
    """Безперервний long-poll режим: кнопки відповідають за секунди.
    Використовується лише коли репо публічне (Actions хвилини безлімітні)."""
    offset = ast.get_telegram_offset()
    deadline = time.monotonic() + max_seconds
    processed = 0
    last_beat = time.monotonic()
    logger.info(f"Loop-режим: {max_seconds} c, offset={offset}")

    while time.monotonic() < deadline:
        updates = get_updates(offset, long_poll_sec=50)
        if not updates.get("ok"):
            time.sleep(30)  # назад після помилки мережі/API
            continue
        for update in updates.get("result", []):
            offset = update["update_id"]
            try:
                handled = handle_update(update, str(os.environ["TELEGRAM_CHAT_ID"]))
                if handled:
                    processed += 1
                ast.set_telegram_offset(offset)
            except Exception as error:
                logger.warning("Помилка обробки повідомлення %s: %s", type(error).__name__, error)
                if not send_telegram("⚠️ Не вдалося обробити повідомлення. Спробуй ще раз або вибери кнопку."):
                    raise
                time.sleep(5)
                break
        if time.monotonic() - last_beat > 600:
            last_beat = time.monotonic()
            logger.info(f"Пульс: оброблено {processed}")
            print(f"Пульс: оброблено {processed}", flush=True)

    logger.info(f"Loop завершено. Оброблено: {processed}")
    print(f"Loop завершено. Оброблено: {processed}")


def main():
    load_env()
    if not os.environ.get("TELEGRAM_BOT_TOKEN") or not os.environ.get("TELEGRAM_CHAT_ID"):
        logger.error("Telegram не налаштований")
        sys.exit(1)
    run_once()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true",
                        help="Безперервний long-poll режим (24/7 bot)")
    parser.add_argument("--max-seconds", type=int, default=18900,
                        help="Максимальна тривалість loop-режиму (сек)")
    args = parser.parse_args()
    if args.loop:
        load_env()
        stop = threading.Event()
        scheduler = None
        if os.environ.get("RENDER_SERVICE_TYPE") == "worker":
            print("Render scheduler: started (Europe/Kyiv)", flush=True)
            scheduler = threading.Thread(target=run_report_scheduler, args=(stop,))
            scheduler.start()
        try:
            run_loop(args.max_seconds)
        finally:
            stop.set()
            if scheduler:
                scheduler.join()
    else:
        main()
