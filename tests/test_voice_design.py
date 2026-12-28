import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import Mock, patch

import neural
from studio_app import api, runtime, settings, store, voice_design, voice_profiles
from tests.test_queue_resume import wav


def request(action, **data):
    return api.dispatch("voice-design-" + action, data)


def audio(draft, variant):
    return voice_design.audio(draft, Path(variant["url"]).stem)


class VoiceDesign(unittest.TestCase):
    description = "Низкий бархатистый голос."
    text = "К вечеру ветер стих. Вдалеке зажглись первые огни."

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(settings, "ROOT", root))
        self.enterContext(patch.object(settings, "OUT", root / "studio"))
        self.enterContext(patch.object(settings, "WINDOWS", False))
        for key in ("VOICE_LABELS", "VOICES", "VOICE_KINDS"):
            self.enterContext(patch.object(settings, key, getattr(settings, key)))
        settings.load_voices()
        self.enterContext(patch.object(neural, "check_weights"))
        self.enterContext(patch.object(neural, "model_revision", return_value="rev"))
        self.enterContext(patch.object(voice_design, "drafts", {}))
        self.enterContext(patch.object(voice_design, "schedule_expiry"))
        self.enterContext(patch.object(runtime, "paused", False))
        self.enterContext(patch.object(runtime, "worker_stats", {}))
        self.pool = Mock()
        self.failures = set()
        self.pool.submit.side_effect = self.synthesize
        self.acquire = self.enterContext(
            patch.object(runtime, "acquire", return_value=self.pool)
        )
        self.release = self.enterContext(patch.object(runtime, "release"))
        self.jobs = []
        self.enterContext(
            patch.object(
                voice_design.executor, "submit",
                side_effect=lambda fn, *args: self.jobs.append((fn, args)),
            )
        )

    def synthesize(self, fn, text, target, *args):
        future = Future()
        index = self.pool.submit.call_count
        if index in self.failures:
            future.set_exception(RuntimeError("Ошибка синтеза"))
        else:
            wav(target, 4800 + 2 * index)
            future.set_result(dict(gpu=0, audio=0.1))
        return future

    def drain(self):
        while self.jobs:
            fn, args = self.jobs.pop(0)
            fn(*args)

    def start(self, **overrides):
        data = dict(description=self.description, text=self.text)
        data.update(overrides)
        result = request("start", **data)
        draft = result["draftId"]
        if "draftId" not in overrides:
            self.addCleanup(request, "cancel", draftId=draft)
        self.drain()
        return request("status", draftId=draft)

    def test_preview_then_save_second_sample_and_retry(self):
        result = self.start()
        self.assertEqual([v["status"] for v in result["variants"]], ["ready"] * 3)
        draft = result["draftId"]
        variant = result["variants"][1]
        selected = dict(draftId=draft, variantId=variant["variantId"])
        original = audio(draft, variant)
        self.assertTrue(original.startswith(b"RIFF"))
        self.assertEqual(variant["description"], self.description)
        self.assertEqual(variant["text"], self.text)
        phrase = "Вы слышали этот шум?"
        request("preview", **selected, text=phrase)
        self.drain()
        preview = request("status", draftId=draft)["preview"]
        self.assertEqual(preview["status"], "ready")
        self.assertEqual(preview["variantId"], selected["variantId"])
        self.assertNotEqual(audio(draft, preview), original)
        fn, text, target, ref, ref_text, *_ = self.pool.submit.call_args.args
        self.assertIs(fn, neural.synthesize_clone)
        self.assertEqual((text, Path(ref).read_bytes(), ref_text), (phrase, original, self.text))
        self.assertEqual(audio(draft, variant), original)
        saved = request("save", **selected, name="Смотритель")
        self.assertEqual(request("save", **selected, name="Смотритель"), saved)
        self.assertEqual(store.designed_catalog(), {saved["id"]: "Смотритель"})
        self.assertIsNone(audio(draft, variant))
        self.assertIsNone(audio(draft, preview))
        settings.load_voices()
        library = api.dispatch("library", {})
        self.assertEqual(library["voiceLabels"][saved["id"]], "Смотритель")
        path, text = voice_profiles.resolve(saved["id"])
        self.assertEqual((path.read_bytes(), text), (original, self.text))
        self.assertEqual(self.acquire.call_count, self.release.call_count)

    def test_failed_variants_and_retry_keep_last_good_audio(self):
        self.failures = {2, 4, 5, 6}
        with self.assertLogs("audiogen", "ERROR"):
            first = self.start()
        good, bad, other = first["variants"]
        self.assertEqual([good["status"], bad["status"], other["status"]], ["ready", "error", "ready"])
        self.assertTrue(bad["error"])
        draft = first["draftId"]
        original = audio(draft, good)
        with self.assertRaises(ValueError):
            request("save", draftId=draft, variantId=bad["variantId"], name="Диктор")
        with self.assertLogs("audiogen", "ERROR"):
            second = self.start(draftId=draft, description="Высокий голос")
        self.assertNotEqual(first["runId"], second["runId"])
        self.assertTrue(all(v["status"] == "error" for v in second["variants"]))
        self.assertEqual(audio(draft, good), original)
        self.assertIn(good["variantId"], [v["variantId"] for v in second["previous"]])
        third = self.start(draftId=draft)
        self.assertEqual(third["previous"], [])
        self.assertIsNone(audio(draft, good))
        self.assertEqual(self.acquire.call_count, self.release.call_count)

    def test_cannot_read_or_use_another_drafts_variant(self):
        first = self.start()
        second = self.start()
        variant = first["variants"][0]
        foreign = dict(draftId=second["draftId"], variantId=variant["variantId"])
        self.assertIsNone(audio(second["draftId"], variant))
        self.assertIsNone(voice_design.audio(first["draftId"], "../data.sqlite"))
        with self.assertRaises(ValueError):
            request("save", **foreign, name="Диктор")
        with self.assertRaises(ValueError):
            request("preview", **foreign, text="Проверка.")
        request("cancel", draftId=first["draftId"])
        self.assertIsNone(audio(first["draftId"], variant))
        self.assertTrue(audio(second["draftId"], second["variants"][0]))

    def test_cancel_before_start_discards_pending_generation(self):
        result = request("start", description=self.description, text=self.text)
        request("cancel", draftId=result["draftId"])
        self.drain()
        self.pool.submit.assert_not_called()
        self.assertEqual(store.designed_catalog(), {})

    def test_cancel_during_inference_discards_late_result(self):
        result = request("start", description=self.description, text=self.text)
        draft = result["draftId"]
        statuses = []

        def delayed(*args):
            state = request("status", draftId=draft)
            statuses.extend(v["status"] for v in state["variants"])
            request("cancel", draftId=draft)
            return self.synthesize(*args)

        self.pool.submit.side_effect = delayed
        self.drain()
        self.assertEqual(statuses, ["running", "queued", "queued"])
        self.pool.submit.assert_called_once()
        self.release.assert_called_once_with(self.pool)
        self.assertFalse((settings.OUT / "voice-drafts" / draft).exists())
        self.assertIsNone(voice_design.audio(draft, result["variants"][0]["variantId"]))

    def test_pause_before_and_after_acquiring_gpu(self):
        runtime.paused = True
        waiting = []

        def resume(timeout=None):
            waiting.append((self.acquire.call_count, self.release.call_count))
            runtime.paused = False

        def acquire(*args):
            if self.acquire.call_count == 1:
                runtime.paused = True
            return self.pool

        self.acquire.side_effect = acquire
        with patch.object(runtime.queue_changed, "wait", side_effect=resume):
            result = self.start()
        self.assertEqual(waiting, [(0, 0), (1, 1)])
        self.assertEqual([v["status"] for v in result["variants"]], ["ready"] * 3)
        self.assertEqual(self.pool.submit.call_count, 3)
        self.assertEqual(self.release.call_count, 4)

    def test_missing_weights_dont_hide_saved_voice(self):
        draft = self.start()
        saved = request(
            "save", draftId=draft["draftId"],
            variantId=draft["variants"][0]["variantId"], name="Диктор",
        )

        def require_design(kind):
            if kind == "design":
                raise FileNotFoundError("Нет модели VoiceDesign")

        with patch.object(neural, "check_weights", side_effect=require_design):
            library = api.dispatch("library", {})
            self.assertFalse(library["voiceDesign"]["design"])
            self.assertTrue(library["voiceDesign"]["base"])
            self.assertIn(saved["id"], library["voices"])
            with self.assertRaisesRegex(FileNotFoundError, "VoiceDesign"):
                request("start", description=self.description, text=self.text)
            self.assertEqual(voice_profiles.resolve(saved["id"])[1], self.text)

    def test_bounds_and_windows(self):
        inputs = dict(description=self.description, text=self.text)
        for key, bad in (
            ("description", [" ", None, "Я" * 501]),
            ("text", ["Я" * 39, "Я" * 241, 42]),
        ):
            for value in bad:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    request("start", **{**inputs, key: value})
        with patch.object(settings, "WINDOWS", True), self.assertRaises(ValueError):
            request("start", **inputs)
        self.pool.submit.assert_not_called()
        result = self.start(description="Я" * 500, text="Я" * 40)
        variant = result["variants"][0]
        selected = dict(draftId=result["draftId"], variantId=variant["variantId"])
        for bad in ("  ", "Я" * 241):
            with self.assertRaises(ValueError):
                request("preview", **selected, text=bad)
        for bad in ("  ", "Я" * 61, "Ryan"):
            with self.assertRaises(ValueError):
                request("save", **selected, name=bad)
        self.assertTrue(audio(result["draftId"], variant))
