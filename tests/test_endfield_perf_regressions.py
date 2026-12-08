"""Regression tests for Endfield main UI performance and prewarm optimizations."""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QFont, QImage
from PySide6.QtOpenGL import QOpenGLTexture
from PySide6.QtWidgets import QApplication

from rm_client.model import build_default_registry
from rm_client.startup_wallpaper import VideoWallpaperPlayer
from rm_client.ui.clickgui_gpu import (
    ClickGuiDrawList,
    ClickGuiGpuRenderer,
    GpuImage,
    GpuRect,
    GpuText,
)
from rm_client.ui.endfield.wiki.list_fade import fade_edges
from rm_client.ui.endfield.wiki.query import wiki_modules
from rm_client.ui.endfield.wiki.renderer import EndfieldWikiRenderer
from rm_client.ui.polar.gpu_warmup import GpuWarmupQueue, batch_image_prewarm_sources

APP = QApplication.instance() or QApplication([])


def _reference_fade_edges(draw_list, start, viewport, softness):
    bands = [(QRectF(viewport.left(), viewport.top() + softness, viewport.width(), viewport.height() - 2 * softness), 1)]
    steps = max(1, round(softness))
    for index in range(steps):
        thickness = softness / steps
        alpha = (index + 0.5) / steps
        bands.extend((
            (QRectF(viewport.left(), viewport.top() + index * thickness, viewport.width(), thickness), alpha),
            (QRectF(viewport.left(), viewport.bottom() - (index + 1) * thickness, viewport.width(), thickness), alpha),
        ))
    result = []
    for command in draw_list.commands[start:]:
        payload = command.payload
        for band, alpha in bands:
            clipped = band if payload.clip is None else band.intersected(payload.clip)
            if clipped.isEmpty() or not clipped.intersects(payload.rect):
                continue
            result.append(replace(command, payload=replace(payload, clip=clipped), opacity=command.opacity * alpha))
    draw_list.commands[start:] = result
    draw_list.commands[:] = [replace(c, sequence=i) for i, c in enumerate(draw_list.commands)]
    draw_list.rects[:] = [c.payload for c in draw_list.commands if isinstance(c.payload, GpuRect)]
    draw_list.texts[:] = [c.payload for c in draw_list.commands if isinstance(c.payload, GpuText)]
    draw_list.images[:] = [c.payload for c in draw_list.commands if isinstance(c.payload, GpuImage)]


class EndfieldPerfRegressionTests(unittest.TestCase):
    def test_wiki_prewarm_jobs_are_scoped_and_drop_unused_sizes(self):
        renderer = EndfieldWikiRenderer(ROOT / "rm_client/ui/endfield/wiki/assets", ROOT / "assets/jello")
        registry = build_default_registry()
        jobs = list(renderer.prewarm_jobs(registry, 1.0))
        by_key = {}
        total_glyphs = 0
        for kind, args, kwargs in jobs:
            self.assertEqual(kind, "text")
            self.assertEqual(kwargs, {"preserve_weight": True})
            fonts, labels, dpr = args
            self.assertEqual(len(fonts), 1)
            self.assertEqual(dpr, 1.0)
            font = fonts[0]
            px = round(font.pointSizeF() * 96.0 / 72.0, 2)
            bold = int(font.weight()) >= int(QFont.Weight.DemiBold)
            chars = set("".join(str(label) for label in labels))
            by_key[(px, bold)] = chars
            total_glyphs += len(chars)

        for unused in ((9.0, False), (14.0, False), (16.0, True), (38.0, False), (40.0, False)):
            self.assertNotIn(unused, by_key)
        self.assertLessEqual(len(by_key[(18.0, True)]), 8)
        self.assertTrue({"O", "N", "F"}.issubset(by_key[(18.0, True)]))
        self.assertLessEqual(len(by_key[(22.0, True)]), 25)
        self.assertLessEqual(len(by_key[(24.0, True)]), 35)
        self.assertLessEqual(len(by_key[(26.0, False)]), 80)
        self.assertLess(total_glyphs, 7500)
        for search_size in (19.2, 20.8, 22.4, 23.88):
            self.assertIn((search_size, False), by_key)

    def test_wiki_elide_caches_metrics_and_results(self):
        renderer = EndfieldWikiRenderer(ROOT / "rm_client/ui/endfield/wiki/assets", ROOT / "assets/jello")
        first = renderer._elide("ArmorAutoAimTargetConfiguration", 22, 120)
        second = renderer._elide("ArmorAutoAimTargetConfiguration", 22, 120)
        self.assertEqual(first, second)
        self.assertIn((22, False), renderer._wiki_metrics)
        self.assertGreaterEqual(len(renderer._wiki_elide_cache), 1)

    def test_fade_edges_matches_reference_exactly(self):
        font = QFont("Microsoft YaHei UI", 12)
        viewport = QRectF(50.0, 100.0, 400.0, 200.0)
        softness = 12.0

        def populate():
            dl = ClickGuiDrawList(copy_payloads=False)
            dl.rect(QRectF(0.0, 0.0, 500.0, 500.0), 0.0, QColor("#e6e5e3"))
            dl.text(QRectF(10.0, 10.0, 100.0, 30.0), "Prefix", font, QColor("#222222"))
            # Top fade edge overlap
            dl.rect(QRectF(60.0, 96.0, 380.0, 30.0), 4.0, QColor("#ffffff"), clip=viewport)
            # Strictly inside opaque middle band
            dl.rect(QRectF(60.0, 140.0, 380.0, 60.0), 4.0, QColor("#dddddd"), clip=viewport)
            dl.text(QRectF(80.0, 150.0, 200.0, 30.0), "Middle", font, QColor("#111111"), clip=viewport)
            dl.image(QRectF(300.0, 145.0, 40.0, 40.0), str(ROOT / "assets/jello/hud_shadow.png"), clip=viewport)
            # Bottom fade edge overlap with custom tighter clip
            custom_clip = QRectF(70.0, 100.0, 200.0, 200.0)
            dl.rect(QRectF(60.0, 280.0, 380.0, 30.0), 4.0, QColor("#cccccc"), clip=custom_clip)
            # Spanning full viewport with clip=None
            dl.rect(QRectF(60.0, 95.0, 380.0, 210.0), 0.0, QColor("#aaaaaa"), clip=None)
            return dl

        actual = populate()
        expected = populate()
        fade_edges(actual, 2, viewport, softness)
        _reference_fade_edges(expected, 2, viewport, softness)

        self.assertEqual(len(actual.commands), len(expected.commands))
        for left, right in zip(actual.commands, expected.commands):
            self.assertEqual(left.sequence, right.sequence)
            self.assertEqual(left.layer, right.layer)
            self.assertAlmostEqual(left.opacity, right.opacity, places=9)
            self.assertEqual(left.payload, right.payload)
        self.assertEqual(actual.rects, expected.rects)
        self.assertEqual(actual.texts, expected.texts)
        self.assertEqual(actual.images, expected.images)

    def test_wiki_modules_reflects_live_setting_value_updates(self):
        registry = build_default_registry()
        camera = registry.get("CameraFeed")
        self.assertIsNotNone(camera)
        source_setting = camera.get_setting("Source")
        self.assertIsNotNone(source_setting)
        original = source_setting.value
        try:
            source_setting.value = "UniqueTokenAlpha99"
            self.assertIn(camera, wiki_modules(registry, None, "uniquetokenalpha99"))
            self.assertNotIn(camera, wiki_modules(registry, None, "uniquetokenbeta88"))
            source_setting.value = "UniqueTokenBeta88"
            self.assertIn(camera, wiki_modules(registry, None, "uniquetokenbeta88"))
            self.assertNotIn(camera, wiki_modules(registry, None, "uniquetokenalpha99"))
        finally:
            source_setting.value = original

    def test_batch_image_prewarm_sources_deduplicates_and_isolates_large_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            small_a = root / "a.png"
            small_b = root / "b.png"
            small_c = root / "c.png"
            large = root / "large.png"
            small_a.write_bytes(b"a" * 1024)
            small_b.write_bytes(b"b" * 1024)
            small_c.write_bytes(b"c" * 1024)
            large.write_bytes(b"L" * (120 * 1024))
            batches = list(batch_image_prewarm_sources(
                (small_a, small_b, small_a, large, small_c),
                max_count=2,
                max_bytes=96 * 1024,
            ))
            self.assertEqual(batches, [(small_a, small_b), (large,), (small_c,)])

    def test_warmup_queue_slices_image_steps_under_budget(self):
        ticks = [0.0]
        uploaded = []

        def image_steps(sources):
            for source in sources:
                uploaded.append(source)
                ticks[0] += 0.004
                yield

        queue = GpuWarmupQueue(iter([("image", (("a.png", "b.png", "c.png"),), {})]))
        uploads = SimpleNamespace(prewarm_image_steps=image_steps)
        for expected_len in (1, 2, 3):
            pending = queue.run_slice(
                queue.pending,
                uploads=uploads,
                acquire_context=lambda: None,
                release_context=lambda: None,
                report_error=lambda exc: self.fail(str(exc)),
                clock=lambda: ticks[0],
            )
            self.assertTrue(pending)
            self.assertEqual(len(uploaded), expected_len)
        queue.run_slice(
            queue.pending,
            uploads=uploads,
            acquire_context=lambda: None,
            release_context=lambda: None,
            report_error=lambda exc: self.fail(str(exc)),
            clock=lambda: ticks[0],
        )
        queue.run_slice(
            queue.pending,
            uploads=uploads,
            acquire_context=lambda: None,
            release_context=lambda: None,
            report_error=lambda exc: self.fail(str(exc)),
            clock=lambda: ticks[0],
        )
        self.assertTrue(queue.completed)
        self.assertEqual(uploaded, ["a.png", "b.png", "c.png"])

    def test_draw_image_batches_deduplicates_identical_clip_and_texture_binds(self):
        events = []

        class FakeTexture:
            def __init__(self, name):
                self.name = name

            def bind(self, unit):
                events.append(("bind", self.name, unit))

            def release(self):
                events.append(("release", self.name))

            def setMinificationFilter(self, _value):
                pass

            def setMagnificationFilter(self, _value):
                pass

        class FakeProgram:
            def bind(self):
                events.append(("prog_bind",))

            def release(self):
                events.append(("prog_release",))

            def setUniformValue(self, *_args):
                pass

            def setUniformValue1f(self, *_args):
                pass

            def enableAttributeArray(self, _loc):
                pass

            def setAttributeBuffer(self, *_args):
                pass

            def disableAttributeArray(self, _loc):
                pass

        renderer = ClickGuiGpuRenderer()
        renderer.image_program = FakeProgram()
        renderer.image_uniforms = {
            name: index
            for index, name in enumerate(("viewport", "rect", "sourceTexture", "tint", "rotation", "softnessY"))
        }
        renderer.buffer = SimpleNamespace(bind=lambda: None, release=lambda: None)
        tex_a = FakeTexture("a")
        tex_b = FakeTexture("b")
        renderer.image_textures = {"a": tex_a, "b": tex_b}
        renderer._image_nearest = {"a": False, "b": False}

        clip_calls = []
        renderer._apply_clip = lambda _fn, clip, _w, _h: clip_calls.append(clip)
        functions = SimpleNamespace(
            glActiveTexture=lambda _u: events.append(("active",)),
            glDrawArrays=lambda *_a: events.append(("draw",)),
        )
        clip1 = QRectF(0, 0, 100, 100)
        commands = [
            GpuImage(QRectF(0, 0, 10, 10), "a", clip=clip1),
            GpuImage(QRectF(10, 0, 10, 10), "a", clip=clip1),
            GpuImage(QRectF(20, 0, 10, 10), "b", clip=clip1),
        ]
        renderer._draw_image_batches(functions, commands, 100, 100)
        self.assertEqual(len(clip_calls), 1)
        self.assertEqual(events.count(("bind", "a", 0)), 1)
        self.assertEqual(events.count(("release", "a")), 1)
        self.assertEqual(events.count(("bind", "b", 0)), 1)
        self.assertEqual(events.count(("release", "b")), 1)
        self.assertEqual(events.count(("draw",)), 3)

    def test_video_wallpaper_to_qimage_produces_rgba8888_and_fast_path_load(self):
        import numpy as np

        class FakeCv2:
            COLOR_BGR2RGBA = 2

            @staticmethod
            def cvtColor(frame, code):
                assert code == 2
                out = np.empty((frame.shape[0], frame.shape[1], 4), dtype=np.uint8)
                out[:, :, 0] = frame[:, :, 2]
                out[:, :, 1] = frame[:, :, 1]
                out[:, :, 2] = frame[:, :, 0]
                out[:, :, 3] = 255
                return out

        bgr = np.array([[[10, 20, 30], [40, 50, 60]]], dtype=np.uint8)
        image = VideoWallpaperPlayer._to_qimage(bgr, FakeCv2())
        self.assertEqual(image.format(), QImage.Format.Format_RGBA8888)
        pixel = image.pixelColor(0, 0)
        self.assertEqual((pixel.red(), pixel.green(), pixel.blue(), pixel.alpha()), (30, 20, 10, 255))

        player = VideoWallpaperPlayer()
        resolved = (ROOT / "configs" / "default.json").resolve()
        player.path = resolved
        player._thread = SimpleNamespace(is_alive=lambda: True)
        with patch.object(Path, "resolve", side_effect=AssertionError("resolve must not run on active fast path")), \
                patch.object(Path, "exists", side_effect=AssertionError("exists must not run on active fast path")):
            self.assertTrue(player.load(resolved))

    def test_video_wallpaper_to_qimage_pair_matches_mirrored_rgba8888(self):
        import numpy as np

        class FakeCv2:
            COLOR_BGR2RGBA = 2

            @staticmethod
            def cvtColor(frame, code):
                assert code == 2
                out = np.empty((frame.shape[0], frame.shape[1], 4), dtype=np.uint8)
                out[:, :, 0] = frame[:, :, 2]
                out[:, :, 1] = frame[:, :, 1]
                out[:, :, 2] = frame[:, :, 0]
                out[:, :, 3] = 255
                return out

            @staticmethod
            def flip(frame, flip_code):
                assert flip_code == 0
                return np.ascontiguousarray(frame[::-1, :, :])

        bgr = np.array(
            [
                [[10, 20, 30], [40, 50, 60]],
                [[70, 80, 90], [100, 110, 120]],
            ],
            dtype=np.uint8,
        )
        top_left, bottom_left = VideoWallpaperPlayer._to_qimage_pair(bgr, FakeCv2())
        self.assertEqual(top_left.format(), QImage.Format.Format_RGBA8888)
        self.assertEqual(bottom_left.format(), QImage.Format.Format_RGBA8888)
        self.assertEqual(bottom_left.size(), top_left.size())
        height = top_left.height()
        for y in range(height):
            for x in range(top_left.width()):
                self.assertEqual(bottom_left.pixelColor(x, y), top_left.pixelColor(x, height - 1 - y))

        player = VideoWallpaperPlayer()
        player._publish(
            player._generation,
            Path("sample.mp4"),
            top_left,
            top_left,
            top_left,
            30.0,
            gl_image=bottom_left,
        )
        snap = player.snapshot()
        self.assertIsNotNone(snap.gl_image)
        self.assertEqual(snap.gl_image.size(), bottom_left.size())

    def test_gpu_prewarm_slice_pauses_while_native_endfield_menu_initializes(self):
        from rm_client.ui.polar_app import PolarRMWindow

        ran = []
        queue = GpuWarmupQueue(iter([("text", (("font",), ("A",), 1.0), {})]))
        stub = SimpleNamespace(
            _window_lifecycle=SimpleNamespace(closing=False),
            _gpu_prewarm_jobs_pending=queue.pending,
            _gpu_warmup=queue,
            gpu_compositor=SimpleNamespace(available=True),
            clickgui_gpu=SimpleNamespace(prewarm=lambda *a, **k: ran.append(a)),
            isVisible=lambda: True,
            escape_menu_visible=False,
            _settings_session=None,
            _endfield_menu=SimpleNamespace(attempted=True, ready=False, error=""),
            context=lambda: SimpleNamespace(isValid=lambda: True),
            makeCurrent=lambda: None,
            doneCurrent=lambda: None,
            backend=SimpleNamespace(field_log=SimpleNamespace(emit=lambda *a, **k: None)),
            _gpu_prewarm_timer=SimpleNamespace(start=lambda _ms: None),
        )
        PolarRMWindow._run_gpu_prewarm_slice(stub)
        self.assertEqual(ran, [])
        stub._endfield_menu.ready = True
        PolarRMWindow._run_gpu_prewarm_slice(stub)
        self.assertEqual(len(ran), 1)

    def test_endfield_menu_defers_prepare_during_startup_gpu_warmup(self):
        from rm_client.ui.endfield.menu.mixin import EndfieldMenuMixin

        class FakeSignal:
            def __init__(self):
                self.connected = []

            def connect(self, slot):
                self.connected.append(slot)

        class FakeMenu:
            def __init__(self):
                self.attempted = False
                self.requested = False
                self.phase = 0
                self.error = ""
                self.prepare_calls = []

            def backdrop_presented(self):
                pass

            def prepare(self, hwnd, width, height):
                self.attempted = True
                self.prepare_calls.append((hwnd, width, height))

            def tick(self, **_kwargs):
                return 0

        class FakeHost(EndfieldMenuMixin):
            def __init__(self):
                self._endfield_menu = FakeMenu()
                self.frameSwapped = FakeSignal()
                self.registry = build_default_registry()
                self.match_mode_manager = SimpleNamespace(current=SimpleNamespace(key="RMUL3v3"))
                self.escape_menu_visible = False
                self.home_visible = True
                self._gpu_warm_pending = True
                self._gpu_prewarm_jobs_pending = None
                self._gpu_warmup = GpuWarmupQueue()
                self.clickgui_gpu = SimpleNamespace(available=True)

            def isVisible(self):
                return True

            def devicePixelRatioF(self):
                return 1.0

            def width(self):
                return 1920

            def height(self):
                return 1080

            def winId(self):
                return 42

        host = FakeHost()
        # Still waiting for first GPU paint
        host.advance_endfield_menu()
        self.assertEqual(host._endfield_menu.prepare_calls, [])
        # First paint finished, singleShot(0) not yet run (completed=False)
        host._gpu_warm_pending = False
        host.advance_endfield_menu()
        self.assertEqual(host._endfield_menu.prepare_calls, [])
        # Prewarm completed -> prepare fires at final resolution
        host._gpu_warmup.completed = True
        host.advance_endfield_menu()
        self.assertEqual(host._endfield_menu.prepare_calls, [(42, 1920, 1080)])

        # Pressing Esc or leaving startup bypasses warmup deferral immediately
        host2 = FakeHost()
        host2._endfield_menu.requested = True
        host2.advance_endfield_menu()
        self.assertEqual(host2._endfield_menu.prepare_calls, [(42, 1920, 1080)])

        host3 = FakeHost()
        host3.home_visible = False
        host3.advance_endfield_menu()
        self.assertEqual(host3._endfield_menu.prepare_calls, [(42, 1920, 1080)])

    def test_resolve_ffmpeg_executable_skips_path_scan_when_bundled_exists(self):
        from rm_client.backend.video.codec import resolve_ffmpeg_executable

        with tempfile.TemporaryDirectory() as directory:
            fake_ffmpeg = Path(directory) / "ffmpeg.exe"
            fake_ffmpeg.write_bytes(b"stub")
            fake_paths = SimpleNamespace(ffmpeg_path=fake_ffmpeg, source_mode=True)
            with patch("rm_client.backend.video.codec.RuntimePaths.discover", return_value=fake_paths), \
                    patch("rm_client.backend.video.codec.shutil.which", side_effect=AssertionError("which must not run")):
                self.assertEqual(resolve_ffmpeg_executable(), str(fake_ffmpeg))

    def test_endfield_gpu_prewarm_jobs_skip_unused_wiki_sprites(self):
        from rm_client.runtime_paths import RuntimePaths
        from rm_client.ui.economy_workspace import EconomyWorkspaceLayer
        from rm_client.ui.polar_app import PolarRMWindow

        renderer = EndfieldWikiRenderer(ROOT / "rm_client/ui/endfield/wiki/assets", ROOT / "assets/jello")
        self.assertIn("ring", renderer.wiki_images)
        sample_font = QFont("Microsoft YaHei UI", 12)
        stub = SimpleNamespace(
            clickgui_gpu=SimpleNamespace(available=True),
            jello_clickgui=renderer,
            paths=RuntimePaths.discover(),
            registry=build_default_registry(),
            devicePixelRatioF=lambda: 1.0,
            font=lambda _name, size, *_rest: QFont("Microsoft YaHei UI", max(6, round(size))),
            _jello_gpu_fonts=lambda: {15.0: sample_font, 13.5: sample_font, 10.5: sample_font},
            width=lambda: 1920,
            height=lambda: 1080,
            kill_fx=SimpleNamespace(cs2=SimpleNamespace(assets=SimpleNamespace(paths={}))),
            minecraft_hud=SimpleNamespace(asset_root=ROOT / "assets" / "minecraft"),
            _client_asset_path=lambda *parts: ROOT.joinpath(*parts),
            match_mode_manager=SimpleNamespace(current=SimpleNamespace(title="RMUL 3v3")),
            state=SimpleNamespace(match_mode="RMUL3v3", robot_profile="infantry", rules_season="2026"),
            economy_offers=lambda: (),
            economy_ui_scale=lambda _w, _h: 1.0,
            economy_workspace_layer=EconomyWorkspaceLayer(),
            startup_wallpaper=SimpleNamespace(list_user_wallpapers=lambda: ()),
            ui_theme="endfield",
        )
        image_paths = set()
        for kind, args, _kwargs in PolarRMWindow._gpu_prewarm_jobs(stub):
            if kind == "image":
                for path in args[0]:
                    image_paths.add(Path(path).name)
        self.assertNotIn("ring.png", image_paths)
        self.assertIn("scene_DecoDot1.png", image_paths)


if __name__ == "__main__":
    unittest.main(verbosity=2)
