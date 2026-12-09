from __future__ import annotations

import base64
import io
import json
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import Mock, patch

import ai_agent
import bot_listener as bot
import health_history
import storage
import sync_history
import weather


class StorageTests(unittest.TestCase):
    def test_conversation_keeps_recent_and_relevant_old_messages(self):
        recent = [{"id": 10, "role": "user", "kind": "text", "content": "А завтра?"}]
        old = [{"id": 2, "role": "assistant", "kind": "text", "content": "Прогноз"}]
        with patch.object(storage, "db_call", side_effect=[recent, old]) as call:
            result = storage.ai_conversation("А завтра?")
        self.assertEqual([item["id"] for item in result], [2, 10])
        self.assertEqual(call.call_args_list[0].args[0], "ai_history_recent")
        self.assertEqual(call.call_args_list[1].args[0], "ai_history_search")

    def test_message_kind_and_size_are_bounded(self):
        with patch.object(storage, "db_call") as call:
            storage.save_ai_message("user", "voice", " текст ", 42)
        payload = call.call_args.args[1]
        self.assertEqual((payload["kind"], payload["content"], payload["message_id"]), ("voice", "текст", 42))
        with self.assertRaises(ValueError):
            storage.save_ai_message("admin", "text", "forbidden")


class GeminiTests(unittest.TestCase):
    def test_gemini_client_stays_open_until_response_then_closes(self):
        client = Mock()
        client.models.generate_content.return_value = SimpleNamespace(text="OK")
        with patch.object(ai_agent, "gemini_client", return_value=client):
            response = ai_agent._generate_content(model="test", contents=[])
        self.assertEqual(response.text, "OK")
        client.close.assert_called_once_with()

    def test_history_tools_media_and_real_sources(self):
        source = SimpleNamespace(web=SimpleNamespace(uri="https://example.com/news", title="News"))
        response = SimpleNamespace(candidates=[SimpleNamespace(
            content=SimpleNamespace(parts=[SimpleNamespace(text="Відповідь", thought=False)]),
            grounding_metadata=SimpleNamespace(grounding_chunks=[source]),
        )])
        client = Mock()
        client.models.generate_content.return_value = response
        with patch.object(ai_agent, "gemini_client", return_value=client):
            text, sources = ai_agent.answer(
                "Опиши зображення", "Система", "Контекст",
                [{"role": "user", "content": "Перше"}, {"role": "assistant", "content": "Друге"}],
                b"image", "image/jpeg",
            )
        self.assertEqual(text, "Відповідь")
        self.assertEqual(sources, [("News", "https://example.com/news")])
        kwargs = client.models.generate_content.call_args.kwargs
        self.assertEqual(kwargs["contents"][1]["role"], "model")
        self.assertEqual(kwargs["contents"][-1]["parts"][0].inline_data.mime_type, "image/jpeg")
        self.assertEqual(kwargs["config"].tools, [])

    def test_search_uses_interactions_citations_and_no_server_storage(self):
        annotation = SimpleNamespace(url="https://example.com/news", title="News")
        block = SimpleNamespace(annotations=[annotation])
        interaction = SimpleNamespace(
            output_text="Актуальна відповідь",
            steps=[SimpleNamespace(content=[block])],
        )
        client = Mock()
        client.interactions.create.return_value = interaction
        with patch.object(ai_agent, "gemini_client", return_value=client):
            text, sources = ai_agent.answer("Знайди актуальні новини", "Система", "", [])
        self.assertEqual(text, "Актуальна відповідь")
        self.assertEqual(sources, [("News", "https://example.com/news")])
        kwargs = client.interactions.create.call_args.kwargs
        self.assertEqual(kwargs["tools"], [{"type": "google_search"}, {"type": "url_context"}])
        self.assertIs(kwargs["store"], False)
        client.close.assert_called_once_with()

    def test_history_context_is_bounded_and_keeps_relevant_old(self):
        history = ([{"role": "user", "content": f"old-{index}" + "x" * 5000} for index in range(20)]
                   + [{"role": "assistant", "content": f"recent-{index}" + "x" * 5000} for index in range(40)])
        result = ai_agent._history_contents(history)
        self.assertEqual(len(result), 15)
        self.assertTrue(result[0]["parts"][0]["text"].startswith("old-15"))
        self.assertTrue(result[-1]["parts"][0]["text"].startswith("recent-39"))
        self.assertLessEqual(sum(len(item["parts"][0]["text"]) for item in result), 60000)

    def test_tts_is_converted_to_ogg_opus_without_files(self):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24000)
            wav.writeframes(b"\0\0" * 2400)
        interaction = SimpleNamespace(output_audio=SimpleNamespace(data=base64.b64encode(buffer.getvalue())))
        client = Mock()
        client.interactions.create.return_value = interaction
        with patch.object(ai_agent, "gemini_client", return_value=client):
            result = ai_agent.synthesize_speech("Тест")
        self.assertTrue(result.startswith(b"OggS"))
        self.assertGreater(len(result), 100)
        self.assertEqual(client.interactions.create.call_args.kwargs["response_format"], {"type": "audio"})
        client.close.assert_called_once_with()


class ContextTests(unittest.TestCase):
    def test_general_chat_does_not_load_health_or_weather(self):
        with patch.object(bot, "_garmin_snapshot") as garmin, patch("health_history.history_context") as history, patch("weather.weather_context", return_value=None):
            context, sources = bot.get_ai_context("Розкажи цікавий факт", [])
        self.assertNotIn("HRV", context)
        self.assertEqual(sources, [])
        garmin.assert_not_called()
        history.assert_not_called()

    def test_weather_is_sourced_and_health_is_only_on_demand(self):
        with patch.object(bot, "_garmin_snapshot", return_value="HRV: 50"), patch("health_history.history_context", return_value="Архів"), patch("weather.weather_context", return_value=("Прогноз", "https://open-meteo.com/")):
            context, sources = bot.get_ai_context("Чи йти на тренування за погодою?", [])
        self.assertIn("HRV: 50", context)
        self.assertIn("Прогноз", context)
        self.assertEqual(sources, [("Open-Meteo", "https://open-meteo.com/")])

    def test_weather_hourly_window_starts_at_current_hour(self):
        times = [f"2026-12-09T{hour:02d}:00" for hour in range(24)] + [f"2026-12-10T{hour:02d}:00" for hour in range(24)]
        location = {"results": [{"name": "Хотянівка", "latitude": 50.6, "longitude": 30.2, "admin1": "Київ"}]}
        forecast = {
            "current": {"time": "2026-12-09T12:30", "weather_code": 1, "temperature_2m": 5,
                        "apparent_temperature": 3, "wind_speed_10m": 10, "wind_gusts_10m": 15,
                        "relative_humidity_2m": 70},
            "current_units": {"temperature_2m": "°C", "apparent_temperature": "°C", "wind_speed_10m": "км/год", "wind_gusts_10m": "км/год"},
            "hourly": {"time": times, "temperature_2m": [5] * 48},
            "daily": {"time": ["2026-12-09"]},
        }
        weather._CACHE.update(expires=0, text="", source="")
        with patch.object(weather, "_get", side_effect=[location, forecast]):
            context, _ = weather.weather_context("погода")
        hourly_line = next(line for line in context.splitlines() if line.startswith("Найближчі"))
        self.assertIn('"2026-12-09T12:00"', hourly_line)
        self.assertNotIn('"2026-12-09T00:00"', hourly_line)

    def test_history_distinguishes_recent_details_and_old_months(self):
        garmin = [
            {"day": "2025-01-10", "data": {"sleep_hours": 7, "activities": []}},
            {"day": "2026-12-08", "data": {"sleep_hours": 8, "weight_kg": 90}},
        ]
        food = [{"day": "2026-12-08", "kcal": 1800, "protein": 100, "fat": None, "carbs": 150}]
        with patch.object(storage, "db_call", side_effect=[garmin, food]):
            result = health_history.history_context()
        self.assertIn("2026-12-08: сон 8.0", result)
        self.assertIn("Garmin 2025-01", result)
        self.assertIn("sleep_hours середнє 7.0", result)
        self.assertIn("жири", result)
        self.assertNotIn("жири г 0", result)

    def test_activity_does_not_turn_missing_duration_into_zero(self):
        activity = sync_history._activity({"activityName": "Ходьба"})
        self.assertNotIn("duration_min", activity)
        line = health_history._activity_line(activity)
        self.assertEqual(line, "Ходьба")


class MediaAndAccessTests(unittest.TestCase):
    def test_oversized_file_is_rejected_before_network(self):
        with patch.object(bot.urllib.request, "urlopen") as network:
            with self.assertRaises(ValueError):
                bot.telegram_media("id", "photo", 20_000_000)
        network.assert_not_called()

    def test_unauthorized_media_and_callback_do_nothing(self):
        with patch.object(bot, "process_media_message") as media, patch.object(storage, "clear_ai_history") as clear:
            self.assertFalse(bot.handle_update({"message": {"chat": {"id": "other"}, "photo": [{}]}}, "allowed"))
            self.assertFalse(bot.handle_update({"callback_query": {"message": {"chat": {"id": "other"}}, "data": "clear_ai_history_confirm"}}, "allowed"))
        media.assert_not_called()
        clear.assert_not_called()

    def test_clear_history_needs_explicit_callback_confirmation(self):
        update = {"callback_query": {"id": "1", "message": {"chat": {"id": "allowed"}}, "data": "clear_ai_history_confirm"}}
        with patch.object(bot, "answer_callback_query"), patch.object(bot, "edit_callback_message"), patch.object(bot, "send_telegram", return_value=True), patch.object(storage, "clear_ai_history") as clear:
            self.assertTrue(bot.handle_update(update, "allowed"))
        clear.assert_called_once()

    def test_voice_is_transcribed_but_never_becomes_weight_command(self):
        message = {"message_id": 9, "chat": {"id": "allowed"}, "voice": {"file_id": "v", "duration": 3}}
        with patch.object(bot.ast, "is_ai_mode", return_value=True), patch.object(bot, "telegram_media", return_value=(b"OggS", "audio/ogg")), patch("ai_agent.transcribe_audio", return_value="95,5 кг"), patch.object(bot, "ask_gemini", return_value="Це схоже на вагу, але я нічого не записую.") as ask, patch.object(bot, "send_telegram", return_value=True), patch.object(bot, "send_ai_response", return_value=True), patch.object(bot, "log_weight_to_garmin") as write:
            self.assertTrue(bot.handle_update({"message": message}, "allowed"))
        self.assertEqual(ask.call_args.kwargs["kind"], "voice")
        write.assert_not_called()

    def test_ai_reply_has_voice_button_and_stores_text_not_media(self):
        with patch.object(storage, "create_voice_reply", return_value="00000000-0000-0000-0000-000000000001"), patch.object(bot, "send_telegram", return_value=True) as send:
            bot.send_ai_response("Відповідь")
        markup = send.call_args.args[1]
        self.assertEqual(markup["inline_keyboard"][0][0]["text"], "Озвучити")


if __name__ == "__main__":
    unittest.main()
