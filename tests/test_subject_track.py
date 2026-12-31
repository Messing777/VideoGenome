"""Static cover crops: job validation and decoded-frame regression tests."""
import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from videogenome.compiler import ROOT, ProductionError, compile_job, sha256_file
from videogenome.render import _render_segment, _subject_filter


class SubjectFixture:
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.image = self.root / "marker.ppm"
        self.image.write_bytes(b"P6\n320 180\n255\n" + bytes(320 * 180 * 3))
        self.blueprint = json.loads(
            (ROOT / "templates/reference/hybrid-assembly-smoke/blueprint.json").read_text()
        )
        self.blueprint.update(id="test.subject-track", schema_version="0.6.0")
        self.blueprint["inputs"] = {"still_source": self.blueprint["inputs"]["still_source"]}
        self.blueprint["scenes"] = [self.blueprint["scenes"][1]]
        self.blueprint["output"].update(width=640, height=360, formats={
            "9x16": {"width": 324, "height": 576}, "1x1": {"width": 360, "height": 360},
        })
        self.shot = self.blueprint["scenes"][0]["shots"][0]
        self.shot["duration_frames"] = self.blueprint["scenes"][0]["duration_frames"] = 3
        asset = {"path": self.image.name, "kind": "image",
                 "origin": {"type": "owned", "description": "Synthetic marker"},
                 "rights": {"cleared": True, "license": "owned", "evidence": "Test fixture"}}
        self.job = {
            "job_schema": "0.1.0", "id": "test.subject", "template": self.blueprint["id"],
            "template_version": self.blueprint["version"], "inputs": {"still_source": "image"},
            "assets": {"image": asset},
            "shot_assets": {"product_still": {"asset": "image", "fit": "cover",
                "subject_track": {"x": 0.05, "y": 0.4, "width": 0.1, "height": 0.2}}},
        }
        self.binding = self.job["shot_assets"]["product_still"]

    def compile(self, format_id=None):
        templates = self.root / "templates"
        templates.mkdir(exist_ok=True)
        (templates / "blueprint.json").write_text(json.dumps(self.blueprint), encoding="utf-8")
        path = self.root / "job.json"
        path.write_text(json.dumps(self.job), encoding="utf-8")
        return compile_job(path, template_dirs=[templates], format=format_id)


class SubjectTrackTests(SubjectFixture, unittest.TestCase):
    def test_optional_track_propagates_to_each_plan(self):
        for ratio in ("16x9", "9x16", "1x1"):
            self.assertEqual(self.compile(ratio)["segments"][0]["subject_track"],
                             self.binding["subject_track"])
        del self.binding["subject_track"]
        self.assertNotIn("subject_track", self.compile()["segments"][0])

    def test_invalid_boxes(self):
        original = self.binding["subject_track"].copy()
        for fields in ({"x": -0.1}, {"width": 0}, {"height": 2}, {"x": 0.95},
                       {"y": 0.9}, {"x": float("nan")}, {"x": True}, {"extra": 0}):
            with self.subTest(fields=fields):
                self.binding["subject_track"] = {**original, **fields}
                with self.assertRaisesRegex(ProductionError, "subject_track"):
                    self.compile()

    def test_unsupported_combinations(self):
        self.binding["fit"] = "contain"
        with self.assertRaisesRegex(ProductionError, "subject_track requires"):
            self.compile()
        self.binding["fit"] = "cover"
        self.binding["in_seconds"] = 1
        with self.assertRaisesRegex(ProductionError, "subject_track requires"):
            self.compile()
        del self.binding["in_seconds"]
        self.shot["motion"] = {"type": "push_in", "amount": 0.08}
        with self.assertRaisesRegex(ProductionError, "subject_track requires"):
            self.compile()
        del self.shot["motion"]
        self.shot["kind"] = "footage"
        self.blueprint["inputs"]["still_source"]["type"] = "video"
        self.job["assets"]["image"]["kind"] = "video"
        with self.assertRaisesRegex(ProductionError, "subject_track requires"):
            self.compile()


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
class SubjectTrackRenderTests(SubjectFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        # The exact decimal box covers a 32 x 36 marker at (16, 72).
        pixels = b"".join(b"\xff\xff\xff" if 16 <= x < 48 and 72 <= y < 108 else b"\0\0\0"
                          for y in range(180) for x in range(320))
        self.image.write_bytes(b"P6\n320 180\n255\n" + pixels)

    def decode(self, plan, name):
        segment = plan["segments"][0]
        path = self.root / f"{name}.mkv"
        _render_segment(plan, segment, {"handle": 0, "fade_in": None, "fade_out": None},
                        self.root, path, self.root, None)
        return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path),
                                        "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"])

    def test_full_subject_in_every_format(self):
        for ratio in ("16x9", "9x16", "1x1"):
            with self.subTest(ratio=ratio):
                plan = self.compile(ratio)
                baseline = copy.deepcopy(plan)
                del baseline["segments"][0]["subject_track"]
                original = self.decode(baseline, f"plain-{ratio}")
                tracked = self.decode(plan, f"tracked-{ratio}")
                width, height = (plan["output"][k] for k in ("width", "height"))
                area = width * height
                scale = max(width / 320, height / 180)
                expected = 32 * 36 * scale * scale
                self.assertEqual(len(tracked), 3 * area)
                self.assertEqual(tracked[:area], tracked[-area:])
                self.assertAlmostEqual(sum(value > 200 for value in tracked[:area]),
                                       expected, delta=expected * 0.06)
                if ratio == "16x9":
                    self.assertEqual(tracked, original)
                else:
                    self.assertEqual(sum(value > 200 for value in original[:area]), 0)

    def test_decimal_exact_fit_in_decoded_pixels(self):
        plan = {"output": {"width": 32, "height": 180, "fps": 12},
                "assets": {"image": {"path": self.image.name, "sha256": sha256_file(self.image)}},
                "segments": [{"kind": "still_image", "shot_id": "marker", "asset_id": "image",
                              "fit": "cover", "start_frame": 0, "duration_frames": 3,
                              "subject_track": self.binding["subject_track"]}]}
        pixels = self.decode(plan, "exact-fit")
        expected = bytes(72 <= y < 108 for y in range(180) for _ in range(32))
        mask = bytes(value > 200 for value in pixels)
        self.assertEqual(mask, expected * 3)

    def test_impossible_box_errors_instead_of_clipping(self):
        self.binding["subject_track"] = {"x": 0, "y": 0, "width": 0.9, "height": 1}
        with self.assertRaisesRegex(ProductionError, "product_still.*does not fit"):
            self.decode(self.compile("9x16"), "impossible")

    def test_odd_offset_and_rounding(self):
        # An odd start is needed to keep a 32px crop exactly on its box.
        track = {"x": 0.053125, "y": 0.4, "width": 0.1, "height": 0.2}
        self.assertIn("crop=32:180:17:0:exact=1",
                      _subject_filter(self.image, 32, 180, 12, track))


if __name__ == "__main__":
    unittest.main()
