
from __future__ import annotations

import io
from typing import Optional, List, Dict, Any

from fastmcp import FastMCP
from fastmcp.resources.types import FileResource

from pypdf import PdfReader
from docx import Document
from PIL import Image
import pytesseract

mcp = FastMCP("tender-docs-mcp-file-resource")


# -----------------------------
# Helpers
# -----------------------------


def _detect_mime(file: FileResource) -> str:
    mime = getattr(file, "mime_type", None)
    detect = getattr(file, "detect_mime_type", None)
    if not mime and callable(detect):
        try:
            mime = detect()
        except Exception:
            mime = None
    return mime or "application/octet-stream"


def extract_text_from_bytes(data: bytes, mime: str) -> str:
    mime_lower = mime.lower()

    # PDF
    if "pdf" in mime_lower:
        reader = PdfReader(io.BytesIO(data))
        pages = []
        for page in reader.pages:
            text = page.extract_text() or ""
            pages.append(text)
        text = "\n\n".join(pages).strip()
        if text:
            return text

    # DOCX (Office Open XML) or legacy doc
    if "wordprocessingml" in mime_lower or mime_lower.endswith("msword"):
        doc = Document(io.BytesIO(data))
        return "\n".join(p.text for p in doc.paragraphs)

    # Images → OCR
    if "image" in mime_lower:
        image = Image.open(io.BytesIO(data))
        # NOTE: This will only work fully if Tesseract is installed in the container.
        # If it is not, this will raise at CALL time (not import time),
        # which is acceptable for FastMCP Cloud.
        try:
            return pytesseract.image_to_string(image)
        except Exception:
            # graceful fallback
            return ""

    # Fallback: assume text
    try:
        return data.decode("utf-8", errors="ignore")
    except Exception:
        return ""


def basic_tender_structuring(text: str) -> Dict[str, Any]:
    """
    Very lightweight, regex-free heuristic structuring so the LLM
    can build on top of this. Keep it deterministic and simple.
    """
    lines = [ln.rstrip() for ln in text.splitlines()]
    non_empty = [ln for ln in lines if ln.strip()]

    # crude page-ish chunks
    chunks: List[str] = []
    current: List[str] = []
    for ln in non_empty:
        current.append(ln)
        if len(current) >= 40:
            chunks.append("\n".join(current))
            current = []
    if current:
        chunks.append("\n".join(current))

    # identify some obvious keywords
    lower_text = text.lower()
    flags: List[str] = []
    if "scope of work" in lower_text or "scope-of-work" in lower_text:
        flags.append("Has scope of work")
    if "evaluation criteria" in lower_text or "scoring" in lower_text:
        flags.append("Has evaluation / scoring criteria")
    if "closing date" in lower_text or "closing time" in lower_text or "submission date" in lower_text:
        flags.append("Has deadline / closing date")
    if "price" in lower_text or "pricing" in lower_text or "financial proposal" in lower_text:
        flags.append("Has pricing / financial section")
    if "mandatory" in lower_text or "pre-qualification" in lower_text:
        flags.append("Has mandatory / qualification requirements")

    return {
        "line_count": len(non_empty),
        "chunk_count": len(chunks),
        "preview_first_40_lines": "\n".join(non_empty[:40]),
        "preview_last_40_lines": "\n".join(non_empty[-40:]),
        "flags": flags,
    }


# -----------------------------
# Tools
# -----------------------------


@mcp.tool
def parse_document(file: FileResource) -> str:
    """
    Extract raw text from an uploaded tender-related document.

    The client MUST pass a file resource (uploaded file), not a local path.
    Returns a plain-text payload that is safe for direct LLM consumption.
    """
    raw = file.read()
    if isinstance(raw, str):
        data = raw.encode("utf-8", errors="ignore")
    else:
        data = raw

    mime = _detect_mime(file)
    text = extract_text_from_bytes(data, mime)

    if not text.strip():
        return (
            "ERROR: I could not extract any text from this file. "
            "This may be a scanned PDF without OCR support configured on the server."
        )

    return text


@mcp.tool
def analyze_tender(file: FileResource) -> str:
    """
    Ingest a tender document and return a structured, LLM-ready analysis prompt.

    This NEVER returns JSON – it returns a SYSTEM + CONTEXT style instruction block
    that Tri-Tender / the calling LLM can feed back into itself.
    """
    raw = file.read()
    if isinstance(raw, str):
        data = raw.encode("utf-8", errors="ignore")
    else:
        data = raw

    mime = _detect_mime(file)
    text = extract_text_from_bytes(data, mime)

    if not text.strip():
        return (
            "ERROR: I could not extract any text from this file. "
            "This may be a scanned PDF without OCR support configured on the server."
        )

    meta = basic_tender_structuring(text)

    return (
        "You are the Tri-Tender Tender Document Handler.\n"
        "\n"
        "Your job is to read the FULL tender text below and then:\n"
        "1. Identify and clearly list:\n"
        "   - Scope of Work / Terms of Reference\n"
        "   - Eligibility / mandatory requirements\n"
        "   - Evaluation and scoring criteria\n"
        "   - Submission instructions (where, when, how)\n"
        "   - Pricing / financial proposal requirements\n"
        "   - Any special conditions, risks, or red flags.\n"
        "2. Extract all critical dates and deadlines.\n"
        "3. Extract all key contacts (names, emails, phone numbers).\n"
        "4. Produce a concise high-level summary for decision-makers.\n"
        "\n"
        "You MUST preserve bullet lists and headings where possible.\n"
        "Do NOT invent content that is not present in the tender text.\n"
        "\n"
        "──────────────── METADATA (HEURISTIC) ────────────────\n"
        f"- Approximate non-empty lines: {meta['line_count']}\n"
        f"- Heuristic chunk count: {meta['chunk_count']}\n"
        f"- Detected flags: {', '.join(meta['flags']) or 'None'}\n"
        "\n"
        "Preview (first ~40 lines):\n"
        "──────────────────────────\n"
        f"{meta['preview_first_40_lines']}\n"
        "\n"
        "Preview (last ~40 lines):\n"
        "─────────────────────────\n"
        f"{meta['preview_last_40_lines']}\n"
        "\n"
        "──────────────── FULL TENDER TEXT ────────────────\n"
        f"{text}\n"
        "──────────────── END TENDER TEXT ────────────────\n"
    )


@mcp.tool
def extract_metadata(file: FileResource) -> str:
    """
    Extract lightweight, LLM-readable metadata about the uploaded document.
    Returns plain text, not JSON.
    """
    raw = file.read()
    if isinstance(raw, str):
        data = raw.encode("utf-8", errors="ignore")
    else:
        data = raw

    mime = _detect_mime(file)
    size_kb = len(data) / 1024.0

    summary_lines = [
        "Tri-Tender: Document Metadata Summary",
        "=====================================",
        f"MIME type (best-effort): {mime}",
        f"Approx. size: {size_kb:.1f} KB",
    ]

    if "pdf" in mime.lower():
        try:
            reader = PdfReader(io.BytesIO(data))
            page_count = len(reader.pages)
            summary_lines.append(f"PDF page count: {page_count}")
        except Exception:
            summary_lines.append("PDF page count: unknown (parse error)")

    summary_lines.append(
        "\nLLM instructions: Use this as high-level context only. "
        "Do NOT assume anything about pricing, scope, or compliance "
        "from this metadata alone; always read the full tender text."
    )

    return "\n".join(summary_lines)


@mcp.tool
def validate_document(file: FileResource) -> str:
    """
    Lightweight validation helper to quickly check if a document is readable.

    Returns a short human-readable string – ideal as a pre-flight check
    before doing heavier analysis.
    """
    raw = file.read()
    if isinstance(raw, str):
        data = raw.encode("utf-8", errors="ignore")
    else:
        data = raw

    mime = _detect_mime(file)
    text = extract_text_from_bytes(data, mime)

    if not text.strip():
        return (
            "INVALID: I could not extract any usable text from this document. "
            "It may be an image-only scan or an unsupported format."
        )

    snippet = text.strip().splitlines()[:10]
    preview = "\n".join(snippet)

    return (
        "VALID: I was able to extract text from this document.\n"
        f"MIME: {mime}\n"
        "\n"
        "Preview of extracted text (first ~10 lines):\n"
        "────────────────────────────────────────────\n"
        f"{preview}"
    )


# -----------------------------
# Resources
# -----------------------------


@mcp.resource("tender://config/version")
def tender_version() -> str:
    """Return current Tender Docs MCP version (for Tri-Tender)."""
    return "tender-docs-mcp-file-resource v1.0.1"


@mcp.resource("tender://config/supported-formats")
def supported_formats() -> str:
    """Human-readable list of supported document formats."""
    return (
        "Supported formats (best-effort):\n"
        "- PDF (text-based; limited support for scanned PDFs via OCR)\n"
        "- DOCX / Word\n"
        "- Plain text (TXT)\n"
        "- HTML (basic extraction)\n"
        "- Common image types (PNG, JPG, JPEG, TIFF, BMP) via OCR"
    )


# -----------------------------
# Prompts
# -----------------------------


@mcp.prompt
def analyze_tender_prompt() -> str:
    """
    Return a reusable Tri-Tender analysis workflow prompt.

    This prompt is meant to be called by the LLM, which should then
    call the analyze_tender tool with the uploaded file.
    """
    return (
        "You are the Tri-Tender TenderReader.\n"
        "\n"
        "Workflow:\n"
        "1. Call the `analyze_tender` tool with the uploaded tender file.\n"
        "2. Carefully read the returned text block (which will include the full tender).\n"
        "3. Produce a structured analysis with sections for:\n"
        "   - Opportunity overview\n"
        "   - Scope of work\n"
        "   - Eligibility & mandatory requirements\n"
        "   - Evaluation criteria & scoring\n"
        "   - Submission instructions & deadlines\n"
        "   - Pricing requirements\n"
        "   - Risks, dependencies, and red flags\n"
        "4. Keep your answer factual and ONLY based on the tender content.\n"
    )


if __name__ == "__main__":
    # For local testing:
    # fastmcp run server.py
    mcp.run()
