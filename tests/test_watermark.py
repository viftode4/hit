import hashlib
import json
import os
import stat
import struct
import tarfile
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

from hit import ext_watermark as watermark, store


def png(width=8, height=8, rgba=(14, 72, 203, 255), provenance=False):
    def chunk(kind, data=b""):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    credentials = chunk(b"caBX", b"test C2PA payload") if provenance else b""
    rows = (b"\0" + bytes(rgba) * width) * height
    return b"\x89PNG\r\n\x1a\n" + header + credentials + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND")


class WatermarkTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "source.png"
        self.out = self.root / "out.png"
        self.report = self.root / "out.png.watermark.json"
        self.original = png(provenance=True)
        self.source.write_bytes(self.original)

    def assert_rejected(self, code, operation):
        with self.assertRaises(store.HitError) as caught:
            operation()
        self.assertEqual(caught.exception.code, code)

    def assert_unpublished(self):
        self.assertFalse(self.out.exists())
        self.assertFalse(self.report.exists())
        self.assertFalse(list(self.root.glob(".hit-watermark-*")))
        self.assertEqual(self.source.read_bytes(), self.original)

    def require_image_tools(self):
        for tool in ("ffprobe", "ffmpeg"):
            try:
                watermark.media._tool(tool)
            except store.HitError as exc:
                self.skipTest(exc.message)

    def require_installed_backend(self):
        self.require_image_tools()
        try:
            watermark._backend()
        except store.HitError as exc:
            self.skipTest(exc.message)

    def test_refuses_original_and_aliases(self):
        alias = self.root / "source-alias.png"
        alias.symlink_to(self.source)
        other_name = self.root / "new-target.png"
        dangling = self.root / "dangling.png"
        dangling.symlink_to(other_name)
        hard_link = self.root / "hard-link.png"
        hard_link.hardlink_to(self.source)
        for out in (self.source, alias, dangling, hard_link):
            with self.subTest(out=out.name):
                self.assert_rejected("output_exists", lambda: watermark.clean(self.source, out, "gemini", "metadata"))
        self.assertFalse(other_name.exists())
        self.assertTrue(dangling.is_symlink())
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_refuses_existing_output_or_report(self):
        target = self.root / "missing-report.json"
        self.report.symlink_to(target)
        self.assert_rejected("output_exists", lambda: watermark.clean(self.source, self.out, "gemini", "metadata"))
        self.assertFalse(self.out.exists())
        self.assertFalse(target.exists())
        self.assertTrue(self.report.is_symlink())
        self.report.unlink()
        self.out.write_bytes(b"existing image")
        self.assert_rejected("output_exists", lambda: watermark.clean(self.source, self.out, "gemini", "metadata"))
        self.assertEqual(self.out.read_bytes(), b"existing image")
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_rejects_chatgpt_logo_modes_and_irrelevant_regeneration_options(self):
        for mode in ("visible", "all"):
            with self.subTest(mode=mode):
                self.assert_rejected("unsupported_mode", lambda: watermark.clean(self.source, self.out, "chatgpt", mode))
        for mode, option in (("metadata", {"download_models": True}),
                             ("visible", {"no_restore_detail": True}),
                             ("hidden", {"strength": float("nan")})):
            with self.subTest(mode=mode, option=option):
                self.assert_rejected("invalid_option", lambda: watermark.clean(self.source, self.out, "gemini", mode, **option))
        self.assert_unpublished()

    def test_backend_failure_never_publishes(self):
        self.require_image_tools()

        def failing_run(command, **kwargs):
            command[command.index("-o") + 1].write_bytes(png())
            raise store.HitError("tool_error", "backend failed after staging an output")

        with mock.patch.object(watermark, "_backend", return_value="wmr"), \
                mock.patch.object(watermark, "_run", side_effect=failing_run):
            self.assert_rejected("tool_error", lambda: watermark.clean(self.source, self.out, "gemini", "metadata"))
        self.assert_unpublished()

    def test_missing_backend_output_never_publishes(self):
        self.require_image_tools()
        with mock.patch.object(watermark, "_backend", return_value="wmr"), \
                mock.patch.object(watermark, "_run", return_value="backend returned without output"):
            self.assert_rejected("missing_output", lambda: watermark.clean(self.source, self.out, "gemini", "metadata"))
        self.assert_unpublished()

    def test_rejects_changed_dimensions_alpha_or_metadata_pixels(self):
        self.require_image_tools()
        for code, image in (("dimension_change", png(width=9)),
                            ("alpha_change", png(rgba=(14, 72, 203, 254))),
                            ("pixel_change", png(rgba=(15, 72, 203, 255)))):
            with self.subTest(code=code):
                def write_candidate(command, **kwargs):
                    command[command.index("-o") + 1].write_bytes(image)
                    return ""

                with mock.patch.object(watermark, "_backend", return_value="wmr"), \
                        mock.patch.object(watermark, "_run", side_effect=write_candidate):
                    self.assert_rejected(code, lambda: watermark.clean(self.source, self.out, "gemini", "metadata"))
                self.assert_unpublished()

    def test_metadata_only_preserves_pixels_and_source_bytes(self):
        self.require_installed_backend()
        data = watermark.clean(self.source, self.out, "gemini", "metadata")
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertEqual(self.out.read_bytes(), png())
        self.assertTrue(data["quality"]["identical_rgb"])
        self.assertEqual(data["verification"]["status"], "unverified")
        self.assertEqual(json.loads(self.report.read_text()), data)

    def test_inspect_hidden_watermark_stays_unverified(self):
        self.require_installed_backend()
        for provider in ("chatgpt", "gemini"):
            with self.subTest(provider=provider):
                info = watermark.inspect(self.source, provider)
                self.assertEqual(info["hidden_watermark"]["status"], "unverified")
                self.assertFalse(info["hidden_watermark"]["detector_available"])
                self.assertEqual(info["hidden_watermark"]["check"], watermark.VERIFY[provider])
        self.assert_unpublished()

    def test_real_hidden_processing_report_requires_separate_verification(self):
        source = os.environ.get("HIT_WATERMARK_TEST_HIDDEN_IMAGE")
        if not source:
            self.skipTest("set HIT_WATERMARK_TEST_HIDDEN_IMAGE to run with pre-cached regeneration models")
        self.require_installed_backend()
        source = Path(source)
        original = hashlib.sha256(source.read_bytes()).hexdigest()
        data = watermark.clean(source, self.out, "chatgpt", "hidden")
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), original)
        self.assertEqual(json.loads(self.report.read_text()), data)
        self.assertEqual(data["processing"], "completed")
        self.assertEqual(data["verification"]["status"], "unverified")
        self.assertFalse(data["verification"]["detector_available"])
        self.assertEqual(data["verification"]["check"], watermark.VERIFY["chatgpt"])

    def test_setup_rejects_checksum_mismatch_before_extraction(self):
        archive = self.root / "release.zip"
        archive.write_bytes(b"wrong release bytes")
        target = self.root / "installed" / "release"
        with mock.patch.object(watermark, "_root", return_value=target), \
                mock.patch.object(watermark, "_asset", return_value=("release.zip", "0" * 64)):
            self.assert_rejected("checksum_mismatch", lambda: watermark.setup(archive))
        self.assertFalse(target.exists())
        self.assertFalse(list(target.parent.iterdir()))

    def test_zip_rejects_traversal_and_symlinks(self):
        for name, mode in (("../outside.png", stat.S_IFREG),
                           ("..\\outside.png", stat.S_IFREG),
                           ("link.png", stat.S_IFLNK)):
            with self.subTest(name=name):
                archive = self.root / "release.zip"
                member = zipfile.ZipInfo(name)
                member.create_system = 3
                member.external_attr = (mode | 0o644) << 16
                with zipfile.ZipFile(archive, "w") as bundle:
                    bundle.writestr("allowed.txt", "safe")
                    bundle.writestr(member, "../outside.png")
                self.check_rejected_archive(archive)

    def test_tar_rejects_traversal_and_links(self):
        for name, mode in (("../outside.png", tarfile.REGTYPE),
                           ("symlink.png", tarfile.SYMTYPE),
                           ("hardlink.png", tarfile.LNKTYPE)):
            with self.subTest(name=name):
                archive = self.root / "release.tar.gz"
                with tarfile.open(archive, "w:gz") as bundle:
                    bundle.addfile(tarfile.TarInfo("allowed.txt"))
                    member = tarfile.TarInfo(name)
                    member.type = mode
                    member.linkname = "../outside.png"
                    bundle.addfile(member)
                self.check_rejected_archive(archive)

    def check_rejected_archive(self, archive):
        destination = self.root / "extract"
        destination.mkdir(exist_ok=True)
        self.assert_rejected("invalid_archive", lambda: watermark._extract(archive, destination))
        self.assertFalse((self.root / "outside.png").exists())
        self.assertFalse(list(destination.iterdir()))
