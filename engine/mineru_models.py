"""Install verified MinerU Basic model files from immutable official snapshots."""
import asyncio
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import quote

import httpx


MANIFEST = Path(__file__).with_name("mineru-models.json")
STALL_SECONDS = 120


def manifest():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def file_stamps(root, spec):
    directory = root / spec["directory"]
    stamps = {}
    for item in spec["files"]:
        stat = (directory / item["path"]).stat()
        stamps[item["path"]] = [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
    return stamps


def pending_files(directory, files, *, update):
    needed = []
    for item in files:
        path = directory / item["path"]
        if path.is_file():
            versions = [item] if update else [item, *item.get("compatible", [])]
            size = path.stat().st_size
            hashes = {v["sha256"] for v in versions if v["bytes"] == size}
            if hashes and sha256(path) in hashes:
                continue
        needed.append(item)
    return needed


class ModelDownloadError(Exception):
    """A user-facing download error with only bundled filenames and source names."""


class InvalidModel(ValueError):
    """The mirror returned bytes outside the pinned file's range or digest."""


async def fetch_file(client, url, item, part, progress):
    size = item["bytes"]
    offset = part.stat().st_size if part.is_file() else 0
    if offset >= size:
        if offset == size and await asyncio.to_thread(sha256, part) == item["sha256"]:
            return
        part.unlink()
        offset = 0
    # A damaged partial or an unsupported range gets one clean request at this mirror.
    while True:
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        try:
            async with client.stream("GET", url, headers=headers) as response:
                if response.status_code == 416 and offset:
                    raise InvalidModel("range")
                response.raise_for_status()
                if response.status_code == 206:
                    if response.headers.get("Content-Range") != f"bytes {offset}-{size - 1}/{size}":
                        raise InvalidModel("range")
                    start = offset
                elif response.status_code == 200:
                    start = 0
                else:
                    raise InvalidModel("status")
                received = start
                with part.open("ab" if start else "wb") as stream:
                    async for chunk in response.aiter_bytes(256 * 1024):
                        received += len(chunk)
                        if received > size:
                            raise InvalidModel("size")
                        stream.write(chunk)
                        progress(received)
            if received != size:
                raise InvalidModel("size")
            if await asyncio.to_thread(sha256, part) != item["sha256"]:
                raise InvalidModel("SHA-256")
            return
        except InvalidModel:
            part.unlink(missing_ok=True)
            if not offset:
                raise
            offset = 0


async def prepare_models(root, spec, events, log, *, update=False):
    directory = root / spec["directory"]
    pending = await asyncio.to_thread(pending_files, directory, spec["files"], update=update)
    if not pending:
        return
    cache = root / "model-downloads"
    cache.mkdir(exist_ok=True)
    total = sum(item["bytes"] for item in pending)
    done = 0
    last_report = 0.0

    def progress(received):
        nonlocal last_report
        now = time.monotonic()
        if now - last_report >= 0.5:
            last_report = now
            events.emit("stage", stage="prepare", message=f"正在下载 MinerU 模型：{(done + received) / 2**20:.0f} / {total / 2**20:.0f} MB")

    index = 0
    integrity_failure = None
    async with httpx.AsyncClient(follow_redirects=True, headers={"Accept-Encoding": "identity"},
                                 timeout=httpx.Timeout(STALL_SECONDS, connect=20)) as client:
        for source, snapshot in spec["snapshots"].items():
            events.emit("stage", stage="prepare", message=f"正在从 {source} 下载 MinerU 模型。")
            try:
                async with asyncio.timeout(3 * 3600):
                    while index < len(pending):
                        item = pending[index]
                        name = item["path"]
                        part = cache / (item["sha256"] + ".part")
                        await fetch_file(client, f"{snapshot}/{quote(name)}", item, part, progress)
                        target = directory / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        part.replace(target)
                        done += item["bytes"]
                        index += 1
                return
            except (httpx.HTTPError, TimeoutError, InvalidModel) as error:
                if isinstance(error, InvalidModel):
                    integrity_failure = name
                reason = str(error) if isinstance(error, InvalidModel) else type(error).__name__
                if isinstance(error, httpx.HTTPStatusError):
                    reason += f" {error.response.status_code}"
                log.write(f"\n[PageBridge] {source} {name}: {reason}\n".encode("utf-8"))
                log.flush()
    if integrity_failure == name:
        raise ModelDownloadError(f"MinerU 模型文件 {name} 未通过完整性校验。详细信息见组件目录中的 setup.log。")
    raise ModelDownloadError(f"无法从官方源下载 MinerU 模型文件 {name}，请检查网络或代理后重试。详细信息见组件目录中的 setup.log。")
