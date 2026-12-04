import asyncio
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mineru_models as models
import structured_reading as reading


def fingerprint(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class MinerUModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.current, self.legacy = b"preferred", b"old"
        self.item = {"path": "Table/test.onnx", **fingerprint(self.current), "compatible": [fingerprint(self.legacy)]}
        self.spec = {"directory": "home/models/Basic", "files": [self.item],
                     "snapshots": {"ModelScope": "https://ms.test/resolve/first-pin",
                                   "Hugging Face": "https://hf.test/resolve/second-pin"}}
        self.file = self.root / self.spec["directory"] / self.item["path"]
        self.file.parent.mkdir(parents=True)
        self.log = io.BytesIO()
        self.requests = []

    async def prepare(self, handler=None, *, update=False):
        client_class = httpx.AsyncClient

        def respond(request):
            self.requests.append(request)
            return handler(request)

        def client(**options):
            if handler is None:
                self.fail("An up-to-date or compatible installation must work offline")
            return client_class(transport=httpx.MockTransport(respond), **options)

        with patch.object(httpx, "AsyncClient", client):
            await models.prepare_models(self.root, self.spec, Mock(), self.log, update=update)

    def test_both_sources_are_pinned_and_each_artifact_has_a_preferred_digest(self):
        spec = models.manifest()
        self.assertEqual(list(spec["snapshots"]), ["ModelScope", "Hugging Face"])
        for snapshot in spec["snapshots"].values():
            self.assertRegex(snapshot, r"^https://[^?#]+/resolve/[0-9a-f]{40}$")
        files = spec["files"]
        self.assertEqual(len({item["path"] for item in files}), 13)
        for item in files:
            for version in [item, *item.get("compatible", [])]:
                self.assertGreater(version["bytes"], 0)
                self.assertRegex(version["sha256"], r"^[0-9a-f]{64}$")

    async def test_ordinary_preparation_reuses_either_version_offline(self):
        for data in (self.legacy, self.current):
            self.file.write_bytes(data)
            await self.prepare()
            self.assertEqual(self.file.read_bytes(), data)

    async def test_manual_update_requests_only_changed_file_then_works_offline(self):
        unchanged = self.file.with_name("other.onnx")
        unchanged.write_bytes(b"other")
        self.spec["files"].append({"path": "Table/other.onnx", **fingerprint(b"other")})
        self.file.write_bytes(self.legacy)

        def source(_):
            self.assertEqual(self.file.read_bytes(), self.legacy)
            return httpx.Response(200, content=self.current)

        await self.prepare(source, update=True)
        await self.prepare(update=True)
        self.assertEqual([str(req.url) for req in self.requests], ["https://ms.test/resolve/first-pin/Table/test.onnx"])
        self.assertEqual(self.file.read_bytes(), self.current)

    async def test_timeout_falls_back_to_other_fixed_snapshot(self):
        def mirrors(request):
            if request.url.host == "ms.test":
                raise httpx.ReadTimeout("stalled", request=request)
            return httpx.Response(200, content=self.current)

        await self.prepare(mirrors)
        self.assertEqual([req.url.path for req in self.requests],
                         ["/resolve/first-pin/Table/test.onnx", "/resolve/second-pin/Table/test.onnx"])
        self.assertIn(b"ReadTimeout", self.log.getvalue())
        self.assertEqual(self.file.read_bytes(), self.current)

    async def test_corruption_and_cancellation_preserve_old_model(self):
        self.file.write_bytes(self.legacy)
        with self.assertRaisesRegex(models.ModelDownloadError, "Table/test.onnx.*完整性"):
            await self.prepare(lambda _: httpx.Response(200, content=b"incorrect"), update=True)
        self.assertIn(b"SHA-256", self.log.getvalue())
        self.assertEqual(self.file.read_bytes(), self.legacy)

        def interrupt(_):
            raise asyncio.CancelledError
        self.requests.clear()
        with self.assertRaises(asyncio.CancelledError):
            await self.prepare(interrupt, update=True)
        self.assertEqual(len(self.requests), 1)
        await self.prepare()

    async def test_interrupted_file_resumes_and_corrupt_partial_restarts(self):
        cache = self.root / "model-downloads"
        cache.mkdir()
        part = cache / (self.item["sha256"] + ".part")
        for prefix in (self.current[:3], b"bad"):
            part.write_bytes(prefix)
            self.file.unlink(missing_ok=True)
            self.requests.clear()

            def serve(request):
                if request.headers.get("Range") == "bytes=3-":
                    return httpx.Response(206, headers={"Content-Range": "bytes 3-8/9"}, content=self.current[3:])
                return httpx.Response(200, content=self.current)

            await self.prepare(serve)
            self.assertEqual(len(self.requests), 1 if prefix == self.current[:3] else 2)
            self.assertEqual(self.file.read_bytes(), self.current)
            self.assertFalse(part.exists())

    async def test_cancelling_an_active_download_preserves_old_model_and_resumes(self):
        prefix = b"x" * (256 * 1024)
        payload = prefix + b"tail"
        self.item.update(fingerprint(payload))
        self.file.write_bytes(self.legacy)
        waiting = asyncio.Event()

        class InterruptedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield prefix
                waiting.set()
                await asyncio.Future()

        task = asyncio.create_task(self.prepare(lambda _: httpx.Response(200, stream=InterruptedStream()), update=True))
        await asyncio.wait_for(waiting.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.file.read_bytes(), self.legacy)
        self.assertEqual(len(self.requests), 1)

        def resume(request):
            self.assertEqual(request.headers["Range"], f"bytes={len(prefix)}-")
            return httpx.Response(206, headers={"Content-Range": f"bytes {len(prefix)}-{len(payload)-1}/{len(payload)}"},
                                  content=b"tail")

        await self.prepare(resume, update=True)
        self.assertEqual(self.file.read_bytes(), payload)

    async def test_mirror_can_ignore_range_and_return_the_whole_model(self):
        cache = self.root / "model-downloads"
        cache.mkdir()
        (cache / (self.item["sha256"] + ".part")).write_bytes(b"partial")
        await self.prepare(lambda _: httpx.Response(200, content=self.current))
        self.assertEqual(self.requests[0].headers["Range"], "bytes=7-")
        self.assertEqual(self.file.read_bytes(), self.current)

    async def test_old_receipt_revalidates_locally_and_same_size_changes_are_detected(self):
        python = reading.runtime_python(self.root)
        python.parent.mkdir(parents=True)
        python.touch()
        self.file.write_bytes(self.legacy)
        receipt = self.root / "ready.json"
        receipt.write_text(json.dumps({"mineruVersion": reading.VERSION, "modelsManifestSHA256": "previous"}))
        with (patch.object(reading, "runtime_directory", return_value=self.root),
              patch.object(models, "manifest", return_value=self.spec),
              patch.object(reading, "run_process", new=AsyncMock(return_value=0)),
              patch.object(httpx, "AsyncClient", side_effect=AssertionError("unexpected network"))):
            await reading.ensure_runtime(Mock())
            self.assertTrue(reading.runtime_ready(self.root))
            self.assertEqual(self.file.read_bytes(), self.legacy)
            self.file.write_bytes(b"bad")
            self.assertFalse(reading.runtime_ready(self.root))
            self.assertEqual(models.pending_files(self.file.parents[1], [self.item], update=False), [self.item])
