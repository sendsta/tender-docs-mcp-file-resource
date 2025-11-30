from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

from dateutil.parser import parse as parse_date
from fastmcp import FastMCP, tool, prompt, resource, FileResource, Context

import pdfplumber
import fitz  # PyMuPDF
import docx
from PIL import Image
import pytesseract

mcp = FastMCP("Tender Documents Handler MCP (FileResource)")

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class ParsedDocument:
    text: str
    metadata: Dict[str, Any]
    tables: List[Dict[str, Any]]
    structure: Dict[str, Any]


SUPPORTED_FORMATS = [
    "pdf",
    "docx",
    "doc",
    "txt",
    "html",
    "rtf",
    "odt",
    "png",
    "jpg",
    "jpeg",
    "tiff",
    "bmp",
]

REQUIREMENT_CATEGORIES = [
    "technical",
    "financial",
    "legal",
    "qualification",
    "timeline",
    "documentation",
    "personnel",
    "general",
]


# ---------------------------------------------------------------------------
# Core extraction helpers
# ---------------------------------------------------------------------------


def _extract_text_pdf(data: bytes) -> str:
    """Extract text from PDF bytes. Falls back to OCR if needed."""
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            pages = [page.extract_text() or "" for page in pdf.pages]
        text = "\n".join(pages).strip()
        if text:
            return text
    except Exception:
        text = ""

    # Fallback: OCR via PyMuPDF + Tesseract
    try:
        doc = fitz.open(stream=data, filetype="pdf")
        parts: List[str] = []
        for page in doc:
            pix = page.get_pixmap(dpi=200)
            img_bytes = pix.tobytes("png")
            image = Image.open(io.BytesIO(img_bytes))
            parts.append(pytesseract.image_to_string(image))
        doc.close()
        return "\n".join(parts).strip()
    except Exception:
        return text or ""


def _extract_tables_pdf(data: bytes) -> List[Dict[str, Any]]:
    tables_out: List[Dict[str, Any]] = []
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page_index, page in enumerate(pdf.pages):
                try:
                    tables = page.extract_tables()
                except Exception:
                    tables = []
                for t_idx, table in enumerate(tables or []):
                    tables_out.append(
                        {
                            "page": page_index + 1,
                            "index": t_idx,
                            "rows": table,
                        }
                    )
    except Exception:
        return []
    return tables_out


def _extract_text_docx(data: bytes) -> str:
    document = docx.Document(io.BytesIO(data))
    parts = [p.text for p in document.paragraphs if p.text]
    return "\n".join(parts).strip()


def _extract_text_image(data: bytes) -> str:
    try:
        image = Image.open(io.BytesIO(data))
        return pytesseract.image_to_string(image)
    except Exception as exc:
        return f"[OCR_ERROR] {exc}"


def _extract_text_fallback(data: bytes) -> str:
    try:
        return data.decode("utf-8", errors="ignore")
    except Exception:
        return ""


def _build_structure(text: str) -> Dict[str, Any]:
    SECTION_HEADINGS = [
        "scope of work",
        "evaluation criteria",
        "pricing schedule",
        "terms and conditions",
        "conditions of bid",
        "mandatory requirements",
        "functional requirements",
        "technical requirements",
        "returnable documents",
        "instructions to bidders",
        "submission requirements",
    ]

    lines = text.splitlines()
    sections: List[Dict[str, Any]] = []
    current_title = "Document"
    current_content: List[str] = []

    def flush_section():
        nonlocal current_title, current_content, sections
        if current_content:
            sections.append(
                {
                    "title": current_title.strip(),
                    "content": "\n".join(current_content).strip(),
                }
            )
            current_content = []

    for line in lines:
        stripped = line.strip()
        lower = stripped.lower()
        if any(
            lower.startswith(h) or lower == h or lower.startswith(h.upper())
            for h in SECTION_HEADINGS
        ):
            flush_section()
            current_title = stripped
        else:
            current_content.append(stripped)

    flush_section()

    return {"sections": sections}


def _categorize_requirement(text: str) -> str:
    lower = text.lower()
    if any(w in lower for w in ["iso", "certification", "years of experience", "similar projects"]):
        return "qualification"
    if any(w in lower for w in ["price", "pricing", "fee", "tariff", "budget"]):
        return "financial"
    if any(w in lower for w in ["law", "act", "regulation", "compliance", "legislation"]):
        return "legal"
    if any(w in lower for w in ["timeline", "deadline", "completion", "timeframe", "period"]):
        return "timeline"
    if any(w in lower for w in ["personnel", "staff", "guard", "team", "key personnel"]):
        return "personnel"
    if any(w in lower for w in ["certificate", "document", "proof", "attachments"]):
        return "documentation"
    if any(w in lower for w in ["server", "software", "hardware", "system"]):
        return "technical"
    return "general"


DATE_REGEX = re.compile(
    r"\b(\d{1,2}\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}"
    r"|\d{4}-\d{2}-\d{2}"
    r"|\d{2}/\d{2}/\d{4})\b",
    re.IGNORECASE,
)

EMAIL_REGEX = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_REGEX = re.compile(r"\b(?:\+?\d{1,3}[- ]?)?(?:\d{3}[- ]?\d{3}[- ]?\d{4}|\d{10})\b")


def _parse_file_resource(file: FileResource) -> ParsedDocument:
    """Core parser: reads bytes from FileResource and returns ParsedDocument."""
    raw = file.read()  # bytes
    mime = file.mime_type or file.detect_mime_type()
    filename = getattr(file, "name", None) or "uploaded"
    ext = os.path.splitext(filename)[1].lower().lstrip(".")

    text = ""
    tables: List[Dict[str, Any]] = []

    # PDF
    if "pdf" in (mime or "") or ext == "pdf":
        text = _extract_text_pdf(raw)
        tables = _extract_tables_pdf(raw)
    # DOC / DOCX
    elif "wordprocessingml" in (mime or "") or (mime or "").endswith("msword") or ext in ("doc", "docx"):
        text = _extract_text_docx(raw)
    # Images
    elif (mime or "").startswith("image/") or ext in ("png", "jpg", "jpeg", "tiff", "bmp"):
        text = _extract_text_image(raw)
    else:
        text = _extract_text_fallback(raw)

    metadata: Dict[str, Any] = {
        "file_name": filename,
        "mime_type": mime,
        "extension": ext,
        "size_bytes": len(raw),
        "word_count": len(text.split()) if text else 0,
        "character_count": len(text),
        "parsed_at": datetime.utcnow().isoformat() + "Z",
    }

    structure = _build_structure(text)

    return ParsedDocument(
        text=text,
        metadata=metadata,
        tables=tables,
        structure=structure,
    )


def _extract_requirements(text: str) -> List[Dict[str, Any]]:
    requirements: List[Dict[str, Any]] = []
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    pattern = re.compile(r"^(?:\d+\.|\d+\)|-|\*|\u2022)\s+(.+)")
    idx = 1
    for line in lines:
        match = pattern.match(line)
        if not match:
            continue
        desc = match.group(1).strip()

        is_mandatory = any(
            kw in desc.lower()
            for kw in ["must", "shall", "mandatory", "compulsory", "required", "no bid will be accepted"]
        )
        category = _categorize_requirement(desc)

        requirements.append(
            {
                "requirement_id": f"REQ-{idx:03d}",
                "description": desc,
                "category": category,
                "is_mandatory": is_mandatory,
            }
        )
        idx += 1

    return requirements


def _extract_deadlines(text: str) -> List[Dict[str, Any]]:
    deadlines: List[Dict[str, Any]] = []
    for line in text.splitlines():
        lower = line.lower()
        if not any(
            kw in lower
            for kw in ["closing date", "submission date", "deadline", "last day", "bid closes", "tenders close"]
        ):
            continue

        for m in DATE_REGEX.finditer(line):
            raw_date = m.group(0)
            try:
                parsed = parse_date(raw_date, dayfirst=True, fuzzy=True)
                deadlines.append(
                    {
                        "date": parsed.date().isoformat(),
                        "raw": raw_date,
                        "type": "deadline",
                        "context": line.strip(),
                    }
                )
            except Exception:
                continue

    return deadlines


def _extract_contacts(text: str) -> Dict[str, List[str]]:
    emails = sorted(set(EMAIL_REGEX.findall(text)))
    phones = sorted(set(PHONE_REGEX.findall(text)))
    return {"emails": emails, "phones": phones}


def _extract_evaluation_criteria(text: str, sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    criteria: List[Dict[str, Any]] = []
    in_eval_section = False

    for section in sections:
        if "evaluation" in section["title"].lower():
            in_eval_section = True
            for line in section["content"].splitlines():
                line = line.strip()
                if not line:
                    continue
                m = re.search(r"(\d{1,3})\s*%", line)
                score = int(m.group(1)) if m else None
                criteria.append(
                    {
                        "description": line,
                        "weight": score,
                    }
                )

    if not in_eval_section:
        for line in text.splitlines():
            if "%" not in line:
                continue
            m = re.search(r"(\d{1,3})\s*%", line)
            score = int(m.group(1)) if m else None
            criteria.append(
                {
                    "description": line.strip(),
                    "weight": score,
                }
            )

    return criteria


def _extract_compliance_items(text: str, sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for section in sections:
        if any(kw in section["title"].lower() for kw in ["compliance", "mandatory", "eligibility"]):
            for line in section["content"].splitlines():
                ln = line.strip()
                if not ln:
                    continue
                if any(kw in ln.lower() for kw in ["must", "shall", "required", "compulsory", "submit"]):
                    items.append({"description": ln})
    return items


def _search_text(text: str, query: str, max_results: int = 10) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    query_lower = query.lower()
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if query_lower in line.lower():
            start = max(0, idx - 2)
            end = min(len(lines), idx + 3)
            snippet = "\n".join(lines[start:end]).strip()
            results.append(
                {
                    "line": idx + 1,
                    "snippet": snippet,
                }
            )
            if len(results) >= max_results:
                break
    return results


# ---------------------------------------------------------------------------
# Tools (FileResource-based)
# ---------------------------------------------------------------------------


@tool
def parse_document(file: FileResource) -> Dict[str, Any]:
    """
    Parse any tender-related document from an uploaded file.

    This tool MUST be called with a FileResource, not a local file path.
    Returns a JSON-friendly dict with metadata, text preview, tables and sections count.
    """
    parsed = _parse_file_resource(file)
    return {
        "metadata": parsed.metadata,
        "text_preview": parsed.text[:2000],
        "tables_count": len(parsed.tables),
        "sections_count": len(parsed.structure.get("sections", [])),
    }


@tool
def analyze_tender(file: FileResource, ctx: Optional[Context] = None) -> Dict[str, Any]:
    """
    Comprehensive tender analysis using an uploaded file.

    - Sections
    - Requirements
    - Deadlines
    - Contacts
    - Evaluation criteria
    - Compliance items
    """
    parsed = _parse_file_resource(file)

    if ctx is not None:
        info = getattr(ctx, "info", None)
        if callable(info):
            try:
                info(f"Analyzing tender: {parsed.metadata.get('file_name')} ({parsed.metadata.get('size_bytes')} bytes)")
            except Exception:
                pass

    sections = parsed.structure.get("sections", [])
    requirements = _extract_requirements(parsed.text)
    deadlines = _extract_deadlines(parsed.text)
    contacts = _extract_contacts(parsed.text)
    evaluation_criteria = _extract_evaluation_criteria(parsed.text, sections)
    compliance_items = _extract_compliance_items(parsed.text, sections)

    summary = (
        f"This tender appears to have {len(sections)} main sections, "
        f"{len(requirements)} identified requirements, and {len(deadlines)} deadline-related dates. "
        f"There are {len(evaluation_criteria)} evaluation criteria items and "
        f"{len(compliance_items)} compliance items detected. "
        f"Contacts: {len(contacts['emails'])} emails, {len(contacts['phones'])} phone numbers."
    )

    return {
        "metadata": parsed.metadata,
        "sections": sections,
        "requirements": requirements,
        "deadlines": deadlines,
        "contacts": contacts,
        "evaluation_criteria": evaluation_criteria,
        "compliance_items": compliance_items,
        "summary": summary,
    }


@tool
def extract_metadata(file: FileResource) -> Dict[str, Any]:
    """
    Extract basic metadata about an uploaded tender document.

    Includes file name, mime type, size, word count, and parse timestamp.
    """
    parsed = _parse_file_resource(file)
    return {"metadata": parsed.metadata}


@tool
def extract_sections(file: FileResource) -> Dict[str, Any]:
    """
    Parse document structure and extract sections from an uploaded file.
    """
    parsed = _parse_file_resource(file)
    return {
        "metadata": parsed.metadata,
        "sections": parsed.structure.get("sections", []),
    }


@tool
def extract_requirements_tool(file: FileResource) -> Dict[str, Any]:
    """
    Find mandatory and optional requirements with basic categorization from an uploaded file.
    """
    parsed = _parse_file_resource(file)
    requirements = _extract_requirements(parsed.text)
    return {
        "metadata": parsed.metadata,
        "requirements": requirements,
    }


@tool
def extract_deadlines_tool(file: FileResource) -> Dict[str, Any]:
    """
    Find important dates and submission deadlines from an uploaded file.
    """
    parsed = _parse_file_resource(file)
    deadlines = _extract_deadlines(parsed.text)
    return {
        "metadata": parsed.metadata,
        "deadlines": deadlines,
    }


@tool
def perform_ocr(file: FileResource) -> Dict[str, Any]:
    """
    Perform OCR on a scanned document or image file.

    For images: uses Tesseract via pytesseract.
    For PDFs: rasterizes pages via PyMuPDF and runs OCR.
    """
    raw = file.read()
    mime = file.mime_type or file.detect_mime_type()
    filename = getattr(file, "name", None) or "uploaded"
    ext = os.path.splitext(filename)[1].lower().lstrip(".")

    try:
        if "pdf" in (mime or "") or ext == "pdf":
            text = _extract_text_pdf(raw)
        else:
            text = _extract_text_image(raw)
    except Exception as exc:
        text = f"[OCR_ERROR] {exc}"

    return {
        "file_name": filename,
        "mime_type": mime,
        "text_preview": text[:2000],
    }


@tool
def search_document(file: FileResource, query: str, max_results: int = 10) -> Dict[str, Any]:
    """
    Search for text patterns within an uploaded tender document.
    """
    parsed = _parse_file_resource(file)
    results = _search_text(parsed.text, query=query, max_results=max_results)
    return {
        "metadata": parsed.metadata,
        "query": query,
        "results": results,
    }


@tool
def get_document_structure(file: FileResource) -> Dict[str, Any]:
    """
    Get a simple table of contents and section hierarchy from an uploaded file.
    """
    parsed = _parse_file_resource(file)
    return {
        "metadata": parsed.metadata,
        "structure": parsed.structure,
    }


@tool
def extract_tables(file: FileResource) -> Dict[str, Any]:
    """
    Extract tables from a PDF tender document.

    Returns raw table rows per page/index.
    """
    raw = file.read()
    mime = file.mime_type or file.detect_mime_type()
    filename = getattr(file, "name", None) or "uploaded"
    ext = os.path.splitext(filename)[1].lower().lstrip(".")

    if "pdf" not in (mime or "") and ext != "pdf":
        return {
            "file_name": filename,
            "mime_type": mime,
            "tables": [],
            "warning": "Table extraction is currently only implemented for PDFs.",
        }

    tables = _extract_tables_pdf(raw)
    return {
        "file_name": filename,
        "mime_type": mime,
        "tables": tables,
    }


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------


@resource("tender://config/version")
def config_version() -> str:
    """Current server version."""
    return "1.0.0-file-resource"


@resource("tender://config/supported-formats")
def config_supported_formats() -> Dict[str, Any]:
    """List of supported document formats."""
    return {"formats": SUPPORTED_FORMATS}


@resource("tender://config/requirement-categories")
def config_requirement_categories() -> Dict[str, Any]:
    """Requirement classification categories."""
    return {"categories": REQUIREMENT_CATEGORIES}


# ---------------------------------------------------------------------------
# Prompts (LLM-ready workflows)
# ---------------------------------------------------------------------------


@prompt
def analyze_tender_prompt() -> str:
    """
    Structured workflow prompt for analyzing a tender with this MCP.

    NOTE: The client must call the `analyze_tender` tool with a FileResource.
    """
    return """You are the Tri-Tender Tender Analysis Agent.

You have access to the following MCP tools on the "tender-docs" server:
- parse_document(file)
- analyze_tender(file)
- extract_metadata(file)
- extract_tables(file)
- extract_requirements_tool(file)
- extract_sections(file)
- extract_deadlines_tool(file)
- search_document(file, query)
- get_document_structure(file)

Workflow when the user uploads a tender document:

1. Call `parse_document` with the uploaded file to get metadata and a quick preview.
2. Call `analyze_tender` with the SAME file to get a full structured analysis:
   - sections
   - requirements
   - deadlines
   - evaluation_criteria
   - compliance_items
   - summary

3. Read the returned JSON and generate an executive summary for a South African tender environment:
   - Purpose and scope
   - Key mandatory requirements
   - Important deadlines
   - Evaluation criteria and scoring
   - Compliance risks or red flags
   - Suggested next steps for preparing a response

4. If anything is unclear, suggest which sections of the tender should be reviewed manually.

IMPORTANT:
- Never assume you have access to 'C:\\Users\\...' or '/home/...' paths.
- Always work only with the FileResource passed into the tool.
"""


@prompt
def compliance_checklist_prompt() -> str:
    """
    Workflow prompt to generate a compliance checklist from a tender.
    """
    return """You are Tri-Tender's Compliance Checklist Agent.

You have tools:
- analyze_tender(file)
- extract_requirements_tool(file)
- extract_deadlines_tool(file)
- get_document_structure(file)

Workflow (when the user uploads a tender file):

1. Call `analyze_tender` with the uploaded file to get a structured analysis.

2. From the tool output, identify ALL items that require the bidder to:
   - Submit a document
   - Prove a qualification
   - Confirm compliance with legislation
   - Meet a deadline
   - Provide pricing or commercial information

3. Build a compliance checklist with the following fields for each item:
   - item_id
   - description
   - category (legal / technical / financial / documentation / qualification / timeline / personnel / general)
   - is_mandatory (true/false)
   - section_reference (if available from the structure)
   - due_date (if linked to a deadline)
   - status (default to "Not started")

4. Present the checklist as a clear, numbered list that Tri-Tender can convert to a table or task list.

Always remember:
- You never see local file paths.
- You only work with the analysis results returned by the MCP tools.
"""


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    mcp.run()
