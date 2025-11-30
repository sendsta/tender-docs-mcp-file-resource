# Tender Documents Handler MCP (FileResource Edition)

A FastMCP 2.0 server for parsing, analyzing, OCR-processing, and managing tender documents for Tri-Tender.

**Cloud-safe design:**  
All tools work with `FileResource` parameters only (no local file paths like `C:\Users\...` or `/home/...`).  
This makes the server compatible with FastMCP Cloud, Cursor, Claude Desktop and the Tri-Tender desktop app.

## Quick Deploy to FastMCP Cloud

1. Push this repo to GitHub.
2. Go to https://fastmcp.cloud
3. Create a new project from this repository.
4. Set entrypoint to:

`server.py:mcp`

5. Deploy.

Your server URL will look like:

`https://your-project-name.fastmcp.app/mcp`

Then add it in your MCP client (Claude / Cursor / Tri-Tender) as:

```json
{
  "mcpServers": {
    "tender-docs": {
      "url": "https://your-project-name.fastmcp.app/mcp"
    }
  }
}
```

## Key Design Rules (For Tri-Tender Integration)

- **No file paths:** Tools NEVER accept `file_path: str`.  
- **FileResource only:** Tools accept `file: FileResource` and use `file.read()` plus `file.mime_type` / `file.detect_mime_type()`.
- **Structured JSON outputs:** Tools return JSON-friendly dicts that Tri-Tender can parse and feed into orchestrators.

Main tools you will use from Tri-Tender:

- `parse_document(file)`
- `analyze_tender(file)`
- `extract_metadata(file)`
- `extract_sections(file)`
- `extract_requirements_tool(file)`
- `extract_deadlines_tool(file)`
- `extract_tables(file)`
- `search_document(file, query)`
- `get_document_structure(file)`

Prompts:

- `analyze_tender_prompt`
- `compliance_checklist_prompt`

## Local Development

```bash
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt

# Run with FastMCP CLI
fastmcp run server.py

# Or directly
python server.py
```

