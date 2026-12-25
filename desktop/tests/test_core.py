import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2] / "engine")]
import pymupdf
from structured_reading import installation_lock
from pagebridge import core
from pagebridge.core import AppError, DocumentStore, _result_staging_directory, sha256, verified_sha256
from pagebridge import cache_storage


def pdf_file(path, pages=1):
    with pymupdf.open() as pdf:
        for _ in range(pages):
            pdf.new_page().insert_text((30, 40), "PageBridge verification PDF")
        pdf.save(path)
    return path


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = pdf_file(self.root / "example 中文.pdf")
        self.store = DocumentStore(self.root / "library")

    def tearDown(self):
        self.temporary.cleanup()

    def imported(self):
        return self.store.import_pdf(self.source)

    def test_import_copy_dedup_and_independent_storage(self):
        first = self.imported()
        second = self.imported()
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["input_path"], str(self.source))
        self.assertEqual(sha256(first["input_path"]), sha256(self.source))
        self.assertEqual(DocumentStore(self.store.root).documents(), [first])

    def test_cache_cleanup_keeps_recoverable_readings_and_checks_running_jobs(self):
        document = self.imported()
        attempt, temporary = self.store.new_attempt(document["id"])
        (temporary / "raw.json").write_text("{}")
        with self.assertRaises(AppError):
            cache_storage.clear(self.store, "taskFiles")
        self.store.finish_failure(document["id"], "fixture")
        available = temporary.parent / str(uuid.uuid4()) / "result-saved"
        available.mkdir(parents=True)
        draft = available / "reading.json"
        draft.write_text("{}")
        redundant = temporary.parent / str(uuid.uuid4())
        saved = temporary.parent.parent / "results" / redundant.name
        for copy in (redundant / "result-saved", saved):
            copy.mkdir(parents=True)
            (copy / "reading.json").write_bytes(b"identical")
            (copy / "background-1.png").write_bytes(b"identical background")
        with patch.dict(os.environ, {"PAGEBRIDGE_MINERU_RUNTIME": str(self.root / "empty-mineru")}):
            usage = cache_storage.usage(self.store)
            result = cache_storage.clear(self.store, "taskFiles")
        self.assertEqual(usage["pendingReadings"]["count"], 1)
        self.assertEqual(usage["taskFiles"]["count"], 2)
        self.assertEqual(result, {"removed": 2, "failed": 0})
        self.assertFalse(temporary.exists())
        self.assertFalse(redundant.exists())
        self.assertTrue((saved / "background-1.png").is_file())
        self.assertTrue(draft.is_file())

    def test_mineru_cache_is_shared_with_the_parser_and_respects_the_install_lock(self):
        runtime = (self.root / "shared" / "mineru" / "4.0.12").resolve()
        model = runtime / "home" / "model.onnx"
        download = runtime / "uv-cache" / "package.whl"
        for fixture in (model, download):
            fixture.parent.mkdir(parents=True)
            fixture.write_bytes(b"fixture")

        async def while_installing():
            async with installation_lock(runtime):
                return await asyncio.to_thread(cache_storage.clear, self.store, "minerUDownloads")

        with patch.dict(os.environ, {"PAGEBRIDGE_MINERU_RUNTIME": ""}), \
                patch.object(cache_storage, "runtime_directory", return_value=runtime):
            usage = cache_storage.usage(self.store)
            self.assertEqual(usage["minerU"]["bytes"], 7)
            self.assertEqual(usage["minerU"]["location"], str(runtime))
            self.assertEqual(usage["minerUDownloads"]["bytes"], 7)
            self.assertEqual(asyncio.run(while_installing()), {"removed": 0, "failed": 1})
            self.assertEqual(cache_storage.clear(self.store, "minerUDownloads"), {"removed": 1, "failed": 0})
        self.assertTrue(model.is_file())
        self.assertFalse(download.exists())

    def test_mineru_venv_usage_is_counted_cached_when_ready_and_invalidated(self):
        cache_storage._RUNTIME_BYTES_CACHE.clear()
        self.addCleanup(cache_storage._RUNTIME_BYTES_CACHE.clear)
        runtime = (self.root / "shared" / "mineru" / "4.0.12").resolve()
        venv_file = runtime / ".venv" / "Lib" / "site-packages" / "pkg.py"
        base_file = runtime / "base-python-3.12.12" / "python.exe"
        model = runtime / "home" / "model.onnx"
        download = runtime / "uv-cache" / "pkg.whl"
        for fixture, payload in ((venv_file, b"a" * 11), (base_file, b"b" * 13), (model, b"c" * 7), (download, b"d" * 5)):
            fixture.parent.mkdir(parents=True, exist_ok=True)
            fixture.write_bytes(payload)
        try:
            (runtime / ".venv" / "linked-model.onnx").symlink_to(model)
        except OSError:
            pass

        real_scandir = os.scandir
        venv_prefix = str(runtime / ".venv")
        venv_scans = 0

        def counting_scandir(path):
            nonlocal venv_scans
            if str(path) == venv_prefix or str(path).startswith(venv_prefix + os.sep):
                venv_scans += 1
            return real_scandir(path)

        with patch.dict(os.environ, {"PAGEBRIDGE_MINERU_RUNTIME": ""}), \
                patch.object(cache_storage, "runtime_directory", return_value=runtime), \
                patch.object(cache_storage.os, "scandir", side_effect=counting_scandir):
            first = cache_storage.usage(self.store)
            self.assertEqual(first["minerU"]["bytes"], 31)
            self.assertEqual(first["minerUDownloads"]["bytes"], 5)
            self.assertGreater(venv_scans, 0)

            venv_scans = 0
            second = cache_storage.usage(self.store)
            self.assertEqual(second["minerU"]["bytes"], 31)
            self.assertGreater(venv_scans, 0)

            ready = runtime / "ready.json"
            setup_log = runtime / "setup.log"
            ready.write_bytes(b'{"ready":true}')
            setup_log.write_bytes(b"ok")
            expected = 31 + len(ready.read_bytes()) + len(setup_log.read_bytes())

            venv_scans = 0
            warm = cache_storage.usage(self.store)
            self.assertEqual(warm["minerU"]["bytes"], expected)
            self.assertGreater(venv_scans, 0)

            venv_scans = 0
            cached = cache_storage.usage(self.store)
            self.assertEqual(cached["minerU"]["bytes"], expected)
            self.assertEqual(venv_scans, 0)

            extra = runtime / ".venv" / "Lib" / "site-packages" / "extra.py"
            extra.write_bytes(b"e" * 19)
            setup_log.write_bytes(b"updated log")
            expected_after = 31 + 19 + len(ready.read_bytes()) + len(setup_log.read_bytes())

            venv_scans = 0
            refreshed = cache_storage.usage(self.store)
            self.assertEqual(refreshed["minerU"]["bytes"], expected_after)
            self.assertGreater(venv_scans, 0)

    def test_tree_bytes_skips_junction_entries(self):
        folder = self.root / "junction-test"
        folder.mkdir()

        class FakeEntry:
            def __init__(self, path, *, junction=False, file_size=0):
                self.path = str(path)
                self._junction = junction
                self._file_size = file_size

            def is_symlink(self):
                return False

            def is_junction(self):
                return self._junction

            def is_dir(self, *, follow_symlinks=True):
                return self._junction

            def is_file(self, *, follow_symlinks=True):
                return not self._junction

            def stat(self, *, follow_symlinks=True):
                return type("Stat", (), {"st_size": self._file_size})()

        class FakeScan:
            def __init__(self, items):
                self._items = items

            def __enter__(self):
                return iter(self._items)

            def __exit__(self, *args):
                return False

        scanned = []

        def fake_scandir(path):
            scanned.append(path)
            return FakeScan([FakeEntry(folder / "link", junction=True), FakeEntry(folder / "data.bin", file_size=42)])

        with patch.object(cache_storage.os, "scandir", side_effect=fake_scandir):
            self.assertEqual(cache_storage.tree_bytes(folder), 42)
        self.assertEqual(scanned, [str(folder)])

    def test_page_info_preserves_rotation_crop_and_mixed_sizes_without_rendering(self):
        mixed = self.root / "mixed-pages.pdf"
        with pymupdf.open() as pdf:
            pdf.new_page(width=612, height=792)
            pdf.new_page(width=400, height=800).set_rotation(90)
            pdf.new_page(width=600, height=900).set_cropbox(pymupdf.Rect(0, 0, 300, 500))
            pdf.save(mixed)
        doc = self.store.import_pdf(mixed)
        with patch("pymupdf.Page.get_pixmap", side_effect=AssertionError("Geometry must not rasterize")):
            info = self.store.page_info(doc["id"])
        self.assertEqual(info, {"page_count": 3, "pages": [
            {"page": 0, "width": 612.0, "height": 792.0, "rotation": 0},
            {"page": 1, "width": 800.0, "height": 400.0, "rotation": 90},
            {"page": 2, "width": 300.0, "height": 500.0, "rotation": 0}]})

    def test_invalid_pdf_rolls_back_new_directory(self):
        self.source.write_text("not a pdf")
        with self.assertRaises(AppError):
            self.imported()
        self.assertEqual(self.store.documents(), [])
        self.assertEqual(list((self.store.root / "documents").iterdir()), [])

    def test_busy_mutations_rejected_and_short_lived_reader_does_not_recover(self):
        doc = self.imported()
        self.store.new_attempt(doc["id"])
        with self.assertRaises(AppError):
            self.store.trash(doc["id"])
        self.assertEqual(DocumentStore(self.store.root).get(doc["id"])["status"], "running")
        self.assertEqual(DocumentStore(self.store.root, recover_interrupted=True).get(doc["id"])["status"], "interrupted")

    def test_safe_export(self):
        doc = self.imported()
        destination = self.root / "export.pdf"
        self.store.export_pdf(doc["id"], "original", destination)
        self.assertEqual(sha256(destination), doc["input_sha256"])
        with self.assertRaises(AppError):
            self.store.export_pdf(doc["id"], "original", self.store.root / "bad.pdf")

    def test_windows_result_stage_uses_inherited_directory_creation(self):
        with patch("pagebridge.core.os.name", "nt"), patch("pagebridge.core.tempfile.mkdtemp", side_effect=AssertionError("Windows must not request the mode-0700 temp ACL")):
            first = _result_staging_directory(self.root)
            second = _result_staging_directory(self.root)
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, self.root)
        self.assertTrue(first.is_dir() and first.name.startswith(".commit-"))

    @unittest.skipIf(os.name == "nt", "POSIX directory mode")
    def test_posix_result_stage_keeps_private_mode(self):
        stage = _result_staging_directory(self.root)
        self.assertEqual(stage.stat().st_mode & 0o777, 0o700)

    def test_symlink_export_cannot_overwrite_input(self):
        doc = self.imported()
        link = self.root / "link.pdf"
        try:
            link.symlink_to(doc["input_path"])
        except OSError:
            self.skipTest("symlink creation unavailable")
        with self.assertRaises(AppError):
            self.store.export_pdf(doc["id"], "original", link)
        self.assertEqual(sha256(doc["input_path"]), doc["input_sha256"])

    def test_corrupt_library_preserved(self):
        self.store.path.write_text('{"version":99}')
        before = self.store.path.read_bytes()
        with self.assertRaises(AppError):
            DocumentStore(self.store.root)
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_owner_password_edit_restricted_pdf_imports_while_user_password_rejected(self):
        restricted = self.root / "edit-restricted.pdf"
        locked = self.root / "user-locked.pdf"
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((30, 40), "Owner restricted PDF")
            pdf.save(restricted, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner-only", user_pw="",
                     permissions=pymupdf.PDF_PERM_PRINT)
            pdf.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="secret",
                     permissions=pymupdf.PDF_PERM_PRINT)
        imported = self.store.import_pdf(restricted)
        self.assertEqual(imported["page_count"], 1)
        self.assertEqual(self.store.page_info(imported["id"])["page_count"], 1)
        with self.assertRaisesRegex(AppError, "加密"):
            self.store.import_pdf(locked)

    def test_verified_sha256_caches_unchanged_file_and_invalidates_on_change(self):
        core._SHA256_CACHE.clear()
        self.addCleanup(core._SHA256_CACHE.clear)
        sample = self.root / "cached.bin"
        sample.write_bytes(b"first-version")
        real_sha256 = core.sha256
        calls = 0

        def counting_sha256(path):
            nonlocal calls
            calls += 1
            return real_sha256(path)

        with patch.object(core, "sha256", side_effect=counting_sha256):
            first = verified_sha256(sample)
            second = verified_sha256(sample)
            self.assertEqual(first, second)
            self.assertEqual(calls, 1)
            sample.write_bytes(b"second-version-longer")
            third = verified_sha256(sample)
            self.assertNotEqual(third, first)
            self.assertEqual(calls, 2)

    def test_redirected_attempt_directory_rejected(self):
        doc = self.imported()
        external = self.root / "external"
        external.mkdir()
        attempts = self.store.root / "documents" / doc["id"] / "attempts"
        try:
            attempts.symlink_to(external, target_is_directory=True)
        except OSError:
            self.skipTest("symlink creation unavailable")
        with self.assertRaisesRegex(AppError, "重定向"):
            self.store.new_attempt(doc["id"])
        self.assertEqual(list(external.iterdir()), [])



if __name__ == "__main__":
    unittest.main()
