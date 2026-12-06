"""Slice 11: turn an uploaded PDF, scan or image into reviewable text with provenance.

Offline and deterministic apart from the OCR engine (a local binary; no network, no
paid API). The result is *input text for the user to review*; it is never a verdict
and never evidence. Rules:

* magic bytes decide the type (filename and client MIME are labels only);
* the file is parsed in a child process with CPU/memory/time limits and, on macOS,
  a ``sandbox-exec`` profile that denies network and writes outside a scratch dir;
* encrypted, malformed, oversized, over-paged, bomb-like or unreadable input fails
  closed with a stable ``failure`` code and a visible ``reason``;
* every page keeps provenance: page number, text-layer vs OCR, OCR engine, measured
  confidence, per-line boxes (OCR) and the character range it occupies in ``text``;
* OCR text is never silently corrected; only invisible/control characters are removed
  (same policy as ``injection.sanitize_visible``) and the count is reported;
* an image upload carries a standing notice: OCR / visible text says nothing about
  whether the image is authentic or manipulated.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

import injection

VERSION = "ingest-document-1"
HERE = Path(__file__).resolve().parent
WORKER = HERE / "ingest_worker.py"
VISION_BIN = Path(os.environ.get("FACTTHREAD_OCR_VISION_BIN") or Path.home() / ".factthread" / "bin" / "ocr_vision")

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARS = 12_000  # the article-mode cap
PARSE_TIMEOUT_S = 60
OCR_TIMEOUT_S = 60
WORKER_MEMORY_BYTES = 3 * 1024**3
WORKER_CPU_S = 60

LOW_CONFIDENCE = 0.80  # mean engine confidence below this => ocr_low_confidence
LOW_LINE = 0.60
SUSPECT_RATIO = 0.08
MAX_LINE_BOXES = 400

AUTHENTICITY_NOTICE = "OCR 和可见文字检查只能读出图中的字，不能证明图片是否真实或是否被篡改。"
OCR_NOTICE = "以下文字由 OCR 识别，可能有误；核查前请对照原图逐句检查。"

REASONS = {
    "unsupported_type": "不支持这种文件。目前只接受 PDF、PNG、JPEG 和 WebP（按文件内容判断，不看扩展名）。",
    "empty_file": "文件是空的。",
    "too_large": "文件超过大小上限（10 MB）。",
    "too_many_pages": "PDF 页数超过上限（50 页）。",
    "encrypted": "PDF 已加密，无法读取。请先解除加密后再上传。",
    "malformed": "文件已损坏或格式异常，无法解析。",
    "image_too_large": "图片尺寸过大（像素超过上限），已拒绝。",
    "timeout": "解析超时，已停止。",
    "worker_failed": "解析进程异常退出，已拒绝该文件。",
    "no_text": "没有从文件中读到任何文字。",
    "ocr_unavailable": "这份文件需要 OCR，但本机没有可用的 OCR 引擎（需要 tesseract 或 macOS Vision）。",
    "ocr_failed": "OCR 没有识别出文字。",
}

_PDF_MAGIC = b"%PDF-"


# --------------------------------------------------------------------------- type

def detect_kind(data: bytes) -> str | None:
    if _PDF_MAGIC in data[:1024]:
        return "pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image"
    if data.startswith(b"\xff\xd8\xff"):
        return "image"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image"
    return None


def safe_filename(name: Any) -> str | None:
    if not isinstance(name, str):
        return None
    base = re.split(r"[\\/]", name)[-1]
    base = "".join(ch for ch in base if ch.isprintable() and ch not in '<>"|?*')[:120].strip()
    return base or None


# --------------------------------------------------------------------------- OCR engines

class OcrUnavailable(RuntimeError):
    pass


def _run(cmd: list[str], timeout: int, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout, env=env, check=False)


def tesseract_engine(languages: str | None = None) -> Callable[[str, tuple[int, int]], dict[str, Any]] | None:
    binary = shutil.which("tesseract")
    if not binary:
        return None
    langs = languages or os.environ.get("FACTTHREAD_OCR_LANGS") or "eng"

    def run(image: str, size: tuple[int, int]) -> dict[str, Any]:
        env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
        done = _run([binary, image, "stdout", "-l", langs, "--psm", "3", "tsv"], OCR_TIMEOUT_S, env)
        if done.returncode != 0:
            raise RuntimeError("tesseract failed")
        return parse_tesseract_tsv(done.stdout.decode("utf-8", "replace"), size)

    run.engine_name = "tesseract"  # type: ignore[attr-defined]
    return run


def parse_tesseract_tsv(tsv: str, size: tuple[int, int]) -> dict[str, Any]:
    """Group tesseract words into lines. Confidences are per-word and reasonably calibrated."""
    width, height = max(size[0], 1), max(size[1], 1)
    lines: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in tsv.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12 or cols[0] != "5":
            continue
        word = cols[11].strip()
        try:
            conf = float(cols[10])
            left, top, w, h = (int(cols[i]) for i in (6, 7, 8, 9))
        except ValueError:
            continue
        if not word or conf < 0:
            continue
        slot = lines.setdefault(tuple(cols[2:5]), {"words": [], "conf": [], "box": [left, top, left + w, top + h]})
        slot["words"].append(word)
        slot["conf"].append(conf / 100.0)
        box = slot["box"]
        box[0], box[1] = min(box[0], left), min(box[1], top)
        box[2], box[3] = max(box[2], left + w), max(box[3], top + h)
    out = []
    for slot in lines.values():
        l, t, r, b = slot["box"]
        out.append({
            "text": " ".join(slot["words"]),
            "confidence": sum(slot["conf"]) / len(slot["conf"]),
            "bbox": [l / width, t / height, (r - l) / width, (b - t) / height],
        })
    return {"engine": "tesseract", "confidence_reliable": True, "lines": out}


def vision_engine(languages: str | None = None) -> Callable[[str, tuple[int, int]], dict[str, Any]] | None:
    if sys.platform != "darwin" or not VISION_BIN.exists():
        return None
    langs = languages or os.environ.get("FACTTHREAD_OCR_VISION_LANGS") or "en-US,zh-Hans"

    def run(image: str, size: tuple[int, int]) -> dict[str, Any]:
        done = _run([str(VISION_BIN), image, langs], OCR_TIMEOUT_S)
        if done.returncode != 0:
            # an unsupported language list should not make OCR unusable: retry English only
            done = _run([str(VISION_BIN), image, "en-US"], OCR_TIMEOUT_S)
            if done.returncode != 0:
                raise RuntimeError("vision failed")
        payload = json.loads(done.stdout.decode("utf-8"))
        # Apple Vision reports confidence 1.0 on lines it got wrong (measured on a blurred
        # fixture: "1998" read as "1908" at 1.0), so its numbers are recorded but not trusted.
        return {"engine": "macos_vision", "confidence_reliable": False, "lines": payload.get("lines") or []}

    run.engine_name = "macos_vision"  # type: ignore[attr-defined]
    return run


def default_ocr_engine() -> Callable[[str, tuple[int, int]], dict[str, Any]] | None:
    """FACTTHREAD_OCR = auto (default) | off | tesseract | vision."""
    choice = (os.environ.get("FACTTHREAD_OCR") or "auto").strip().lower()
    if choice == "off":
        return None
    if choice == "tesseract":
        return tesseract_engine()
    if choice == "vision":
        return vision_engine()
    return tesseract_engine() or vision_engine()


def ocr_status() -> dict[str, Any]:
    engine = default_ocr_engine()
    return {"available": engine is not None, "engine": getattr(engine, "engine_name", None)}


# --------------------------------------------------------------------------- worker

def _limits() -> None:  # runs in the child between fork and exec
    for name, value in (("RLIMIT_CPU", WORKER_CPU_S), ("RLIMIT_AS", WORKER_MEMORY_BYTES), ("RLIMIT_FSIZE", 80 * 1024 * 1024)):
        try:
            resource.setrlimit(getattr(resource, name), (value, value))
        except (ValueError, OSError):
            pass
    os.setsid()


def _sandbox_prefix(workdir: Path) -> list[str]:
    """macOS sandbox-exec: no network, no file writes except the scratch dir."""
    binary = shutil.which("sandbox-exec")
    if sys.platform != "darwin" or not binary or os.environ.get("FACTTHREAD_INGEST_SANDBOX") == "off":
        return []
    scratch = str(workdir.resolve())
    profile = (
        "(version 1)(allow default)(deny network*)"
        f'(deny file-write* (require-all (require-not (subpath "{scratch}")) (require-not (literal "/dev/null"))))'
    )
    return [binary, "-p", profile]


def run_worker(mode: str, data: bytes, workdir: Path) -> dict[str, Any]:
    source = workdir / "input.bin"
    source.write_bytes(data)
    os.chmod(source, 0o600)
    cmd = _sandbox_prefix(workdir) + [sys.executable, "-I", str(WORKER), mode, str(source), str(workdir)]
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TMPDIR": str(workdir)}
    try:
        done = subprocess.run(
            cmd, capture_output=True, timeout=PARSE_TIMEOUT_S, preexec_fn=_limits, env=env, cwd=str(workdir), check=False
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "failure": "timeout"}
    if done.returncode != 0 or not done.stdout:
        return {"ok": False, "failure": "worker_failed"}
    try:
        result = json.loads(done.stdout.decode("utf-8"))
    except ValueError:
        return {"ok": False, "failure": "worker_failed"}
    return result if isinstance(result, dict) else {"ok": False, "failure": "worker_failed"}


# --------------------------------------------------------------------------- scoring

_ORDINAL_OR_NUMBER = re.compile(r"^[$€£¥]?\d[\d,.:%/-]*(st|nd|rd|th|s|x|k|m|b|kg|km|cm|mm|gb|mb|tb)?$", re.I)


def suspect_ratio(text: str) -> float:
    """Share of tokens that look like OCR damage (letters mixed with digits, replacement chars).

    A weak heuristic used only to *lower* the quality label; it cannot raise it, and it
    does not see errors that are themselves valid words or numbers.
    """
    tokens = re.findall(r"\S+", text)
    if not tokens:
        return 0.0
    bad = 0
    for token in tokens:
        core = token.strip(".,;:!?()[]\"'“”‘’")
        if "\ufffd" in token:
            bad += 1
        elif re.search(r"[a-z]", core) and re.search(r"\d", core) and not _ORDINAL_OR_NUMBER.match(core):
            bad += 1
    return bad / len(tokens)


def _ocr_page(engine: Callable, image: str, size: tuple[int, int]) -> dict[str, Any]:
    raw = engine(image, size)
    lines = []
    for line in raw.get("lines") or []:
        text = injection.sanitize_visible(str(line.get("text") or "")).strip()
        if not text:
            continue
        conf = line.get("confidence")
        lines.append({
            "text": text,
            "confidence": float(conf) if isinstance(conf, (int, float)) else None,
            "bbox": [round(float(v), 4) for v in (line.get("bbox") or [])][:4],
        })
    return {"engine": raw.get("engine") or getattr(engine, "engine_name", "ocr"),
            "confidence_reliable": bool(raw.get("confidence_reliable")), "lines": lines}


# --------------------------------------------------------------------------- main entry

def _fail(code: str, *, filename: str | None, sha: str | None = None, size: int = 0, detail: str = "") -> dict[str, Any]:
    return {
        "ok": False, "version": VERSION, "parse_status": "failed", "failure": code,
        "reason": REASONS.get(code, "无法读取这份文件。"), "detail": detail or None,
        "filename": filename, "sha256": sha, "byte_size": size,
        "text": "", "pages": [], "warnings": [],
    }


def ingest(
    data: bytes,
    filename: Any = None,
    *,
    ocr_engine: Callable[[str, tuple[int, int]], dict[str, Any]] | None | str = "default",
    max_chars: int = MAX_TEXT_CHARS,
) -> dict[str, Any]:
    name = safe_filename(filename)
    if not isinstance(data, (bytes, bytearray)) or not data:
        return _fail("empty_file", filename=name)
    data = bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    if len(data) > MAX_UPLOAD_BYTES:
        return _fail("too_large", filename=name, sha=sha, size=len(data))
    kind = detect_kind(data)
    if kind is None:
        return _fail("unsupported_type", filename=name, sha=sha, size=len(data))
    engine = default_ocr_engine() if ocr_engine == "default" else ocr_engine

    with tempfile.TemporaryDirectory(prefix="factthread-ingest-") as scratch:
        work = Path(scratch).resolve()  # sandbox-exec matches real paths (/private/var), not symlinks
        parsed = run_worker(kind, data, work)
        if not parsed.get("ok"):
            code = str(parsed.get("failure") or "malformed")
            return _fail(code, filename=name, sha=sha, size=len(data), detail=str(parsed.get("detail") or ""))
        return _assemble(parsed, kind, name, sha, len(data), engine, max_chars)


def _assemble(parsed, kind, name, sha, size, engine, max_chars) -> dict[str, Any]:
    warnings: list[str] = []
    removed_invisible = 0
    chunks: list[dict[str, Any]] = []
    ocr_pages = failed_pages = 0
    confidences: list[float] = []
    reliable = True
    engine_name = None

    for page in parsed.get("pages") or []:
        number = int(page["page"])
        record: dict[str, Any] = {"page": number, "method": "text_layer", "ocr": None, "warnings": []}
        text = str(page.get("text") or "")
        line_boxes: list[dict[str, Any]] = []
        if page.get("image"):
            if engine is None:
                record["method"], record["error"] = "unread", "ocr_unavailable"
                failed_pages += 1
                text = ""
            else:
                try:
                    size_px = tuple(page.get("image_size") or (1, 1))
                    result = _ocr_page(engine, page["image"], size_px)  # type: ignore[arg-type]
                except Exception as exc:  # noqa: BLE001
                    result = None
                    record["method"], record["error"] = "unread", f"ocr_failed: {type(exc).__name__}"
                    failed_pages += 1
                    text = ""
                if result is not None:
                    lines = result["lines"]
                    engine_name = result["engine"]
                    reliable = reliable and result["confidence_reliable"]
                    text = "\n".join(line["text"] for line in lines)
                    confs = [l["confidence"] for l in lines if l["confidence"] is not None]
                    mean = sum(confs) / len(confs) if confs else None
                    if mean is not None:
                        confidences.append(mean)
                    record["method"] = "ocr"
                    record["ocr"] = {
                        "engine": result["engine"],
                        "confidence_reliable": result["confidence_reliable"],
                        "mean_confidence": None if mean is None else round(mean, 3),
                        "min_line_confidence": None if not confs else round(min(confs), 3),
                        "line_count": len(lines),
                        "low_confidence_lines": sum(1 for c in confs if c < LOW_LINE),
                        "suspect_token_ratio": round(suspect_ratio(text), 3),
                    }
                    ocr_pages += 1
                    line_boxes = lines
                    if not text.strip():
                        record["method"], record["error"] = "unread", "ocr_found_no_text"
                        failed_pages += 1
        elif page.get("error"):
            record["error"] = str(page["error"])
            failed_pages += 1 if not text.strip() else 0
        before = len(text)
        if record["method"] == "text_layer":
            text = injection.sanitize_visible(text)
            removed_invisible += max(0, before - len(text))
        text = text.strip()
        chunks.append({"record": record, "text": text, "lines": line_boxes})

    # Assemble with offsets. Pages are separated by a blank line.
    parts: list[str] = []
    cursor = 0
    truncated_after = None
    pages_out: list[dict[str, Any]] = []
    for chunk in chunks:
        record, text = chunk["record"], chunk["text"]
        if not text:
            record.update({"char_start": None, "char_end": None, "chars": 0})
            pages_out.append(record)
            continue
        gap = 2 if parts else 0
        if cursor + gap + len(text) > max_chars:
            room = max_chars - cursor - gap
            cut = text.rfind("\n", 0, max(room, 0))
            if truncated_after is None:
                truncated_after = record["page"] - 1 if room <= 0 or cut <= 0 else record["page"]
            if room > 200 and cut > 0:
                text = text[:cut].rstrip()
                chunk["text"] = text
                chunk["lines"] = [l for l in chunk["lines"] if l["text"] in text]
            else:
                record.update({"char_start": None, "char_end": None, "chars": 0, "included": False})
                pages_out.append(record)
                continue
            partial_page = True
        else:
            partial_page = False
        start = cursor + gap
        parts.append(("\n\n" if gap else "") + text)
        record.update({"char_start": start, "char_end": start + len(text), "chars": len(text)})
        if partial_page:
            record["warnings"].append("本页只放入了前半部分（超过字数上限）。")
        if record["method"] == "ocr":
            boxes, search_from = [], 0
            for line in chunk["lines"][:MAX_LINE_BOXES]:
                at = text.find(line["text"], search_from)
                if at < 0:
                    continue
                search_from = at + len(line["text"])
                boxes.append({"char_start": start + at, "char_end": start + search_from,
                              "bbox": line["bbox"], "confidence": line["confidence"]})
            record["line_boxes"] = boxes
        cursor = start + len(text)
        pages_out.append(record)
        if partial_page:
            break
    for chunk in chunks[len(pages_out):]:
        record = chunk["record"]
        record.update({"char_start": None, "char_end": None, "chars": 0, "included": False})
        pages_out.append(record)
    text_out = "".join(parts)

    if removed_invisible:
        warnings.append(f"已移除 {removed_invisible} 个不可见/控制字符。")
    if truncated_after is not None:
        warnings.append(f"文字超过 {max_chars} 字符，只放入前面的部分；后面的页没有进入核查。")
    unread = [p["page"] for p in pages_out if p.get("error")]
    if not text_out.strip():
        code = "ocr_unavailable" if any(p.get("error") == "ocr_unavailable" for p in pages_out) else (
            "ocr_failed" if ocr_pages or any(str(p.get("error", "")).startswith("ocr") for p in pages_out) else "no_text")
        failed = _fail(code, filename=name, sha=sha, size=size)
        failed["pages"] = pages_out
        return failed
    if unread:
        warnings.append("这些页没有读出文字：" + "、".join(str(n) for n in unread) + "。")

    ocr_chars = sum(p["chars"] for p in pages_out if p["method"] == "ocr")
    suspect = suspect_ratio("\n".join(c["text"] for c in chunks if c["record"]["method"] == "ocr"))
    mean_conf = sum(confidences) / len(confidences) if confidences else None
    # An engine whose confidence cannot be trusted (macOS Vision) never earns the plain "ocr"
    # label: unverifiable confidence is treated as low, which is the fail-closed reading.
    low = ocr_pages > 0 and (
        (mean_conf is not None and mean_conf < LOW_CONFIDENCE) or suspect > SUSPECT_RATIO or ocr_chars < 40
        or not reliable
    )
    if unread:
        status = "partial"
    elif ocr_pages and low:
        status = "ocr_low_confidence"
    elif ocr_pages:
        status = "ocr"
    else:
        status = "parsed"
    review = ocr_pages > 0
    if review:
        warnings.append(OCR_NOTICE)
        if not reliable:
            warnings.append(f"OCR 引擎（{engine_name}）给出的置信度不可靠（它会对识别错的行也报高置信度），请不要据此放心。")
    notice = AUTHENTICITY_NOTICE if kind == "image" else None
    return {
        "ok": True, "version": VERSION, "parse_status": status, "failure": None, "reason": None,
        "kind": kind, "filename": name, "sha256": sha, "byte_size": size,
        "page_count": parsed.get("page_count", len(pages_out)),
        "text": text_out, "char_count": len(text_out),
        "pages": pages_out,
        "ocr": {
            "used": ocr_pages > 0, "engine": engine_name, "pages": ocr_pages,
            "mean_confidence": None if mean_conf is None else round(mean_conf, 3),
            "confidence_reliable": reliable if ocr_pages else None,
            "suspect_token_ratio": round(suspect, 3) if ocr_pages else None,
        },
        "extraction_quality": "low" if status in {"ocr_low_confidence", "partial"} else ("ocr" if ocr_pages else "text_layer"),
        "review_required": review,
        "authenticity_notice": notice,
        "truncated": truncated_after is not None,
        "truncated_after_page": truncated_after,
        "invisible_chars_removed": removed_invisible,
        "warnings": warnings,
        "injection": injection.scan(raw=text_out, visible=text_out),
    }


# --------------------------------------------------------------------------- locating

_WS = re.compile(r"\s+")


def _squash(text: str) -> tuple[str, list[int]]:
    """Whitespace-collapsed text plus a map from squashed index to original index."""
    out, index, prev = [], [], False
    for i, ch in enumerate(text):
        if ch.isspace():
            if not prev and out:
                out.append(" ")
                index.append(i)
            prev = True
        else:
            out.append(ch)
            index.append(i)
            prev = False
    return "".join(out), index


def locate(document: dict[str, Any] | None, article_text: str, ranges: list[Any]) -> dict[str, Any] | None:
    """Map candidate ``source_ranges`` (offsets in the submitted text) to document pages.

    Exact text comparison only (whitespace-collapsed). If the user edited the text so the
    quote is no longer present, say so instead of guessing a page.
    """
    if not document or not document.get("pages"):
        return None
    doc_text = str(document.get("text") or "")
    squashed, index = _squash(doc_text)
    hits: list[dict[str, Any]] = []
    unavailable = {"located": False, "reason": "原文被修改过，无法定位到文件中的页码。", "ocr": False, "pages": []}
    for pair in ranges or []:
        try:
            a, b = int(pair[0]), int(pair[1])
        except (TypeError, ValueError, IndexError):
            return unavailable
        if a < 0 or b <= a or b > len(article_text):
            return unavailable
        quote = article_text[a:b]
        if article_text == doc_text:
            start, end = a, b
        else:
            needle, _ = _squash(quote.strip())
            at = squashed.find(needle) if needle else -1
            # An edited document can contain the same passage more than once.
            # Never guess which occurrence the user intended.
            if at < 0 or squashed.find(needle, at + 1) >= 0:
                return unavailable
            start, end = index[at], index[min(at + len(needle) - 1, len(index) - 1)] + 1
        hits.append({"start": start, "end": end})
    if not hits:
        return unavailable
    pages: dict[int, dict[str, Any]] = {}
    for hit in hits:
        for page in document["pages"]:
            if page.get("char_start") is None:
                continue
            if page["char_start"] < hit["end"] and hit["start"] < page["char_end"]:
                entry = pages.setdefault(page["page"], {
                    "page": page["page"], "method": page["method"],
                    "ocr_confidence": (page.get("ocr") or {}).get("mean_confidence"),
                    "confidence_reliable": (page.get("ocr") or {}).get("confidence_reliable"),
                    "boxes": [],
                })
                for box in page.get("line_boxes") or []:
                    if box["char_start"] < hit["end"] and hit["start"] < box["char_end"]:
                        entry["boxes"].append(box["bbox"])
    ordered = [pages[k] for k in sorted(pages)]
    is_ocr = any(p["method"] == "ocr" for p in ordered)
    nums = "、".join(str(p["page"]) for p in ordered)
    kind = document.get("kind")
    label = (f"第 {nums} 页" if kind == "pdf" else "上传的图片") + ("（OCR 识别，需对照原图）" if is_ocr else "")
    return {"located": bool(ordered), "ocr": is_ocr, "pages": ordered, "label": label,
            "filename": document.get("filename"), "kind": kind}


def public_summary(document: dict[str, Any]) -> dict[str, Any]:
    keys = ("ok", "parse_status", "failure", "reason", "kind", "filename", "sha256", "byte_size", "page_count",
            "char_count", "ocr", "extraction_quality", "review_required", "authenticity_notice", "truncated",
            "truncated_after_page", "warnings", "invisible_chars_removed")
    out = {k: document.get(k) for k in keys}
    out["pages"] = [{k: v for k, v in p.items() if k != "line_boxes"} for p in document.get("pages") or []]
    return out
