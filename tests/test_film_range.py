"""Range capture must retain the full film's clock and encoder inputs."""
import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from videogenome.procedural.browser import capture_directed_film_range, _launch, _open_page
from videogenome.resources import DATA_ROOT


def film_spec(look="color-block", size=(320, 180)):
    return {
        "mode": "clock", "media": "video", "width": size[0], "height": size[1],
        "fps": 16, "duration_seconds": 6, "seed": 47,
        "params": {"look": look, "shots": [
            {"kind": "statement", "text": text, "seconds": 2, "transition": "carry"}
            for text in ("First line", "Second line", "Third line")
        ]},
    }


class RangeValidationTests(unittest.TestCase):
    def test_invalid_range_or_spec_does_not_open_browser(self):
        browser = Mock()
        for start, end in ((-1, 1), (0, 0), (4, 3), (0, 97), (True, 4), (0, 2.5)):
            with self.subTest(start=start, end=end), self.assertRaisesRegex(ValueError, "invalid.*range"):
                list(capture_directed_film_range(browser, film_spec(), start, end))
        for changes in ({"mode": "recipe"}, {"media": "image"}, {"audio": True},
                        {"frame_step": 2}, {"click": True}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "silent clock video"):
                list(capture_directed_film_range(browser, {**film_spec(), **changes}, 0, 1))
        self.assertEqual(browser.mock_calls, [])

    def test_initializes_clock_before_absolute_range_without_extra_screenshots(self):
        context, page = Mock(), Mock()
        page.screenshot.side_effect = [b"frame18", b"frame19"]
        spec = film_spec()
        with patch("videogenome.procedural.browser._open_page", return_value=(context, page, [])) as opened:
            self.assertEqual(list(capture_directed_film_range(Mock(), spec, 18, 20)),
                             [b"frame18", b"frame19"])
        self.assertIs(opened.call_args.args[1], spec)
        self.assertEqual(page.evaluate.call_args_list, [
            call("() => window.__vgAdvance(0)"),
            call("ms => window.__vgAdvance(ms)", 1125.0),
            call("ms => window.__vgAdvance(ms)", 1187.5),
        ])
        self.assertEqual(page.screenshot.call_count, 2)
        context.close.assert_called_once()

    def test_start_at_zero_only_advances_once(self):
        context, page = Mock(), Mock()
        page.screenshot.return_value = b"frame0"
        with patch("videogenome.procedural.browser._open_page", return_value=(context, page, [])):
            self.assertEqual(list(capture_directed_film_range(Mock(), film_spec(), 0, 1)), [b"frame0"])
        page.evaluate.assert_called_once_with("ms => window.__vgAdvance(ms)", 0.0)
        context.close.assert_called_once()

    def test_page_error_closes_context_and_fails(self):
        context, page = Mock(), Mock()
        errors = []
        page.evaluate.side_effect = lambda *args: errors.append("draw failed")
        with patch("videogenome.procedural.browser._open_page", return_value=(context, page, errors)):
            with self.assertRaisesRegex(RuntimeError, "draw failed"):
                list(capture_directed_film_range(Mock(), film_spec(), 18, 20))
        page.screenshot.assert_not_called()
        context.close.assert_called_once()


@unittest.skipUnless(importlib.util.find_spec("playwright") and shutil.which("ffmpeg"),
                     "Playwright and FFmpeg required")
class RangePixelsTests(unittest.TestCase):
    def full_capture(self, browser, spec):
        # Independently follow the existing full-render browser path from frame 0.
        root = (DATA_ROOT / "recipes").resolve()
        entry = root / "scene/directed-film/index.html"
        libraries = {name: root / "_lib" / name for name in ("vg-scene", "vg-film")}
        context, page, errors = _open_page(browser, spec, entry, root, [entry.parent], libraries)
        try:
            self.assertEqual(errors, [])
            pictures = []
            for frame in range(96):
                page.evaluate("ms => window.__vgAdvance(ms)", 1000 * frame / spec["fps"])
                pictures.append(page.screenshot(type="jpeg", quality=100, animations="allow",
                                                clip={"x": 0, "y": 0, "width": spec["width"],
                                                      "height": spec["height"]}))
                self.assertEqual(errors, [])
            return pictures
        finally:
            context.close()

    def decoded_hashes(self, path, pictures, fps):
        # Exactly the full-render encoding settings; do not concatenate independently
        # encoded ranges, which would change H.264 prediction and decoded pixels.
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(fps),
                        "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", "14",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)],
                       input=b"".join(pictures), check=True)
        hashes = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path),
                                          "-map", "0:v:0", "-f", "framemd5", "-"])
        return [row for row in hashes.splitlines() if not row.startswith(b"#")]

    def test_range_replaces_only_middle_shot_and_transitions(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright, tempfile.TemporaryDirectory() as folder:
            browser = _launch(playwright)
            try:
                for look, size in (("color-block", (320, 180)), ("paper-print", (180, 320))):
                    with self.subTest(look=look):
                        spec = film_spec(look, size)
                        original = self.full_capture(browser, spec)
                        spec["params"]["shots"][1]["text"] = "Changed line"
                        edited = self.full_capture(browser, spec)
                        partial = list(capture_directed_film_range(browser, spec, 27, 69))
                        self.assertEqual(len(partial), 42)
                        self.assertNotEqual(original[32:64], edited[32:64])
                        self.assertEqual(partial, edited[27:69])
                        joined = original[:27] + partial + original[69:]
                        self.assertEqual(joined, edited)
                        # Exercise exact start and end bounds, including one frame.
                        self.assertEqual(list(capture_directed_film_range(browser, spec, 0, 1)),
                                         edited[:1])
                        self.assertEqual(list(capture_directed_film_range(browser, spec, 95, 96)),
                                         edited[95:])
                        full = self.decoded_hashes(Path(folder) / "full.mp4", edited, spec["fps"])
                        reconstructed = self.decoded_hashes(Path(folder) / "joined.mp4", joined, spec["fps"])
                        self.assertEqual(len(full), 96)
                        self.assertEqual(reconstructed, full)
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
