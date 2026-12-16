"""Text extraction for every supported source type.

Each extractor returns a list of ``Segment``s: a piece of text plus where it came
from (page number, row range). The chunker keeps that position on every chunk so
answers can cite exactly where a passage lives.
"""

from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

import httpx

EXT_KIND = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".doc": "doc",
    ".csv": "csv",
    ".tsv": "csv",
    ".md": "md",
    ".markdown": "md",
    ".txt": "txt",
    ".text": "txt",
    ".log": "txt",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".gif": "image",
    ".bmp": "image",
    ".tif": "image",
    ".tiff": "image",
    ".webp": "image",
}
SUPPORTED_EXTENSIONS = tuple(EXT_KIND)


class ExtractError(Exception):
    pass


@dataclass
class Segment:
    text: str
    page: int | None = None
    location: str = ""
    atomic: bool = False  # keep as one chunk if it fits (CSV row groups)
    # (char offset in text, "Chapter › Section") for every heading, so chunks know their section
    headings: list[tuple[int, str]] = field(default_factory=list)


@dataclass
class Extracted:
    segments: list[Segment] = field(default_factory=list)
    page_count: int = 0
    title: str = ""
    warning: str = ""


def kind_for(filename: str) -> str | None:
    return EXT_KIND.get(Path(filename).suffix.lower())


def _clean(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_bytes(data: bytes, filename: str, kind: str | None = None) -> Extracted:
    kind = kind or kind_for(filename)
    if kind is None:
        raise ExtractError(f"Unsupported file type: {Path(filename).suffix or filename}")
    fn = {
        "pdf": _pdf,
        "docx": _docx,
        "doc": _doc,
        "csv": lambda d: _csv(d, filename),
        "md": _markdown,
        "txt": _plain,
        "image": _image,
    }[kind]
    result = fn(data)
    result.segments = [s for s in result.segments if s.text.strip()]
    if not result.segments:
        raise ExtractError(result.warning or "No text could be extracted from this file")
    return result


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1", errors="replace")


def _plain(data: bytes) -> Extracted:
    return Extracted(segments=[Segment(_clean(_decode(data)))])


_MD_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t#]*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


def heading_marks(text: str, levels: dict[int, int] | None = None) -> list[tuple[int, str]]:
    """Find heading lines and return (offset, "Parent › Child") breadcrumbs.

    Markdown ``#`` headings are detected directly; ``levels`` maps line offsets of
    headings found another way (Word heading styles) to their level.
    """
    marks: list[tuple[int, str]] = []
    stack: list[tuple[int, str]] = []
    pos, fenced = 0, False
    for line in text.split("\n"):
        level, title = 0, ""
        if levels is not None:
            if pos in levels:
                level, title = levels[pos], line.strip()
        elif _FENCE.match(line):
            fenced = not fenced
        elif not fenced and (m := _MD_HEADING.match(line)):
            level, title = len(m.group(1)), m.group(2).strip()
        if level and title:
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            marks.append((pos, " › ".join(t for _, t in stack)))
        pos += len(line) + 1
    return marks


def _markdown(data: bytes) -> Extracted:
    text = _clean(_decode(data))
    return Extracted(segments=[Segment(text, headings=heading_marks(text))])


def _pdf(data: bytes) -> Extracted:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                raise ExtractError("PDF is password protected") from None
        segs = []
        for i, page in enumerate(reader.pages, start=1):
            try:
                txt = page.extract_text() or ""
            except Exception:
                txt = ""
            segs.append(Segment(_clean(txt), page=i, location=f"page {i}"))
    except PdfReadError as exc:
        raise ExtractError(f"Cannot read PDF: {exc}") from None
    title = ""
    try:
        if reader.metadata and reader.metadata.title:
            title = str(reader.metadata.title)
    except Exception:
        pass
    out = Extracted(segments=segs, page_count=len(segs), title=title)
    if not any(s.text for s in segs):
        out.warning = "This PDF has no text layer (scanned?). Convert it to images or run OCR first."
    return out


def _docx(data: bytes) -> Extracted:
    import docx

    try:
        d = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ExtractError(f"Cannot read Word document: {exc}") from None
    parts: list[tuple[str, int]] = []  # (text, heading level or 0)
    for p in d.paragraphs:
        t = re.sub(r"[ \t\u00a0]+", " ", p.text.replace("\x00", "").replace("\r", "\n")).strip()
        if not t:
            continue
        style = (p.style.name or "").lower() if p.style is not None else ""
        level = 0
        if style == "title":
            level = 1
        elif m := re.match(r"heading\s*(\d)", style):
            level = int(m.group(1))
        elif style.startswith("heading"):
            level = 1
        parts.append((t, level))
    n_paragraphs = len(parts)
    for table in d.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append((_clean(" | ".join(cells)), 0))
    lines, levels, pos, tables_at = [], {}, 0, None
    for n, (t, level) in enumerate(parts):
        if n == n_paragraphs:
            tables_at = pos
        if level and lines:  # blank line before a heading, as before
            lines.append("")
            pos += 1
        for i, line in enumerate(t.split("\n")):
            if level and i == 0:
                levels[pos] = level
            lines.append(line)
            pos += len(line) + 1
    text = "\n".join(lines)
    marks = heading_marks(text, levels)
    if tables_at is not None and marks:  # tables are listed after the body text, outside any section
        marks.append((tables_at, "Tables"))
    return Extracted(segments=[Segment(text, headings=marks)])


def _doc(data: bytes) -> Extracted:
    """Legacy Word 97-2003 via antiword (text only; no tables layout, no images)."""
    exe = shutil.which("antiword")
    if exe:
        try:
            res = subprocess.run([exe, "-w", "0", "-"], input=data, capture_output=True, timeout=60)
            if res.returncode == 0 and res.stdout.strip():
                return Extracted(segments=[Segment(_clean(res.stdout.decode("utf-8", errors="replace")))])
        except (subprocess.TimeoutExpired, OSError):
            pass
    # Fallback: pull readable runs of text out of the binary.
    text = data.decode("latin-1", errors="ignore")
    runs = re.findall(r"[\x20-\x7e\xa0-\xff\n\t]{20,}", text)
    if not runs:
        raise ExtractError("Cannot read this .doc file (antiword not available or file unsupported)")
    return Extracted(segments=[Segment(_clean("\n".join(runs)))], warning="Extracted with a basic fallback")


def _csv(data: bytes, filename: str, rows_per_segment: int = 25) -> Extracted:
    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if filename.lower().endswith(".tsv") else csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return Extracted()
    header, body = rows[0], rows[1:]
    if not body:
        return Extracted(segments=[Segment(", ".join(header), location="row 1")])
    segs = []
    for start in range(0, len(body), rows_per_segment):
        block = body[start:start + rows_per_segment]
        lines = []
        for row in block:
            pairs = [f"{h.strip() or f'col{i + 1}'}: {v.strip()}" for i, (h, v) in enumerate(zip(header, row))
                     if v.strip()]
            lines.append("; ".join(pairs))
        a, b = start + 2, start + 1 + len(block)
        segs.append(Segment("\n".join(lines), location=f"rows {a}-{b}", atomic=True))
    return Extracted(segments=segs)


IMAGE_MIME = {b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif", b"RIFF": "image/webp"}


def image_mime(data: bytes) -> str | None:
    for magic, mime in IMAGE_MIME.items():
        if data.startswith(magic):
            if mime == "image/webp" and data[8:12] != b"WEBP":
                continue
            return mime
    return None


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def _ocr(data: bytes) -> str:
    exe = shutil.which("tesseract")
    if not exe:
        raise ExtractError("OCR is not installed in this image (build with WITH_OCR=true)")
    try:
        res = subprocess.run([exe, "stdin", "stdout", "-l", "eng", "--psm", "3"], input=data,
                             capture_output=True, timeout=180)
    except subprocess.TimeoutExpired:
        raise ExtractError("OCR timed out") from None
    if res.returncode != 0:
        raise ExtractError("OCR failed: " + res.stderr.decode(errors="replace").strip()[:200])
    return _clean(res.stdout.decode("utf-8", errors="replace"))


def _image(data: bytes) -> Extracted:
    """Images: a vision-capable model transcribes and describes them (default), or Tesseract OCR."""
    from app.services import settings_store
    from app.services.llm import LLMError, describe_image

    mode = settings_store.get("image_mode")
    use_ocr = mode == "ocr" or (mode == "auto" and ocr_available())
    if use_ocr:
        text = _ocr(data)
        return Extracted(segments=[Segment(text, location="image (OCR)")],
                         warning="" if text else "No text found in this image")
    mime = image_mime(data)
    if mime is None:
        raise ExtractError("Vision models accept PNG, JPEG, GIF or WebP; convert this image or use the OCR build")
    try:
        text = _clean(describe_image(data, mime))
    except LLMError as exc:
        raise ExtractError(f"Image could not be read by the vision model: {exc}") from None
    return Extracted(segments=[Segment(text, location="image (vision)")])


# Web pages -------------------------------------------------------------------
class _HtmlText(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "aside", "template", "iframe"}
    BLOCK = {"p", "div", "section", "article", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre",
             "blockquote", "table", "ul", "ol", "main", "td", "th"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag in {"h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    p = _HtmlText()
    p.feed(html)
    text = "".join(p.parts)
    lines = [ln.strip() for ln in text.split("\n")]
    return _clean("\n".join(lines)), p.title.strip()


def fetch_url(url: str, max_bytes: int = 15_000_000) -> tuple[bytes, str, str]:
    """Download a URL. Returns (content, content_type, final_url)."""
    if not re.match(r"^https?://", url, re.I):
        raise ExtractError("URL must start with http:// or https://")
    headers = {"User-Agent": "DocRag/1.0 (+self-hosted document indexer)"}
    try:
        with httpx.Client(follow_redirects=True, timeout=25, headers=headers) as client:
            with client.stream("GET", url) as resp:
                if resp.status_code >= 400:
                    raise ExtractError(f"URL returned HTTP {resp.status_code}")
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise ExtractError("Page is too large")
                return bytes(buf), resp.headers.get("content-type", ""), str(resp.url)
    except httpx.HTTPError as exc:
        raise ExtractError(f"Cannot fetch URL: {exc.__class__.__name__}") from None


def extract_web(data: bytes, content_type: str, url: str) -> Extracted:
    ctype = content_type.split(";")[0].strip().lower()
    if ctype == "application/pdf" or url.lower().endswith(".pdf"):
        return extract_bytes(data, "page.pdf", "pdf")
    if ctype.startswith("text/plain") or ctype == "text/markdown":
        return extract_bytes(data, "page.txt", "txt")
    charset = "utf-8"
    m = re.search(r"charset=([\w-]+)", content_type, re.I)
    if m:
        charset = m.group(1)
    try:
        html = data.decode(charset, errors="replace")
    except LookupError:
        html = data.decode("utf-8", errors="replace")
    text, title = html_to_text(html)
    if not text:
        raise ExtractError("No readable text found on this page")
    return Extracted(segments=[Segment(text, location="web page")], title=title)
