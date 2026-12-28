"""Friends' photos and names in the Instagram story tray never reach a model.

Screens are drawn here pixel by pixel with the measures of a real phone; no real
screenshot belongs in a public repository.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import e2_gemini_decide as e2  # noqa: E402
import screen_crop  # noqa: E402
from test_drop_here_flow import DropHereFlowTests, ff  # noqa: E402

W, H = 1080, 2400
DARK = (12, 15, 20)
FRIEND = (255, 0, 255)   # story tray, liked-by row and owner's photo: must never survive
MEDIA = (30, 200, 60)


class Canvas:
    def __init__(self, height: int = H, color=DARK) -> None:
        self.height = height
        self.raw = bytearray(bytes(color) * (W * height))

    def box(self, x: int, y: int, w: int, h: int, color) -> "Canvas":
        for row in range(max(0, y), min(self.height, y + h)):
            at = (row * W + x) * 3
            self.raw[at:at + w * 3] = bytes(color) * w
        return self

    def tray(self, y: int) -> "Canvas":
        for x in (40, 313, 608, 903):
            self.box(x, y, min(250, W - x), 250, FRIEND)        # photos
            self.box(x + 20, y + 275, 130, 30, FRIEND)          # names
        return self

    def post(self, centre: int, *, media=MEDIA, height: int = 1350, ink=(245, 245, 245)) -> "Canvas":
        self.box(33, centre - 57, 114, 114, (200, 120, 40))     # author
        self.box(172, centre - 40, 380, 30, ink)
        self.box(984, centre - 14, 60, 6, ink).box(984, centre + 9, 42, 6, ink)
        self.box(0, centre + 78, W, height, media)
        self.box(200, centre + 300, 500, 90, (10, 10, 10))      # words in the picture
        self.box(42, centre + 78 + height + 200, 600, 50, FRIEND)   # liked by ...
        return self

    def nav(self) -> "Canvas":
        return self.box(930, 2240, 84, 84, FRIEND)

    def screen(self) -> screen_crop.Screen:
        return screen_crop.Screen(bytes(self.raw), self.height)

    def save(self, path: Path) -> Path:
        ppm = path.with_suffix(".ppm")
        ppm.write_bytes(b"P6 %d %d 255\n" % (W, self.height) + bytes(self.raw))
        ff("-i", str(ppm), "-q:v", "2", str(path))
        ppm.unlink()
        return path


def friends_in(raw: bytes) -> int:
    """Pixels close to the forbidden colour."""
    return sum(1 for i in range(0, len(raw) - 2, 3 * 7)
               if raw[i] > 190 and raw[i + 1] < 90 and raw[i + 2] > 190)


def decoded(data: bytes) -> bytes:
    return subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "-", "-f", "rawvideo", "-pix_fmt",
                           "rgb24", "-"], input=data, capture_output=True, check=True).stdout


class CropRuleTests(unittest.TestCase):
    def kept(self, canvas: Canvas, *, instagram: bool = True) -> tuple[screen_crop.Crop, bytes]:
        crop = screen_crop.crop_for(canvas.screen(), instagram=instagram)
        top, bottom = round(crop.top * canvas.height), round(crop.bottom * canvas.height)
        return crop, bytes(canvas.raw[top * W * 3:bottom * W * 3])

    def test_only_the_post_survives_wherever_the_tray_is(self) -> None:
        for tray, centre in ((104, 517), (310, 723), (-190, 235)):
            with self.subTest(centre=centre):
                crop, raw = self.kept(Canvas().tray(tray).post(centre).nav())
                self.assertTrue(crop.post)
                self.assertEqual(friends_in(raw), 0)
                self.assertGreater(raw.count(bytes(MEDIA)), W * 1000)  # the picture is still there

    def test_previous_and_next_posts_are_cut(self) -> None:
        canvas = Canvas().box(0, 90, W, 200, FRIEND).post(470, height=1000).post(1930)
        crop, raw = self.kept(canvas)
        self.assertEqual((crop.state, friends_in(raw)), ("ok", 0))

    def test_light_theme(self) -> None:
        canvas = Canvas(color=(255, 255, 255)).tray(104).post(517, ink=(10, 10, 10)).nav()
        crop, raw = self.kept(canvas)
        top = raw[:W * 3 * 60]
        self.assertTrue(crop.post)
        self.assertEqual(friends_in(top), 0)

    def test_tray_without_a_recognised_header_is_never_sent(self) -> None:
        for color in (DARK, (0, 0, 0), (255, 255, 255)):
            with self.subTest(color=color):
                crop, _ = self.kept(Canvas(color=color).tray(310).box(0, 900, W, 1200, MEDIA))
                self.assertEqual(crop.state, screen_crop.UNSURE)

    def test_full_screen_video_loses_its_bars(self) -> None:
        canvas = Canvas(color=(200, 186, 140)).box(60, 150, 700, 60, FRIEND).nav()
        crop, raw = self.kept(canvas)
        self.assertEqual((crop.state, crop.post, friends_in(raw)), ("ok", False, 0))

    def test_other_apps_and_landscape_pictures_are_untouched(self) -> None:
        self.assertEqual(self.kept(Canvas(), instagram=False)[0], screen_crop.Crop("ok"))
        wide = Canvas(height=700, color=MEDIA)
        self.assertEqual(self.kept(wide, instagram=False)[0], screen_crop.Crop("ok"))
        self.assertEqual(self.kept(wide)[0].state, screen_crop.UNSURE)

    def test_renamed_screenshot_is_still_cut(self) -> None:
        crop, raw = self.kept(Canvas().tray(310).post(723).nav(), instagram=False)
        self.assertEqual((crop.post, friends_in(raw)), (True, 0))


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
class SentPicturesTests(DropHereFlowTests):
    """The bytes handed to the reader, through the whole cycle."""

    def sent(self) -> list[bytes]:
        return [decoded(p["data"]) for _, parts in self.seen for p in parts if p.get("mime") == "image/jpeg"]

    def test_screenshot(self) -> None:
        Canvas().tray(310).post(723).nav().save(self.drop / "Screenshot_20261124_093606_Instagram.jpg")
        r = self.run_cycle("2026-12-28")
        self.assertEqual((len(self.sent()), r["records_created"], self.left()), (1, 1, []))
        self.assertEqual(sum(map(friends_in, self.sent())), 0)

    def test_unsure_screenshot_goes_to_review_unsent_and_does_not_hold_the_post(self) -> None:
        Canvas().tray(310).save(self.drop / "Screenshot_20261124_093606_Instagram.jpg")
        Canvas().tray(104).post(517).nav().save(self.drop / "Screenshot_20261124_093612_Instagram.jpg")
        self.run_cycle("2026-12-28")
        self.assertEqual([count for count, _ in self.seen], [1])
        self.assertEqual(sum(map(friends_in, self.sent())), 0)
        self.assertEqual(([p.parent.name for p in self.review()], len(self.analyzed()), self.left()),
                         (["IMAGES"], 1, []))

    def test_black_instagram_screenshot_is_still_just_empty(self) -> None:
        Canvas(color=(0, 0, 0)).save(self.drop / "Screenshot_20261124_093606_Instagram.jpg")
        self.run_cycle("2026-12-28")
        self.assertEqual((self.seen, len(self.trash()), self.review(), self.left()), ([], 1, [], []))

    def video(self, *canvases: Canvas, seconds: int = 3) -> None:
        inputs: list[str] = []
        for i, canvas in enumerate(canvases):
            inputs += ["-loop", "1", "-t", str(seconds), "-i", str(canvas.save(self.tmp / f"f{i}.png"))]
        n = len(canvases)
        ff(*inputs, "-f", "lavfi", "-i", f"sine=440:d={seconds * n}", "-filter_complex",
           "".join(f"[{i}:v]scale=720:-2,setsar=1,fps=5[v{i}];" for i in range(n))
           + "".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1[v]", "-map", "[v]", "-map", f"{n}:a",
           "-pix_fmt", "yuv420p", "-crf", "28", str(self.drop / "Screen_Recording_20261227_174720_Instagram.mp4"))

    def test_recording_frames_are_cut_and_uncertain_frames_dropped(self) -> None:
        self.video(Canvas().tray(310).post(723).nav(), Canvas().tray(104).post(517, media=(200, 180, 40)).nav(),
                   Canvas().tray(310).box(0, 900, W, 1200, (90, 90, 200)))
        self.run_cycle("2026-12-28")
        self.assertGreaterEqual(len(self.sent()), 2)
        self.assertEqual(sum(map(friends_in, self.sent())), 0)
        self.assertEqual(self.left(), [])

    def test_recording_without_certain_frames_is_not_sent_at_all(self) -> None:
        self.video(Canvas().tray(310), Canvas().tray(104).box(0, 900, W, 900, MEDIA))
        self.run_cycle("2026-12-28")
        self.assertEqual((self.seen, [p.parent.name for p in self.review()]), ([], ["VIDEOS"]))


class OldOcrTests(unittest.TestCase):
    def test_older_ocr_evidence_never_enters_a_new_lot(self) -> None:
        from e1_lote_prepare import prepare
        from test_e1_lote_prepare import TestE1Prepare
        for kind, evidence in (("image", {"ocr_sample": "amiga.da.silva Seu story"}),
                               ("video", {"ocr": [{"text": "amiga.da.silva Seu story"}]})):
            with self.subTest(kind=kind):
                base = TestE1Prepare("test_empty_index_yields_no_lote")
                base.setUp()
                try:
                    base.fixture(kind=kind, extra={"evidence": evidence})
                    self.assertEqual(prepare(base.store, "2026-11-01")[::2], (None, 1))
                finally:
                    base.tearDown() if hasattr(base, "tearDown") else None

    def test_whole_screen_ocr_of_older_lots_is_not_sent(self) -> None:
        item = {"item_id": "a" * 20, "kind": "image", "matches": [],
                "evidence_compact": {"evidence": {"ocr_sample": "amiga.da.silva Seu story"}}}
        self.assertNotIn("amiga", json.dumps(e2.build_prompt(item)))
        item["evidence_compact"]["evidence"] = {"ocr": [{"text": "amiga"}], "speech": [{"text": "fala"}]}
        prompt = json.dumps(e2.build_prompt(item))
        self.assertTrue("amiga" not in prompt and "fala" in prompt)


# Only the picture tests above, not the inherited flow again.
for _name in [n for n in dir(DropHereFlowTests) if n.startswith("test_")]:
    setattr(SentPicturesTests, _name, None)


if __name__ == "__main__":
    unittest.main()
