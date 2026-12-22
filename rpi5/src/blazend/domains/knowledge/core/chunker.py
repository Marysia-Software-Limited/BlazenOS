"""Read documents as text and cut them into retrieval chunks (2026-12-22).

Plain text, Markdown, code, JSON(L) and YAML are read directly; PDF through
``pdftotext`` (poppler) when installed; DOCX/ODT/ODS/PPTX by stripping the XML
inside the zip (stdlib). Anything else — or anything that looks binary — is
skipped and counted by the indexer.

Chunks are packs of whole lines (~``max_chars``) with a small line overlap;
Markdown breaks preferably at headings, and each chunk carries the nearest
heading as its title, so a hit reads "docs/07-CONFIGURATION.md › Gateway".
"""

from __future__ import annotations

import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path

from blazend.domains.knowledge.core.secrets import redact

TEXT_SUFFIXES = frozenset({
    ".md", ".markdown", ".rst", ".txt", ".org", ".adoc", ".tex", ".csv", ".tsv",
    ".py", ".pyi", ".rs", ".go", ".c", ".h", ".cc", ".cpp", ".hpp", ".java", ".kt",
    ".kts", ".swift", ".m", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue",
    ".svelte", ".dart", ".rb", ".php", ".lua", ".pl", ".sh", ".bash", ".zsh",
    ".fish", ".ps1", ".sql", ".graphql", ".proto", ".html", ".htm", ".css",
    ".scss", ".xml", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".conf", ".service", ".timer", ".mount", ".nix", ".cmake", ".gradle", ".mk",
    ".dockerfile", ".tf", ".hcl", ".el", ".lisp", ".scm", ".hs", ".ml", ".ex",
    ".exs", ".erl", ".zig", ".nim", ".v", ".vhd", ".vhdl", ".sv", ".asm", ".s",
    ".srt", ".log",
})
TEXT_NAMES = frozenset({
    "Makefile", "Dockerfile", "Containerfile", "README", "LICENSE", "CHANGELOG",
    "Cargo.toml", "PKGBUILD", "Justfile", "Vagrantfile", "CMakeLists.txt",
})
ZIP_XML_SUFFIXES = frozenset({".docx", ".odt", ".ods", ".odp", ".pptx", ".xlsx"})
_MD_SUFFIXES = frozenset({".md", ".markdown", ".rst", ".org", ".adoc"})
_HEADING = re.compile(r"^(#{1,6}\s+\S|=+\s*$|-+\s*$)")
_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"[ \t]+")


@dataclass(frozen=True)
class Chunk:
    source: str
    path: str
    start: int          # first line (1-based)
    end: int            # last line (inclusive)
    title: str
    text: str           # already redacted
    private: bool


def kind_of(path: Path) -> str:
    """``text`` | ``pdf`` | ``zipxml`` | ``""`` (not indexable)."""
    suf = path.suffix.lower()
    if suf in TEXT_SUFFIXES or path.name in TEXT_NAMES:
        return "text"
    if suf == ".pdf":
        return "pdf"
    if suf in ZIP_XML_SUFFIXES:
        return "zipxml"
    return ""


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def read_document(path: Path, *, pdf_timeout_s: float = 60.0) -> str | None:
    """The document's text, or ``None`` if it can't / shouldn't be read."""
    kind = kind_of(path)
    try:
        if kind == "text":
            data = path.read_bytes()
            if _looks_binary(data):
                return None
            return data.decode("utf-8", errors="replace")
        if kind == "pdf":
            exe = shutil.which("pdftotext")
            if not exe:
                return None
            out = subprocess.run(  # noqa: S603 — fixed tool, path argument
                [exe, "-layout", "-q", str(path), "-"], capture_output=True,
                timeout=pdf_timeout_s, check=False)
            return out.stdout.decode("utf-8", errors="replace") if out.returncode == 0 else None
        if kind == "zipxml":
            parts: list[str] = []
            with zipfile.ZipFile(path) as zf:
                for name in zf.namelist():
                    if name.endswith(".xml") and (
                            name.startswith(("word/document", "content", "ppt/slides/slide",
                                             "xl/sharedStrings"))):
                        xml = zf.read(name).decode("utf-8", errors="replace")
                        xml = re.sub(r"</(w:p|text:p|text:h|a:p|si)>", "\n", xml)
                        parts.append(_TAG.sub("", xml))
            return "\n".join(parts) or None
    except (OSError, zipfile.BadZipFile, subprocess.SubprocessError, ValueError):
        return None
    return None


def chunk_text(text: str, *, path: str, source: str, private: bool,
               max_chars: int = 2400, overlap_lines: int = 3,
               label: str = "") -> list[Chunk]:
    """Cut ``text`` (redacted here) into line-aligned chunks."""
    text = redact(text.replace("\r\n", "\n"))
    lines = [_SPACES.sub(" ", ln).rstrip() for ln in text.split("\n")]
    is_md = Path(path).suffix.lower() in _MD_SUFFIXES
    out: list[Chunk] = []
    heading = ""
    i = 0
    n = len(lines)
    base = label or path
    while i < n:
        start = i
        size = 0
        cur_heading = heading
        while i < n:
            ln = lines[i]
            if is_md and ln.startswith("#"):
                if i > start and size > max_chars // 3:
                    break  # start the next chunk at this heading
                heading = ln.lstrip("#").strip()
                if i == start:
                    cur_heading = heading
            size += len(ln) + 1
            i += 1
            if size >= max_chars:
                break
        body = "\n".join(lines[start:i]).strip()
        if body:
            if len(body) > max_chars * 2:  # one giant line (minified file)
                body = body[: max_chars * 2]
            title = f"{base} › {cur_heading}" if cur_heading else base
            out.append(Chunk(source=source, path=path, start=start + 1, end=i,
                             title=title, text=body, private=private))
        if i < n:
            i = max(start + 1, i - overlap_lines)
    return out


__all__ = ["Chunk", "chunk_text", "kind_of", "read_document"]
