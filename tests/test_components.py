import io
import threading
import time
import unittest
from contextlib import closing
from unittest.mock import patch

from bugsy.config import Settings, VoiceConfig
from bugsy.phrases import PhraseBuffer
from bugsy.synth import SynthServer
from bugsy.talker import PocketPool, SynthesisClient
from bugsy.tools import execute, validate
from bugsy.wire import json_record, percentiles, record, records


class ConfigurationTest(unittest.TestCase):
    def test_defaults(self):
        config = Settings.read({})
        self.assertEqual((config.thinker, config.dtype, config.tts), ("1.7B", "float16", "pocket-tts"))
        self.assertGreater(config.max_slots, 2048)
        self.assertEqual(VoiceConfig.read({}).conditioning, "alba")

    def test_bad_settings(self):
        invalid = [
            {"THINKER_QUANTIZATION": "fp8"}, {"THINKER_DEVICE": "mps"}, {"TOOL_DELAY_MS": "-1"},
            {"TTS_PHRASE_MIN": "92", "TTS_PHRASE_MAX": "40"}, {"USER_CAPTIONS": "yes"},
            {"TTS_BACKEND": "dots", "TTS_VOICE_REFERENCE": "/voices/a.wav"},
        ]
        for env in invalid:
            with self.subTest(env=env), self.assertRaises(ValueError):
                Settings.read(env)
        for env in [{"TTS_DEVICE": "cuda"}, {"TTS_VOICE_REFERENCE": "missing.wav"},
                    {"TTS_VOICE_REFERENCE": "a.wav", "TTS_VOICE_EMBEDDING": "b.safetensors"}]:
            with self.subTest(env=env), self.assertRaises(ValueError):
                VoiceConfig.read(env)


class PhraseTest(unittest.TestCase):
    def test_order_punctuation_and_streaming(self):
        buffer = PhraseBuffer(12, 75, .3)
        buffer.append("Ask Dr. Kelly for the 2.5 mg instructions. Then please open recor", 0)
        self.assertEqual(buffer.take(0), "Ask Dr. Kelly for the 2.5 mg instructions.")
        self.assertEqual(buffer.take(1), "Then please open")
        buffer.append("dings.", 1)
        self.assertIsNone(buffer.take(1))
        self.assertEqual(buffer.take(1, final=True), "recordings.")
        self.assertIsNone(buffer.take(1, final=True))

    def test_wait_boundary_and_markup(self):
        buffer = PhraseBuffer(14, 85, .25)
        buffer.append("Please check your device <|im_", 0)
        self.assertIsNone(buffer.take(.1))
        buffer.append("end|>and the electrocardio", .2)
        self.assertEqual(buffer.take(.3), "Please check your device and the")
        buffer.append("gram.", .4)
        self.assertEqual(buffer.take(.4, final=True), "electrocardiogram.")

    def test_tool_envelope_is_filtered_across_deltas(self):
        buffer = PhraseBuffer(8, 80, .2)
        buffer.append("I can help. <tool_call><function=delegate>PRIVATE", 0)
        self.assertEqual(buffer.take(1), "I can help.")
        self.assertIsNone(buffer.take(1))
        buffer.append("</function></tool_call>Open the Device screen.", 1)
        self.assertEqual(buffer.take(2, final=True), "Open the Device screen.")

    def test_maximum_break_prefers_whole_words(self):
        buffer = PhraseBuffer(8, 24, 1)
        buffer.append("Keep listening while the device is connecting over Bluetooth.", 0)
        phrases = []
        while phrase := buffer.take(0, final=True):
            self.assertLessEqual(len(phrase), 24)
            phrases.append(phrase)
        self.assertEqual(" ".join(phrases), "Keep listening while the device is connecting over Bluetooth.")


class ToolTest(unittest.TestCase):
    def test_success_and_schema_errors(self):
        self.assertEqual(execute("get_device_status", {})["battery_percent"], 85)
        self.assertEqual(execute("get_latest_recording", {})["recording_id"], "REC-001")
        self.assertEqual(execute("navigate_to_screen", {"screen": "recordings"})["screen"], "recordings")
        self.assertTrue(execute("search_device_help", {"query": "How do I connect?"})["matches"])
        for name, args in [("delegate", {}), ("navigate_to_screen", {"screen": "settings"}),
                           ("get_device_status", {"extra": True}), ("search_device_help", {"query": " "})]:
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                validate(name, args)


class WireTest(unittest.TestCase):
    def test_order_and_terminal(self):
        payload = record(b"A", b"\x01\x00") + record(b"A", b"\x02\x00") + json_record(b"D", {"rtf": .3})
        self.assertEqual(list(records(io.BytesIO(payload))), [
            (b"A", b"\x01\x00"), (b"A", b"\x02\x00"), (b"D", b'{"rtf":0.3}'),
        ])
        for truncated in (payload[:2], payload[:-1], payload[:7]):
            with self.assertRaises(OSError):
                list(records(io.BytesIO(truncated)))

    def test_percentiles(self):
        self.assertEqual(percentiles([]), {})
        self.assertEqual(percentiles([5, 3, 1, 2, 6, 4]), {"p50": 3, "p95": 6, "p99": 6})


class MockVoice:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.stopped = threading.Event()

    def generate(self, phrase, stop):
        self.started.set()
        yield b"\x01\x00" * 960
        while not self.release.is_set():
            if stop.wait(.005):
                self.stopped.set()
                return
        yield b"\x02\x00" * 960


class TalkerIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.voice = MockVoice()
        self.server = SynthServer(("127.0.0.1", 0), self.voice)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01})
        self.thread.start()
        self.client = SynthesisClient(f"http://127.0.0.1:{self.server.server_port}")
        self.client.health()
        self.pool = PocketPool(self.client, (8, 60, .05), "".join)
        self.session = self.pool.open(7)

    def tearDown(self):
        self.voice.release.set()
        self.pool.shutdown()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def until(self, predicate):
        result = []
        for _ in range(160):
            result.extend(self.session.poll())
            if predicate(result):
                return result
            time.sleep(.01)
        self.fail(f"Timed out waiting for Talker events: {[event[:3] for event in result]}")

    def start(self, rid):
        self.session.send(("start", rid, 1))
        self.session.send(("token", rid, "This phrase is ready. ", None))

    def test_streams_and_waits_for_playback_receipt(self):
        self.start(1)
        first = self.until(lambda batch: any(event[0] == "audio24" for event in batch))
        self.assertEqual(next(event[2] for event in first if event[0] == "audio24"), 0)
        self.assertFalse(self.voice.release.is_set())
        self.session.send(("finished", 1))
        self.voice.release.set()
        rest = self.until(lambda batch: any(event[0] == "end24" for event in batch))
        self.assertIn(("end24", 1, 1920), rest)
        self.assertIn(("audio24", 1, 960, b"\x02\x00" * 960), rest)
        self.assertFalse(any(event[0] == "done" for event in rest))
        self.pool.progress(7, 1, 1920)
        self.assertIn(("done", 1, "eos"), self.until(lambda batch: bool(batch)))

    def test_yield_invalidates_active_and_pending_replies(self):
        self.start(1)
        self.assertTrue(self.voice.started.wait(1))
        self.start(2)
        self.session.send(("yield", 1))
        self.assertTrue(self.voice.stopped.wait(1))
        dropped = self.session.poll()
        self.assertIn(("cancel", 1, "yield", 0, ""), dropped)
        self.assertIn(("cancel", 2, "yield", 0, ""), dropped)
        self.assertFalse(any(event[0] == "audio24" for event in dropped))
        self.assertFalse(self.session.replies)
        self.voice.release.set()
        self.start(3)
        emitted = self.until(lambda batch: any(event[0] == "audio24" for event in batch))
        self.assertTrue(all(event[1] == 3 for event in emitted if event[0] == "audio24"))
        self.pool.close(7)
        self.assertNotIn(7, self.pool.sessions)


class PocketInitialisationTest(unittest.TestCase):
    def test_explicit_cpu_model_and_precomputed_voice(self):
        import sys
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import Mock
        from bugsy.synth import PocketVoice

        with TemporaryDirectory(dir="/tmp") as folder:
            file = Path(folder) / "voice.safetensors"
            file.touch()
            model = Mock(device=SimpleNamespace(type="cpu"), sample_rate=24000)
            loader = Mock(return_value=model)
            threads = Mock()
            with patch.dict(sys.modules, {"torch": SimpleNamespace(set_num_threads=threads),
                                          "pocket_tts": SimpleNamespace(TTSModel=SimpleNamespace(load_model=loader))}):
                PocketVoice(VoiceConfig.read({"TTS_VOICE_EMBEDDING": str(file)}))
            loader.assert_called_once_with(language="english")
            threads.assert_called_once_with(2)
            model.get_state_for_audio_prompt.assert_called_once_with(file, truncate=True)
