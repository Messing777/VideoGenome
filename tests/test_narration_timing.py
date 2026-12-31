import json
import tempfile
import unittest
import wave
from pathlib import Path

from videogenome.blueprint import validate_blueprint
from videogenome.compiler import ProductionError
from videogenome.narration_timing import plan_narration_timing


class NarrationTimingTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "templates/educational/narrated-slides/blueprint.json"
        self.blueprint = json.loads(path.read_text())
        self.scene = self.blueprint["scenes"][1]
        self.scene["narration_timing"] = {
            "track": "narration_1", "min_frames": 48, "max_frames": 192, "pause_frames": 6,
        }
        self.blueprint["schema_version"] = "0.7.0"
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.clip = Path(temp.name) / "voice.wav"

    def plan(self, samples):
        with wave.open(str(self.clip), "wb") as audio:
            audio.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x01\x00" * samples)
        return plan_narration_timing(self.blueprint, {"slide_1_voice": self.clip})

    def test_measured_clip_controls_cut_and_pause(self):
        short = self.plan(48000)
        long = self.plan(96001)
        self.assertEqual([scene["start_frame"] for scene in short["scenes"]], [0, 48, 96, 240, 384])
        self.assertEqual(short["scenes"][1]["pause_frames"], 18)
        self.assertEqual(long["scenes"][1], {
            "scene_id": "slide_1", "start_frame": 48, "duration_frames": 61,
            "input_ref": "slide_1_voice", "speech_frames": 49, "lead_frames": 6, "pause_frames": 6,
        })
        self.assertEqual(long["scenes"][2]["start_frame"], 109)
        self.assertEqual(long, self.plan(96001))

    def test_exact_limit_and_one_sample_over(self):
        self.assertEqual(self.plan(360000)["scenes"][1]["duration_frames"], 192)
        with self.assertRaisesRegex(ProductionError, r"slide_1_voice.*by 1 frame"):
            self.plan(360001)

    def test_exact_limit_with_nonterminating_decimal_duration(self):
        # 181 frames at 24 fps end at 7.541666... seconds. ffprobe's
        # six-decimal duration rounds up, but 362000 samples at 48 kHz
        # fit exactly. One more sample really does require another frame.
        self.scene["narration_timing"]["max_frames"] = 193
        exact = self.plan(362000)["scenes"][1]
        self.assertEqual(exact["speech_frames"], 181)
        self.assertEqual(exact["duration_frames"], 193)
        with self.assertRaisesRegex(ProductionError, r"slide_1_voice.*by 1 frame"):
            self.plan(362001)

    def test_invalid_bounds_and_track_are_reported(self):
        self.scene["narration_timing"].update(min_frames=193, track="unknown")
        errors = validate_blueprint(self.blueprint)
        self.assertTrue(any("min_frames must not exceed max_frames" in error for error in errors))
        self.assertTrue(any("unknown audio track" in error for error in errors))

    def test_fixed_scenes_keep_their_original_frames(self):
        del self.scene["narration_timing"]
        self.blueprint["schema_version"] = "0.5.0"
        plan = plan_narration_timing(self.blueprint, {})
        self.assertEqual(plan["total_frames"], 528)
        self.assertEqual([scene["duration_frames"] for scene in plan["scenes"]], [48, 144, 144, 144, 48])
