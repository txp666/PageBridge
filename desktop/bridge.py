#!/usr/bin/env python3
"""Private UTF-8 RPC bridge, with optional persistent local-document sessions.

Normal replies: {ok: true, result: ...} / {ok: false, error: ...}.
Translation and reading-export replies: protocol-v1 NDJSON. A translation's
terminal result includes document; an export's includes outputPath.
Serve starts with action=serve, protocolVersion=1 and a UUID requestId. Each
following local request receives exactly one response with the same requestId.
Credentials are never returned. All request/response bytes are UTF-8.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time
import uuid

PROTOCOL_FD = None
if __name__ == "__main__":
    # Native PDF diagnostics cannot contaminate JSON or expose document text.
    PROTOCOL_FD = os.dup(sys.stdout.fileno())
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)
    os.close(null)

import pymupdf

from pagebridge.core import AppError, DocumentStore, atomic_file, sha256, verified_sha256
from pagebridge.reading import READING_ACTIONS, _destination, dispatch_reading, search_document_for_doc
from pagebridge import assistant
from pagebridge import cache_storage
from pagebridge.glossaries import GlossaryStore
from pagebridge import library_search
from pagebridge import literature
from pagebridge import updates
from pagebridge import structured
from pagebridge.services import (
    ServiceStore,
    list_models,
    new_profile,
    probe_service,
    same_credential_destination,
    worker_service,
)
from pagebridge.worker import WorkerTask


GLOSSARY_ACTIONS = {
    "glossaries": lambda store, r: store.snapshot(),
    "glossary_get": lambda store, r: store.get(r.get("glossary_id")),
    "glossary_create": lambda store, r: store.create(r.get("name"), r.get("text", ""), r.get("source_language"), r.get("target_language")),
    "glossary_duplicate": lambda store, r: store.duplicate(r.get("glossary_id")),
    "glossary_update": lambda store, r: store.update(r.get("glossary_id"), r.get("name"), r.get("text"), r.get("source_language"), r.get("target_language")),
    "glossary_delete": lambda store, r: store.delete(r.get("glossary_id")),
    "glossary_import": lambda store, r: store.import_file(r.get("path")),
    "glossary_export": lambda store, r: store.export_file(r.get("glossary_id"), r.get("destination")),
}
DOCUMENT_GLOSSARY_ACTIONS = frozenset({"glossary_add_terms", "glossary_link"})
SERVICE_ACTIONS = frozenset({"profiles", "save_profile", "delete_profile", "set_active", "new_profile"})
WRITE_LOCK = threading.Lock()
MAX_REQUEST_BYTES = 1_048_576
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
LOCAL_ACTIONS = (frozenset({"list", "recover", "import", "rename", "folders", "create_folder", "rename_folder",
                            "delete_folder", "move", "trash", "favorite", "reading", "export", "render", "page_info",
                            "reading_page", "update_reading_block", "preview_term_impact",
                            "assistant_history", "assistant_clear", "library_search",
                            "cache_usage", "cache_clear"})
                 | SERVICE_ACTIONS | frozenset(GLOSSARY_ACTIONS) | DOCUMENT_GLOSSARY_ACTIONS
                 | READING_ACTIONS | literature.LOCAL_ACTIONS | updates.ACTIONS)
STREAMING_ACTIONS = frozenset({"translate", "export_reading", "suggest_terms", "update_mineru_models"})
ENGINE_ROOT = Path(__file__).resolve().parent.parent / "engine"


def make_protocol_reader(descriptor):
    if sys.platform != "win32":
        return lambda count: os.read(descriptor, count)
    # A pending synchronous stdin read can deadlock native-library startup.
    # Peek first, then read only available bytes without retaining a CRT lock.
    import ctypes
    from ctypes import wintypes
    import msvcrt
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    api.ReadFile.restype = wintypes.BOOL
    api.GetFileType.argtypes = [wintypes.HANDLE]
    api.GetFileType.restype = wintypes.DWORD
    api.PeekNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                 ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    api.PeekNamedPipe.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(descriptor)
    is_pipe = api.GetFileType(handle) == 3

    def read(count):
        if is_pipe:
            available = wintypes.DWORD()
            while True:
                if not api.PeekNamedPipe(handle, None, 0, None, ctypes.byref(available), None):
                    error = ctypes.get_last_error()
                    if error in (109, 232):
                        return b""
                    raise ctypes.WinError(error)
                if available.value:
                    count = min(count, available.value)
                    break
                time.sleep(0.02)
        buffer = ctypes.create_string_buffer(count)
        received = wintypes.DWORD()
        if not api.ReadFile(handle, buffer, count, ctypes.byref(received), None):
            error = ctypes.get_last_error()
            if error in (109, 232):
                return b""
            raise ctypes.WinError(error)
        return buffer.raw[:received.value]

    return read


class ProtocolBuffer:
    """Chunk-buffered line reader for stdin pipes; avoids 1-byte Win32 syscalls."""

    def __init__(self, reader):
        self._reader = reader
        self._pending = bytearray()

    def read_line(self, limit=MAX_REQUEST_BYTES, require_newline=False):
        while True:
            newline = self._pending.find(b"\n")
            if newline >= 0:
                if newline > limit:
                    self._pending.clear()
                    raise AppError("请求内容过大。")
                line = bytes(self._pending[:newline])
                del self._pending[:newline + 1]
                return line
            if len(self._pending) > limit:
                self._pending.clear()
                raise AppError("请求内容过大。")
            chunk = self._reader(min(4096, limit + 1 - len(self._pending)))
            if not chunk:
                if self._pending and require_newline:
                    self._pending.clear()
                    raise AppError("请求消息未完整结束。")
                line = bytes(self._pending)
                self._pending.clear()
                return line
            self._pending.extend(chunk)


READ_PROTOCOL = make_protocol_reader(sys.stdin.fileno()) if __name__ == "__main__" else None
PROTOCOL_INPUT = ProtocolBuffer(READ_PROTOCOL) if READ_PROTOCOL is not None else None


def emit(value):
    data = (json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    if len(data) > MAX_RESPONSE_BYTES:
        raise AppError("后台响应过大，请缩小文档库后重试。")
    with WRITE_LOCK:
        if PROTOCOL_FD is None:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        else:
            while data:
                data = data[os.write(PROTOCOL_FD, data):]


def read_line(limit=MAX_REQUEST_BYTES, require_newline=False):
    reader = PROTOCOL_INPUT if PROTOCOL_INPUT is not None else ProtocolBuffer(READ_PROTOCOL)
    return reader.read_line(limit=limit, require_newline=require_newline)


@contextmanager
def library_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".desktop-library.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            if stream.seek(0, 2) == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            # Windows LK_LOCK retries for ten seconds without a busy spin.
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def data_root(request):
    value = request.get("dataRoot")
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise AppError("必须指定独立的本地应用数据目录。")
    root = Path(value).resolve()
    # Never read/write the existing native Mac user's library during dev tests.
    native_mac = Path.home() / "Library/Application Support/PageBridge"
    if os.name != "nt" and (root == native_mac or root.is_relative_to(native_mac)):
        raise AppError("Windows 测试必须使用独立数据目录，不能打开 Mac 存量文档库。")
    return root


def render_for_source(root, source, request):
    page_number = request.get("page", 0)
    width = request.get("width", 1100)
    if type(page_number) is not int or type(width) is not int or not 140 <= width <= 2800:
        raise AppError("预览页码或尺寸无效。")
    source_hash = verified_sha256(source)
    cache = Path(root) / "preview-cache"
    cache.mkdir(exist_ok=True)
    target = cache / f"{source_hash}-{page_number}-{width}.png"
    created = False
    with pymupdf.open(source) as pdf:
        if pdf.needs_pass or not 0 <= page_number < pdf.page_count:
            raise AppError("预览页码超出文档范围。")
        page = pdf[page_number]
        if page.rect.width <= 0 or page.rect.height <= 0:
            raise AppError("PDF 页面尺寸无效。")
        scale = min(width / page.rect.width, 3600 / page.rect.height)
        if not target.exists():
            atomic_file(target, page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).save)
            created = True
        result = {"path": str(target), "page_count": pdf.page_count, "page": page_number,
                  "width": round(page.rect.width * scale), "height": round(page.rect.height * scale)}
    if created:
        # Keep a bounded cache; files in use by a Windows ImageSource may be locked.
        files = sorted(cache.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        total = 0
        for file in files:
            total += file.stat().st_size
            if total > 128 * 1024 * 1024 and file != target:
                try:
                    file.unlink()
                except OSError:
                    pass
    return result


def render(store, request):
    return render_for_source(store.root, store.get(request["document_id"])["input_path"], request)


def network_request(request, root):
    # Capture the exact saved destination and credential while locked, then
    # release the document lock before any provider network request.
    with library_lock(root):
        services = ServiceStore(root)
        if request.get("profile"):
            profile = request["profile"]
            key = request.get("apiKey", "")
            if "apiKey" not in request:
                try:
                    previous = services.get(profile["id"])
                except AppError:
                    previous = None
                if previous and same_credential_destination(previous, profile):
                    key = services.key(profile["id"])
        else:
            profile = services.get(request["service_id"])
            key = services.key(profile["id"])
    return list_models(profile, key) if request["action"] == "list_models" else probe_service(profile, key)


def assistant_request(request, root):
    # The prepared value contains credentials and is never a wire response.
    # Reopen storage after the network call so a clear or another question can
    # invalidate this answer without blocking PDF reading or annotation edits.
    with library_lock(root):
        # Glossary renderings in the question add source-language search terms.
        request = dict(request, extra_terms=GlossaryStore(root, ENGINE_ROOT / "glossaries").expansion_terms(request.get("question")))
        prepared = assistant.prepare(DocumentStore(root), ServiceStore(root), request)
    answer = assistant.request_answer(prepared)
    with library_lock(root):
        return assistant.finish(DocumentStore(root), prepared, answer)


def literature_request(request, root):
    with library_lock(root):
        preferences = literature.LiteratureSettings(root)
        # PDF opening does not need an OpenAlex credential and should still
        # work if that optional credential is temporarily unavailable.
        settings = {name: preferences.value[name] for name in ('source', 'scihub_base_url')}
        key = preferences.key() if request['action'] == 'literature_search' else None
    if request['action'] == 'literature_search':
        return literature.search(request, api_key=key)
    # Resolution/download/validation use their own isolated temporary file and
    # never block the shared reader or hold the library lock across network I/O.
    with literature.open_document(root, request, settings) as opened:
        if isinstance(opened, dict):
            return opened
        with library_lock(root):
            document = DocumentStore(root).import_pdf(opened.path)
        return {'document': document, 'source': opened.source}


def dispatch(request, root):
    action = request["action"]
    if action in updates.ACTIONS:
        try:
            if action == "update_prepare_install":
                with library_lock(root):
                    if any(doc["status"] in {"running", "cancelling"} for doc in DocumentStore(root).documents()):
                        raise AppError("请先完成或取消翻译，再安装更新。")
            return updates.dispatch(root, action)
        except updates.UpdateError as error:
            raise AppError(str(error)) from error
    if action == "translate":
        translate(request, root)
        return
    if action == "export_reading":
        export_reading(request, root)
        return
    if action == "suggest_terms":
        suggest_terms(request, root)
        return
    if action == "update_mineru_models":
        events = JobEvents()
        envelope = dict(protocolVersion=1, jobId=events.job_id, attemptId=events.attempt_id, action=action)
        task = start_task(envelope, events)
        task.join()
        if task.cancelled:
            events.finish("error", stage="cancelled", message="已取消更新 MinerU 模型。")
        elif task.error or not task.result:
            events.finish("error", message=task.error or "MinerU 模型更新失败。")
        else:
            events.finish("result", message=task.result["message"])
        return
    if action in {"list_models", "probe"}:
        return network_request(request, root)
    if action == "assistant_ask":
        return assistant_request(request, root)
    if action in literature.NETWORK_ACTIONS:
        return literature_request(request, root)
    if action == "new_profile":
        return new_profile(request.get("provider", "ollama"))
    if action == "cache_usage":
        with library_lock(root):
            documents = DocumentStore(root).documents()
        return cache_storage.usage_for(root, documents)
    if action in {"render", "reading_page", "page_info", "search_document", "preview_term_impact"}:
        with library_lock(root):
            doc = DocumentStore(root).get(request.get("document_id"))
        if action == "render":
            return render_for_source(root, doc["input_path"], request)
        if action == "reading_page":
            return structured.page_result_for_doc(root, doc, request, lock_fn=library_lock)
        if action == "search_document":
            return search_document_for_doc(root, doc, request)
        if action == "preview_term_impact":
            return _preview_term_impact_for_doc(root, doc, request.get("term") or "")
        return DocumentStore.page_info_for_path(doc["input_path"])
    # Per-RPC locking protects independent WinUI child processes from clobbering
    # each other's atomic snapshots. Long translation holds no storage lock.
    with library_lock(root):
        if action == "profiles":
            services = ServiceStore(root)
            return {"profiles": services.profiles(), "active_id": services.active_id,
                    "saved_key_ids": services.saved_key_ids(),
                    "credential_storage": services.vault.storage_description}
        if action == "save_profile":
            return ServiceStore(root).save(request["profile"], request.get("apiKey"))
        if action == "delete_profile":
            ServiceStore(root).delete(request["service_id"])
            return None
        if action == "set_active":
            ServiceStore(root).set_active(request["service_id"])
            return None
        store = DocumentStore(root)
        identifier = request.get("document_id")
        if action == "list": result = store.documents()
        elif action == "recover":
            updates.recover(root)
            result = DocumentStore(root, recover_interrupted=True).documents()
        elif action == "import": result = store.import_pdf(request["path"])
        elif action == "rename": result = store.rename(identifier, request["name"])
        elif action == "folders": result = store.folders()
        elif action == "create_folder": result = store.create_folder(request["name"])
        elif action == "rename_folder": result = store.rename_folder(request["folder_id"], request["name"])
        elif action == "delete_folder": result = store.delete_folder(request["folder_id"])
        elif action == "move": result = store.move_to_folder(identifier, request.get("folder_id"))
        elif action == "trash": result = store.trash(identifier, request.get("value", True))
        elif action == "favorite": result = store.set_favorite(identifier, request.get("value", True))
        elif action == "reading": result = store.update_reading(identifier, request["page"])
        elif action == "export": result = str(store.export_pdf(identifier, request["kind"], request["destination"]))
        elif action == "update_reading_block": result = structured.update_reading_block(store, identifier, request.get("block_id"), request.get("translated_text"))
        elif action in READING_ACTIONS: result = dispatch_reading(store, request)
        elif action == "assistant_history": result = assistant.AssistantStore(store).history(identifier)
        elif action == "assistant_clear": result = assistant.AssistantStore(store).clear(identifier)
        elif action in GLOSSARY_ACTIONS: result = GLOSSARY_ACTIONS[action](GlossaryStore(root, ENGINE_ROOT / "glossaries"), request)
        elif action in DOCUMENT_GLOSSARY_ACTIONS: result = document_glossary(store, GlossaryStore(root, ENGINE_ROOT / "glossaries"), request)
        elif action == "library_search": result = library_search.search(store.documents(), request.get("query"))
        elif action == "cache_clear": result = cache_storage.clear(store, request.get("category"))
        elif action == "literature_settings": result = literature.LiteratureSettings(root).snapshot()
        elif action == "literature_save_settings": result = literature.LiteratureSettings(root).save(request)
        elif action == "literature_cleanup": result = literature.cleanup(root, request.get("operation_id"))
        else:
            raise AppError("不支持的操作。")
    return result


class JobEvents:
    """Protocol-v1 events of one worker job. Progress passes through; the
    terminal event is withheld and sent by the bridge after its own checks."""

    def __init__(self):
        self.job_id, self.attempt_id, self.sequence = str(uuid.uuid4()), str(uuid.uuid4()), 0

    def forward(self, event):
        if event["type"] not in {"result", "error"}:
            self.sequence = event["sequence"]
            emit(event)

    def finish(self, event_type, **values):
        emit(dict(protocolVersion=1, jobId=self.job_id, attemptId=self.attempt_id, sequence=self.sequence + 1, type=event_type, **values))


def start_task(envelope, events):
    """Start the worker; a later {"action": "cancel"} line on stdin cancels it."""
    task = WorkerTask(ENGINE_ROOT, envelope, on_event=events.forward).start()

    def controls():
        while task.running:
            try:
                line = read_line()
                if not line:
                    return
                command = json.loads(line)
                if command == {"action": "cancel"}:
                    task.cancel()
            except (ValueError, OSError):
                return

    threading.Thread(target=controls, name="PageBridge-bridge-control", daemon=True).start()
    return task


def _trim_glossary(text, limit=100_000):
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit + 1)
    return text[:cut] if cut >= 0 else ""


def _extract_glossary_hint_text(doc, artifact, pages_arg, retry_pages, max_chars=240_000):
    pieces = []
    remaining = max_chars
    if artifact is not None:
        pages_by_num = {p["pageNumber"]: p for p in artifact.get("pages", ())}
        target_nums = sorted(idx + 1 for idx in retry_pages) if retry_pages else sorted(pages_by_num)
        for num in target_nums:
            page = pages_by_num.get(num)
            if not page or remaining <= 0:
                continue
            text = "\n".join(b.get("sourceText", "") for b in page.get("blocks", ()) if b.get("sourceText"))
            if text:
                pieces.append(text[:remaining])
                remaining -= len(pieces[-1])
    if pieces or not doc.get("input_path"):
        return "\n".join(pieces)
    target_indices = []
    count = int(doc.get("page_count") or 0)
    if isinstance(pages_arg, str) and pages_arg.strip():
        seen = set()
        for part in pages_arg.split(","):
            bounds = [x.strip() for x in part.strip().split("-")]
            if len(bounds) in (1, 2) and bounds[0].isdigit() and bounds[-1].isdigit():
                first, last = int(bounds[0]), int(bounds[-1])
                if 1 <= first <= last <= count:
                    for num in range(first, last + 1):
                        if num - 1 not in seen:
                            seen.add(num - 1)
                            target_indices.append(num - 1)
    else:
        target_indices = list(range(min(count, 50)))
    try:
        with pymupdf.open(doc["input_path"]) as pdf:
            for idx in target_indices:
                if remaining <= 0 or not 0 <= idx < pdf.page_count:
                    break
                text = pdf[idx].get_text()[:remaining]
                if text:
                    pieces.append(text)
                    remaining -= len(text)
    except Exception:
        pass
    return "\n".join(pieces)


def _preview_term_impact_for_doc(root, doc, term: str):
    needle = str(term or "").strip()
    if not needle or not doc.get("reading_path"):
        return {"matched_blocks": 0, "protected_edited_blocks": 0, "matched_pages": 0}
    try:
        _, (artifact, _, _, _) = structured._committed_snapshot_for_doc(root, doc)
    except AppError:
        return {"matched_blocks": 0, "protected_edited_blocks": 0, "matched_pages": 0}
    if str(ENGINE_ROOT) not in sys.path:
        sys.path.insert(0, str(ENGINE_ROOT))
    import glossary as engine_glossary
    try:
        _, _, pattern = engine_glossary.compile_entry(needle, None)
    except Exception:
        return {"matched_blocks": 0, "protected_edited_blocks": 0, "matched_pages": 0}
    matched = 0
    protected_edited = 0
    pages_hit = set()
    for page in artifact.get("pages", ()):
        for block in page.get("blocks", ()):
            if block.get("kind") in ("formula", "figure", "code") or block.get("sourceType") in ("page_number", "native_table"):
                continue
            if not pattern.search(block.get("sourceText") or ""):
                continue
            pages_hit.add(page["pageNumber"])
            if block.get("editedByUser") is True:
                protected_edited += 1
            else:
                matched += 1
    return {"matched_blocks": matched, "protected_edited_blocks": protected_edited, "matched_pages": len(pages_hit)}


def _normalized_notes_for_export(root, doc):
    try:
        ann_path = Path(root) / "annotations" / str(uuid.UUID(doc["id"])) / "original" / f"{doc['input_sha256']}.json"
        if not ann_path.is_file():
            return []
        payload = json.loads(ann_path.read_text(encoding="utf-8"))
        items = payload.get("annotations") if isinstance(payload, dict) else []
        notes = []
        for item in items or []:
            if not isinstance(item, dict) or type(item.get("page")) is not int:
                continue
            notes.append({
                "page": item["page"] + 1,
                "kind": str(item.get("kind") or "note"),
                "selectedText": str(item.get("selected_text") or ""),
                "note": str(item.get("note") or ""),
            })
        return notes
    except Exception:
        return []


def translate(request, root):
    identifier = request.get("document_id")
    events = JobEvents()
    task = None
    try:
        with library_lock(root):
            store = DocumentStore(root)
            doc = store.get(identifier)
            services = ServiceStore(root)
            service_id = request.get("service_id") or services.active_id
            profile = services.get(service_id)
            service = worker_service(profile, services.key(service_id))
            retry_ids = request.get("retryBlockIds")
            retry_pages = request.get("retryPages")
            retry_terms = request.get("retry_terms")
            append = request.get("append") is True
            previous_reading = None
            if retry_ids is not None or retry_pages is not None:
                if retry_terms is not None or append:
                    raise AppError("重试请求不能与追加或术语重译同时提交。")
                _, artifact = structured.committed_artifact(store, identifier)
                if retry_ids is not None:
                    if not isinstance(retry_ids, list) or not retry_ids or any(not isinstance(i, str) for i in retry_ids):
                        raise AppError("请选择需要重试的阅读块。")
                    available = {b["id"] for p in artifact["pages"] for b in p["blocks"]}
                    if len(retry_ids) != len(set(retry_ids)) or not set(retry_ids) <= available:
                        raise AppError("需要重试的阅读块已变化，请刷新后重试。")
                if retry_pages is not None:
                    if (not isinstance(retry_pages, list) or not 1 <= len(retry_pages) <= 50
                            or any(type(p) is not int or not 0 <= p < doc["page_count"] for p in retry_pages)
                            or len(set(retry_pages)) != len(retry_pages)):
                        raise AppError("请选择需要重解析的有效页码。")
                    if not {(p + 1) for p in retry_pages} <= set(artifact["selectedPages"]):
                        raise AppError("待重解析的页面不在当前阅读稿范围内。")
                previous_reading = doc["reading_path"]
            elif retry_terms is not None or append:
                if retry_terms is not None and (not isinstance(retry_terms, list) or not retry_terms or any(not isinstance(t, str) or not t.strip() for t in retry_terms)):
                    raise AppError("请提供需要重译的术语。")
                if append and not request.get("pages"):
                    raise AppError("追加翻译需要指定页码。")
                _, artifact = structured.committed_artifact(store, identifier)
                previous_reading = doc["reading_path"]
            retrying = retry_ids is not None or retry_pages is not None or retry_terms is not None
            # Retries reuse the draft's glossaries; appends merge any glossaries linked mid-run.
            glossaries = GlossaryStore(root, ENGINE_ROOT / "glossaries")
            requested_glossary_ids = [i for i in request.get("glossary_ids") or [] if isinstance(i, str)]
            if retrying:
                glossary_ids = doc.get("glossary_ids") or []
            elif append:
                glossary_ids = list(dict.fromkeys(requested_glossary_ids + (doc.get("glossary_ids") or [])))
            else:
                glossary_ids = requested_glossary_ids
            doc_hint_text = _extract_glossary_hint_text(doc, artifact if previous_reading else None,
                                                        request.get("pages"), retry_pages) if glossary_ids else ""
            terms_info = glossaries.compile_for_text(glossary_ids, document_text=doc_hint_text)
            terms = terms_info["text"]
            glossary_warning = terms_info.get("warning")
            events.attempt_id, directory = store.new_attempt(identifier)
            if not retrying:
                glossaries.set_last_used(glossary_ids)
        if glossary_warning:
            events.emit("stage", stage="glossary", message=glossary_warning)
        envelope = dict(protocolVersion=1, jobId=events.job_id, attemptId=events.attempt_id, action="translate", inputPath=doc["input_path"],
                        outputDirectory=str(directory), sourceLanguage=request.get("sourceLanguage", "en"),
                        targetLanguage=request.get("targetLanguage", "zh"), pages=request.get("pages"), service=service)
        if terms:
            envelope["glossary"] = terms
        if not previous_reading and "translateTables" in request:
            envelope["translateTables"] = request["translateTables"]
        if (not retrying or retry_pages is not None) and request.get("parseWorkers") is not None:
            envelope["parseWorkers"] = request["parseWorkers"]
        if previous_reading:
            # Retries and appended pages keep the draft's languages.
            envelope.update(readingPath=previous_reading,
                            sourceLanguage=artifact.get("sourceLanguage", "en"), targetLanguage=artifact.get("targetLanguage", "zh"))
            if retry_ids is not None or retry_pages is not None:
                if retry_ids is not None:
                    envelope["retryBlockIds"] = retry_ids
                if retry_pages is not None:
                    envelope["retryPages"] = sorted(retry_pages)
            elif retry_terms is not None:
                envelope.update(retryTerms=retry_terms, pages=None)
            else:
                envelope["appendPages"] = True
        task = start_task(envelope, events)
        task.join()
        with library_lock(root):
            store = DocumentStore(root)
            if task.error or task.cancelled or not task.result:
                current_doc = store.get(identifier)
                if current_doc.get("attempt_id") == events.attempt_id:
                    document = store.finish_failure(identifier, task.error, task.cancelled)
                else:
                    document = current_doc
                events.finish("error", stage="cancelled" if task.cancelled else "failed", message=document.get("last_error") or task.error or "翻译失败。", document=document)
            else:
                live_glossaries = list(store.get(identifier).get("glossary_ids") or [])
                document = store.commit_result(identifier, events.attempt_id, task.result)
                if not retrying:
                    # Merge any glossaries linked while this batch was in flight.
                    merged_glossaries = list(dict.fromkeys(glossary_ids + live_glossaries))
                    document = store.set_glossaries(identifier, merged_glossaries)
                shutil.rmtree(directory, ignore_errors=True)
                rate_limited = bool(task.result.get("rateLimitPaused"))
                message = (task.result.get("message") or "已按术语重译。") if (retry_terms is not None or rate_limited) else "部分内容未翻译，可在阅读稿中重试。" if document["status"] == "partial" else "翻译完成，结果已保存。"
                if glossary_warning and terms_info.get("dropped_user_entries", 0) > 0:
                    message = message + " " + glossary_warning
                extra_result = {}
                if rate_limited:
                    extra_result["rateLimitPaused"] = True
                if task.result.get("retryAfterSeconds") is not None:
                    extra_result["retryAfterSeconds"] = task.result["retryAfterSeconds"]
                events.finish("result", progress=1.0, message=message, document=document,
                              artifactType=task.result.get("artifactType"), readingPath=document.get("reading_path"),
                              batchPartial=task.result.get("batchPartial"), parseSeconds=task.result.get("parseSeconds"),
                              glossaryWarning=glossary_warning, **extra_result)
    except BaseException as error:
        if task and task.running:
            task.cancel()
            task.join(12)
        message = str(error) if isinstance(error, AppError) else "无法完成翻译，旧译文未被覆盖。"
        try:
            with library_lock(root):
                store = DocumentStore(root)
                doc = store.get(identifier)
                # A preflight failure must not overwrite a separate live task.
                if doc.get("attempt_id") == events.attempt_id:
                    store.finish_failure(identifier, message)
        except Exception:
            pass
        events.finish("error", message=message)


def export_reading(request, root):
    """Write the current reading draft as a translated/bilingual PDF or structured Markdown."""
    identifier = request.get("document_id")
    events = JobEvents()
    task = None
    try:
        kind = request.get("kind")
        if kind not in {"translated", "bilingual", "bilingual_side_by_side", "markdown_translated", "markdown_bilingual"}:
            raise AppError("不支持的导出类型。")
        is_markdown = kind in {"markdown_translated", "markdown_bilingual"}
        with library_lock(root):
            store = DocumentStore(root)
            doc = store.get(identifier)
            if doc["status"] in ("running", "cancelling"):
                raise AppError("请等待翻译完成或先取消翻译。")
            target = _destination(store, Path(doc["input_path"]).resolve(), request.get("destination"), ".md" if is_markdown else ".pdf")
            structured.committed_artifact(store, identifier)
            notes = _normalized_notes_for_export(root, doc) if is_markdown else None
        envelope = dict(protocolVersion=1, jobId=events.job_id, attemptId=events.attempt_id, action="export_reading",
                        inputPath=doc["input_path"], readingPath=doc["reading_path"], outputPath=str(target), kind=kind)
        if is_markdown:
            envelope["documentTitle"] = doc.get("name") or Path(doc["input_path"]).stem
            if notes:
                envelope["notes"] = notes
        task = start_task(envelope, events)
        task.join()
        result = task.result or {}
        if task.cancelled:
            events.finish("error", stage="cancelled", message="导出已取消。")
        elif task.error or not task.result:
            events.finish("error", stage="failed", message=task.error or "导出未完成，请重试。")
        elif result.get("outputPath") != str(target) or type(result.get("pageCount")) is not int:
            events.finish("error", stage="failed", message="导出结果与保存位置不一致，请重新导出。")
        else:
            events.finish("result", progress=1.0, artifactType=result.get("artifactType"), kind=kind, outputPath=str(target),
                          pageCount=result["pageCount"], message=result.get("message") or ("Markdown 已导出。" if is_markdown else "PDF 已导出。"),
                          **({"coverage": result["coverage"]} if "coverage" in result else {}))
    except BaseException as error:
        if task and task.running:
            task.cancel()
            task.join(12)
        events.finish("error", message=str(error) if isinstance(error, AppError) else "无法导出文件，请重试。")


def document_glossary(store, glossaries, request):
    """Add terms to an own glossary (or a new one for the document) and link it to the document."""
    identifier = request.get("document_id")
    doc = store.get(identifier)
    glossary_id = request.get("glossary_id") or None
    if request["action"] == "glossary_add_terms":
        terms = request.get("terms")
        if not isinstance(terms, list) or not 1 <= len(terms) <= 500 or any(not isinstance(t, dict) for t in terms):
            raise AppError("请提供要加入的术语。")
        items = [(term.get("source"), term.get("target") or "") for term in terms]
        if glossary_id is None:
            name = Path(doc["name"]).stem + " 术语"
            glossary_id = glossaries.create(name, "", doc.get("reading_source_language") or doc.get("source_language"),
                                            doc.get("reading_target_language") or doc.get("target_language"))["id"]
        glossaries.add_entries(glossary_id, items)
    elif glossaries.find(glossary_id) is None:
        raise AppError("术语表已不存在。")
    linked = list(doc.get("glossary_ids") or [])
    if glossary_id not in linked:
        store.set_glossaries(identifier, linked + [glossary_id])
    return dict(glossary_id=glossary_id)


def suggest_terms(request, root):
    """Ask the engine for candidate terms of one document; nothing is saved here."""
    identifier = request.get("document_id")
    events = JobEvents()
    task = None
    try:
        with library_lock(root):
            store = DocumentStore(root)
            doc = store.get(identifier)
            services = ServiceStore(root)
            service_id = request.get("service_id") or services.active_id
            profile = services.get(service_id)
            service = worker_service(profile, services.key(service_id))
            glossaries = GlossaryStore(root, ENGINE_ROOT / "glossaries")
            target_id = request.get("glossary_id") or None
            linked_ids = [gid for gid in (doc.get("glossary_ids") or []) if gid != target_id]
            parts = []
            if target_id:
                if target_text := glossaries.combined_text([target_id]):
                    parts.append(target_text)
            if linked_ids:
                if linked_text := glossaries.combined_text(linked_ids):
                    parts.append(linked_text)
            existing = "\n".join(parts)
        envelope = dict(protocolVersion=1, jobId=events.job_id, attemptId=events.attempt_id, action="suggest_terms", inputPath=doc["input_path"],
                        sourceLanguage=doc.get("reading_source_language") or doc.get("source_language") or "en",
                        targetLanguage=doc.get("reading_target_language") or doc.get("target_language") or "zh", service=service)
        if doc.get("reading_path"):
            envelope["readingPath"] = doc["reading_path"]
        if trimmed := _trim_glossary(existing).strip():
            envelope["glossary"] = trimmed
        if "limit" in request and request["limit"] is not None:
            limit = request["limit"]
            if type(limit) is not int or not 1 <= limit <= 200:
                raise AppError("术语数量上限无效。")
            envelope["limit"] = limit
        task = start_task(envelope, events)
        task.join()
        if task.cancelled:
            events.finish("error", stage="cancelled", message="已取消提取术语。")
        elif task.error or not task.result:
            events.finish("error", stage="failed", message=task.error or "未能提取术语，请重试。")
        else:
            events.finish("result", progress=1.0, terms=task.result.get("terms") or [], message=task.result.get("message", ""))
    except BaseException as error:
        if task and task.running:
            task.cancel()
            task.join(12)
        events.finish("error", message=str(error) if isinstance(error, AppError) else "未能提取术语，请重试。")


def checked_request(raw):
    # Decode explicitly: the wire accepts UTF-8, not json.loads' UTF-16 auto-detect.
    request = json.loads(raw.decode("utf-8"))
    if not isinstance(request, dict) or not isinstance(request.get("action"), str):
        raise AppError("请求格式无效。")
    return request


def request_identity(request):
    identifier = request.get("requestId")
    if type(request.get("protocolVersion")) is not int or request["protocolVersion"] != 1:
        raise AppError("本地会话协议版本无效。")
    if not isinstance(identifier, str) or len(identifier) != 36:
        raise AppError("本地请求标识无效。")
    try:
        uuid.UUID(identifier)
    except ValueError:
        raise AppError("本地请求标识无效。") from None
    return identifier


def serve(handshake, root):
    identifier = request_identity(handshake)
    emit(dict(ok=True, protocolVersion=1, requestId=identifier, result={"mode": "serve"}))
    while True:
        identifier = None
        try:
            # A saved glossary may be up to 100,000 escaped characters.
            raw = read_line(limit=MAX_REQUEST_BYTES, require_newline=True)
            if not raw:
                return 0
            request = checked_request(raw)
            identifier = request_identity(request)
            if data_root(request) != root:
                raise AppError("本地会话不能切换文档库。")
            if request["action"] not in LOCAL_ACTIONS:
                raise AppError("此操作不能复用文档会话。")
            emit(dict(ok=True, protocolVersion=1, requestId=identifier, result=dispatch(request, root)))
        except Exception as error:
            message = str(error) if isinstance(error, AppError) else "无法完成操作，请检查输入和本地数据目录。"
            emit(dict(ok=False, protocolVersion=1, requestId=identifier, error=message))
            # An invalid frame has no safe matching response identity. End the
            # session rather than consuming any remainder as another request.
            if identifier is None:
                return 1


def main():
    try:
        request = checked_request(read_line())
        root = data_root(request)
        if request["action"] == "serve":
            return serve(request, root)
        result = dispatch(request, root)
        if request["action"] not in STREAMING_ACTIONS:
            emit({"ok": True, "result": result})
        return 0
    except BaseException as error:
        emit({"ok": False, "error": str(error) if isinstance(error, AppError) else "无法完成操作，请检查输入和本地数据目录。"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
