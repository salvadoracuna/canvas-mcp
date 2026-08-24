import io
import os
import re
import contextvars
from datetime import datetime, timezone, timedelta
from typing import Any

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

# Load .env from this file's own directory, regardless of the launcher's CWD
# (Claude Desktop starts the server with an unpredictable working directory).
# override=True because Claude Desktop injects its own stored copy of
# CANVAS_API_TOKEN into the environment; that copy goes stale on every token
# rotation, so .env -- the file we actually edit -- has to win.
load_dotenv(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"), override=True
)

# Canvas accounts: name -> (base_url, api_token). Credentials come from env/.env.
ACCOUNTS: dict[str, tuple[str, str]] = {
    "uchile": (
        os.getenv("CANVAS_URL", "https://canvas.fen.uchile.cl"),
        os.getenv("CANVAS_API_TOKEN", ""),
    ),
    "udd": (
        os.getenv("CANVAS_UDD_URL", "https://udd.instructure.com"),
        os.getenv("CANVAS_UDD_TOKEN", ""),
    ),
}

# The token for the account selected by the current tool call. A ContextVar keeps
# concurrent calls to different accounts isolated without threading it everywhere.
_token_var: contextvars.ContextVar[str] = contextvars.ContextVar("canvas_token", default="")

mcp = FastMCP(
    "canvas-mcp",
    instructions=(
        "Cada herramienta acepta el parametro 'account': 'uchile' (Universidad de "
        "Chile, FEN) o 'udd' (Universidad del Desarrollo). Por defecto es 'uchile'. "
        "Elegi el account segun la cuenta que pida el usuario."
    ),
)


def _set_account(account: str) -> str | None:
    """Select the Canvas account for this call. Returns its base URL, or None if
    the account is unknown or has no configured token."""
    acct = ACCOUNTS.get(account)
    if acct is None:
        return None
    base_url, token = acct
    _token_var.set(token)
    return base_url if token else None


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_token_var.get()}"}


async def _paginate(client: httpx.AsyncClient, url: str, params: dict | None = None) -> list[dict]:
    """Fetch all pages from a Canvas paginated endpoint.

    Canvas occasionally emits a broken 'next' link that points back to a page
    already fetched (notably the course files endpoint), which would loop
    forever. We stop as soon as a page repeats and dedupe results by id.
    """
    results: list[dict] = []
    seen_urls: set[str] = set()
    next_url: str | None = url
    req_params = dict(params or {})
    req_params.setdefault("per_page", 100)

    while next_url and next_url not in seen_urls:
        seen_urls.add(next_url)
        # Pass None (not {}) once params are encoded in next_url: an empty params
        # dict would override and strip the URL's existing query string.
        response = await client.get(next_url, headers=_headers(), params=req_params or None)
        response.raise_for_status()
        results.extend(response.json())
        next_url = _parse_next_link(response.headers.get("Link", ""))
        req_params = {}  # params are already encoded in next_url

    # Broken cursors can return overlapping pages; dedupe by id, keep order.
    seen_ids: set[Any] = set()
    deduped: list[dict] = []
    for item in results:
        if isinstance(item, dict) and "id" in item:
            if item["id"] in seen_ids:
                continue
            seen_ids.add(item["id"])
        deduped.append(item)
    return deduped


def _parse_next_link(link_header: str) -> str | None:
    """Extract the 'next' URL from a Canvas Link header."""
    for part in link_header.split(","):
        segments = [s.strip() for s in part.split(";")]
        if len(segments) == 2 and segments[1] == 'rel="next"':
            return segments[0].strip("<>")
    return None


def _fmt_date(iso: str | None) -> str:
    if not iso:
        return "No due date"
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return iso


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text).strip()


_ocr_engine = None


def _get_ocr_engine():
    """Lazily build and cache the OCR engine (loads ONNX models once)."""
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr_engine = RapidOCR()
    return _ocr_engine


def _ocr_pdf(content_bytes: bytes, filename: str) -> str:
    """OCR a scanned/image-only PDF by rasterizing each page and reading the text."""
    try:
        import numpy as np
        import pymupdf
    except Exception as e:  # pragma: no cover - import guard
        return f"Could not read '{filename}' (no text layer) and OCR support is unavailable: {e}"

    try:
        doc = pymupdf.open(stream=content_bytes, filetype="pdf")
    except Exception as e:
        return f"Error opening PDF '{filename}' for OCR: {e}"

    engine = _get_ocr_engine()
    pages_text: list[str] = []
    for i, page in enumerate(doc, 1):
        pix = page.get_pixmap(dpi=200)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        if pix.n == 4:  # drop alpha
            img = img[:, :, :3]
        result, _ = engine(img)
        if result:
            page_text = "\n".join(line[1] for line in result).strip()
            if page_text:
                pages_text.append(f"--- Page {i} (OCR) ---\n{page_text}")

    if not pages_text:
        return f"Could not extract text from '{filename}' even with OCR. The document may be blank or very low quality."
    return f"# {filename} (OCR)\n\n" + "\n\n".join(pages_text)


def _extract_pdf(content_bytes: bytes, filename: str) -> str:
    """Extract a PDF's text layer; fall back to OCR if there is none (scanned PDFs)."""
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(content_bytes))
        pages_text = []
        for i, page in enumerate(reader.pages, 1):
            text = page.extract_text() or ""
            if text.strip():
                pages_text.append(f"--- Page {i} ---\n{text.strip()}")
        if pages_text:
            return f"# {filename}\n\n" + "\n\n".join(pages_text)
    except Exception:
        pass  # corrupt/unsupported text layer → try OCR
    return _ocr_pdf(content_bytes, filename)


def _extract_docx(content_bytes: bytes, filename: str) -> str:
    from docx import Document
    try:
        doc = Document(io.BytesIO(content_bytes))
    except Exception as e:
        return f"Error parsing Word file '{filename}': {e}"

    parts: list[str] = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    if not parts:
        return f"No readable text found in '{filename}'."
    return f"# {filename}\n\n" + "\n\n".join(parts)


def _extract_pptx(content_bytes: bytes, filename: str) -> str:
    from pptx import Presentation
    try:
        prs = Presentation(io.BytesIO(content_bytes))
    except Exception as e:
        return f"Error parsing PowerPoint file '{filename}': {e}"

    slides_text: list[str] = []
    for i, slide in enumerate(prs.slides, 1):
        texts: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                texts.append(shape.text_frame.text.strip())
            if shape.has_table:
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells]
                    if any(cells):
                        texts.append(" | ".join(cells))
        if texts:
            slides_text.append(f"--- Slide {i} ---\n" + "\n".join(texts))
    if not slides_text:
        return f"No readable text found in '{filename}'."
    return f"# {filename}\n\n" + "\n\n".join(slides_text)


def _extract_xlsx(content_bytes: bytes, filename: str) -> str:
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(content_bytes), read_only=True, data_only=True)
    except Exception as e:
        return f"Error parsing Excel file '{filename}': {e}"

    parts: list[str] = []
    for ws in wb.worksheets:
        parts.append(f"## Sheet: {ws.title}")
        for row in ws.iter_rows(values_only=True):
            cells = ["" if v is None else str(v) for v in row]
            if any(c.strip() for c in cells):
                parts.append(" | ".join(cells))
    wb.close()
    return f"# {filename}\n\n" + "\n".join(parts)


def _extract_file_text(content_bytes: bytes, filename: str, mime: str) -> str:
    """Turn raw file bytes into readable text, dispatching on type. No network."""
    name = filename.lower()
    mime = mime or ""

    if "pdf" in mime or name.endswith(".pdf"):
        return _extract_pdf(content_bytes, filename)
    if "wordprocessingml" in mime or name.endswith(".docx"):
        return _extract_docx(content_bytes, filename)
    if "presentationml" in mime or name.endswith(".pptx"):
        return _extract_pptx(content_bytes, filename)
    if "spreadsheetml" in mime or name.endswith(".xlsx"):
        return _extract_xlsx(content_bytes, filename)
    if mime.startswith("text/") or name.endswith((".txt", ".md", ".csv", ".html", ".htm")):
        text = content_bytes.decode("utf-8", errors="replace")
        if "html" in mime or name.endswith((".html", ".htm")):
            text = _strip_html(text)
        return f"# {filename}\n\n{text}"

    size_kb = len(content_bytes) // 1024
    return f"File '{filename}' is a binary file ({mime}, {size_kb} KB) and cannot be displayed as text."


@mcp.tool()
async def get_courses(account: str = "uchile") -> str:
    """List all active enrolled courses from Canvas LMS."""
    base = _set_account(account)
    if base is None:
        return f"Error: cuenta '{account}' no configurada. Usa account='uchile' o account='udd'."

    url = f"{base}/api/v1/courses"
    params = {"enrollment_state": "active", "include[]": "term"}

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            courses = await _paginate(client, url, params)
    except httpx.HTTPStatusError as e:
        return f"Canvas API error {e.response.status_code}: {e.response.text}"
    except httpx.RequestError as e:
        return f"Network error connecting to Canvas: {e}"

    if not courses:
        return "No active enrolled courses found."

    lines = ["# Active Courses\n"]
    for c in courses:
        term = c.get("term", {}).get("name", "Unknown term") if c.get("term") else "Unknown term"
        lines.append(f"- **{c.get('name', 'Unnamed')}** (ID: {c['id']})")
        lines.append(f"  - Course code: {c.get('course_code', 'N/A')}")
        lines.append(f"  - Term: {term}")
        lines.append(f"  - Workflow state: {c.get('workflow_state', 'N/A')}")
    return "\n".join(lines)


@mcp.tool()
async def get_assignments(days_ahead: int = 30, account: str = "uchile") -> str:
    """
    List upcoming assignments across all active enrolled courses, sorted by due date.

    Args:
        days_ahead: Number of days ahead to look for assignments (default: 30).
    """
    base = _set_account(account)
    if base is None:
        return f"Error: cuenta '{account}' no configurada. Usa account='uchile' o account='udd'."

    now = datetime.now(timezone.utc)
    cutoff = now + timedelta(days=days_ahead)

    courses_url = f"{base}/api/v1/courses"
    courses_params = {"enrollment_state": "active"}

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            courses = await _paginate(client, courses_url, courses_params)

            all_assignments: list[dict[str, Any]] = []
            for course in courses:
                cid = course["id"]
                cname = course.get("name", f"Course {cid}")
                try:
                    assignments = await _paginate(
                        client,
                        f"{base}/api/v1/courses/{cid}/assignments",
                        {"bucket": "upcoming", "order_by": "due_at", "per_page": 50},
                    )
                    for a in assignments:
                        due_at = a.get("due_at")
                        if due_at:
                            try:
                                due_dt = datetime.fromisoformat(due_at.replace("Z", "+00:00"))
                            except ValueError:
                                continue
                            if now <= due_dt <= cutoff:
                                all_assignments.append({
                                    "course": cname,
                                    "name": a.get("name", "Unnamed"),
                                    "due_at": due_dt,
                                    "due_str": _fmt_date(due_at),
                                    "points": a.get("points_possible"),
                                    "url": a.get("html_url", ""),
                                    "submission_types": a.get("submission_types", []),
                                })
                        else:
                            all_assignments.append({
                                "course": cname,
                                "name": a.get("name", "Unnamed"),
                                "due_at": datetime.max.replace(tzinfo=timezone.utc),
                                "due_str": "No due date",
                                "points": a.get("points_possible"),
                                "url": a.get("html_url", ""),
                                "submission_types": a.get("submission_types", []),
                            })
                except httpx.HTTPStatusError:
                    # Skip courses where assignments can't be fetched
                    continue

    except httpx.HTTPStatusError as e:
        return f"Canvas API error {e.response.status_code}: {e.response.text}"
    except httpx.RequestError as e:
        return f"Network error connecting to Canvas: {e}"

    if not all_assignments:
        return f"No upcoming assignments found in the next {days_ahead} days."

    all_assignments.sort(key=lambda a: a["due_at"])

    lines = [f"# Upcoming Assignments (next {days_ahead} days)\n"]
    for a in all_assignments:
        pts = f"{a['points']} pts" if a["points"] is not None else "ungraded"
        types = ", ".join(a["submission_types"]) if a["submission_types"] else "N/A"
        lines.append(f"## {a['name']}")
        lines.append(f"- **Course:** {a['course']}")
        lines.append(f"- **Due:** {a['due_str']}")
        lines.append(f"- **Points:** {pts}")
        lines.append(f"- **Submission type:** {types}")
        if a["url"]:
            lines.append(f"- **Link:** {a['url']}")
        lines.append("")
    return "\n".join(lines)


@mcp.tool()
async def get_announcements(account: str = "uchile") -> str:
    """List recent announcements for all active enrolled courses."""
    base = _set_account(account)
    if base is None:
        return f"Error: cuenta '{account}' no configurada. Usa account='uchile' o account='udd'."

    courses_url = f"{base}/api/v1/courses"
    courses_params = {"enrollment_state": "active"}

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            courses = await _paginate(client, courses_url, courses_params)

            all_announcements: list[dict[str, Any]] = []
            for course in courses:
                cid = course["id"]
                cname = course.get("name", f"Course {cid}")
                try:
                    announcements = await _paginate(
                        client,
                        f"{base}/api/v1/courses/{cid}/discussion_topics",
                        {"only_announcements": True, "per_page": 10, "order_by": "recent_activity"},
                    )
                    for ann in announcements[:5]:  # cap to 5 per course
                        all_announcements.append({
                            "course": cname,
                            "title": ann.get("title", "No title"),
                            "posted_at": _fmt_date(ann.get("posted_at")),
                            "posted_at_raw": ann.get("posted_at") or "",
                            "author": ann.get("author", {}).get("display_name", "Unknown"),
                            "message": ann.get("message") or "",
                            "url": ann.get("html_url", ""),
                        })
                except httpx.HTTPStatusError:
                    continue

    except httpx.HTTPStatusError as e:
        return f"Canvas API error {e.response.status_code}: {e.response.text}"
    except httpx.RequestError as e:
        return f"Network error connecting to Canvas: {e}"

    if not all_announcements:
        return "No recent announcements found."

    all_announcements.sort(key=lambda a: a["posted_at_raw"], reverse=True)

    lines = ["# Recent Announcements\n"]
    for ann in all_announcements:
        lines.append(f"## {ann['title']}")
        lines.append(f"- **Course:** {ann['course']}")
        lines.append(f"- **Posted:** {ann['posted_at']} by {ann['author']}")
        if ann["message"]:
            clean = _strip_html(ann["message"])
            if clean:
                preview = clean[:200] + ("..." if len(clean) > 200 else "")
                lines.append(f"- **Preview:** {preview}")
        if ann["url"]:
            lines.append(f"- **Link:** {ann['url']}")
        lines.append("")
    return "\n".join(lines)


@mcp.tool()
async def get_course_files(course_id: int, folder_path: str = "", account: str = "uchile") -> str:
    """
    List files in a Canvas course, optionally scoped to a folder path.

    Args:
        course_id: The numeric Canvas course ID (get it from get_courses).
        folder_path: Subfolder path to list (e.g. "lecture slides"). Leave empty for root.
    """
    base = _set_account(account)
    if base is None:
        return f"Error: cuenta '{account}' no configurada. Usa account='uchile' o account='udd'."

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            if folder_path:
                # Resolve the folder by path
                folder_resp = await client.get(
                    f"{base}/api/v1/courses/{course_id}/folders/by_path/{folder_path}",
                    headers=_headers(),
                )
                folder_resp.raise_for_status()
                folders_data = folder_resp.json()
                # by_path returns a list; last element is the target folder
                if not folders_data:
                    return f"Folder '{folder_path}' not found in course {course_id}."
                target_folder = folders_data[-1]
                folder_id = target_folder["id"]
                files = await _paginate(
                    client,
                    f"{base}/api/v1/folders/{folder_id}/files",
                    {"include[]": "usage_rights"},
                )
                sub_folders = await _paginate(
                    client, f"{base}/api/v1/folders/{folder_id}/folders"
                )
            else:
                # List root folders and files
                files = await _paginate(
                    client,
                    f"{base}/api/v1/courses/{course_id}/files",
                    {"include[]": "usage_rights"},
                )
                sub_folders = await _paginate(
                    client, f"{base}/api/v1/courses/{course_id}/folders",
                    {"per_page": 50},
                )
                # Only top-level folders (no parent or parent is course root)
                sub_folders = [f for f in sub_folders if f.get("parent_folder_id") is None
                               or f.get("full_name", "").count("/") == 1]

    except httpx.HTTPStatusError as e:
        return f"Canvas API error {e.response.status_code}: {e.response.text}"
    except httpx.RequestError as e:
        return f"Network error connecting to Canvas: {e}"

    location = f"/{folder_path}" if folder_path else "/ (root)"
    lines = [f"# Course {course_id} Files — {location}\n"]

    if sub_folders:
        lines.append("## Folders")
        for f in sorted(sub_folders, key=lambda x: x.get("name", "")):
            lines.append(f"- [folder] **{f['name']}/** (ID: {f['id']}, {f.get('files_count', '?')} files)")
        lines.append("")

    if not files:
        lines.append("_No files in this location._")
    else:
        lines.append(f"## Files ({len(files)} total)")
        for f in sorted(files, key=lambda x: x.get("display_name", "")):
            size_kb = f.get("size", 0) // 1024
            updated = _fmt_date(f.get("updated_at"))
            lines.append(f"- **{f.get('display_name', f.get('filename', 'unnamed'))}**")
            lines.append(f"  - Size: {size_kb} KB | Updated: {updated}")
            if f.get("url"):
                lines.append(f"  - URL: {f['url']}")

    return "\n".join(lines)


@mcp.tool()
async def get_course_modules(course_id: int, account: str = "uchile") -> str:
    """
    List all modules and their items for a course.

    Args:
        course_id: The numeric Canvas course ID (get it from get_courses).
    """
    base = _set_account(account)
    if base is None:
        return f"Error: cuenta '{account}' no configurada. Usa account='uchile' o account='udd'."

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            modules = await _paginate(
                client,
                f"{base}/api/v1/courses/{course_id}/modules",
                {"include[]": "items"},
            )
    except httpx.HTTPStatusError as e:
        return f"Canvas API error {e.response.status_code}: {e.response.text}"
    except httpx.RequestError as e:
        return f"Network error connecting to Canvas: {e}"

    if not modules:
        return f"No modules found for course {course_id}."

    lines = [f"# Modules — Course {course_id}\n"]
    for mod in modules:
        state = mod.get("workflow_state", "active")
        items_count = mod.get("items_count", 0)
        lines.append(f"## {mod.get('name', 'Unnamed module')} (ID: {mod['id']})")
        lines.append(f"- State: {state} | Items: {items_count}")
        if mod.get("unlock_at"):
            lines.append(f"- Unlocks: {_fmt_date(mod['unlock_at'])}")
        items = mod.get("items", [])
        for item in items:
            indent = "  "
            itype = item.get("type", "")
            title = item.get("title", "Untitled")
            url = item.get("html_url") or item.get("url", "")
            completion = item.get("completion_requirement", {})
            req = f" ✓ [{completion.get('type', '')}]" if completion else ""
            lines.append(f"{indent}- [{itype}] **{title}**{req}")
            if url:
                lines.append(f"{indent}  Link: {url}")
        lines.append("")

    return "\n".join(lines)


@mcp.tool()
async def get_course_people(course_id: int, role: str = "", account: str = "uchile") -> str:
    """
    List people enrolled in a course, optionally filtered by role.

    Args:
        course_id: The numeric Canvas course ID (get it from get_courses).
        role: Filter by enrollment role. One of: StudentEnrollment, TeacherEnrollment,
              TaEnrollment, ObserverEnrollment, DesignerEnrollment. Leave empty for all.
    """
    base = _set_account(account)
    if base is None:
        return f"Error: cuenta '{account}' no configurada. Usa account='uchile' o account='udd'."

    params: dict[str, Any] = {"include[]": ["email", "enrollments"], "per_page": 50}
    if role:
        params["enrollment_type[]"] = role

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            users = await _paginate(
                client, f"{base}/api/v1/courses/{course_id}/users", params
            )
    except httpx.HTTPStatusError as e:
        return f"Canvas API error {e.response.status_code}: {e.response.text}"
    except httpx.RequestError as e:
        return f"Network error connecting to Canvas: {e}"

    if not users:
        return f"No people found for course {course_id}" + (f" with role '{role}'." if role else ".")

    # Group by role
    by_role: dict[str, list[dict]] = {}
    for user in users:
        enrollments = user.get("enrollments", [{}])
        user_role = enrollments[0].get("type", "Unknown") if enrollments else "Unknown"
        by_role.setdefault(user_role, []).append(user)

    role_label = f" ({role})" if role else ""
    lines = [f"# People — Course {course_id}{role_label}\n"]
    role_order = ["TeacherEnrollment", "TaEnrollment", "DesignerEnrollment",
                  "StudentEnrollment", "ObserverEnrollment", "Unknown"]

    for r in role_order:
        group = by_role.get(r)
        if not group:
            continue
        label = r.replace("Enrollment", "")
        lines.append(f"## {label}s ({len(group)})")
        for u in sorted(group, key=lambda x: x.get("sortable_name", "")):
            name = u.get("name", "Unknown")
            email = u.get("email", "")
            email_str = f" — {email}" if email else ""
            lines.append(f"- **{name}**{email_str} (ID: {u['id']})")
        lines.append("")

    return "\n".join(lines)


@mcp.tool()
async def get_course_grades(course_id: int, account: str = "uchile") -> str:
    """
    Show the current user's grades for all assignments in a course.

    Args:
        course_id: The numeric Canvas course ID (get it from get_courses).
    """
    base = _set_account(account)
    if base is None:
        return f"Error: cuenta '{account}' no configurada. Usa account='uchile' o account='udd'."

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            # Get current user's submissions with grades
            submissions = await _paginate(
                client,
                f"{base}/api/v1/courses/{course_id}/students/submissions",
                {
                    "student_ids[]": "self",
                    "include[]": ["assignment", "submission_comments"],
                    "per_page": 50,
                },
            )
            # Also fetch enrollment to get overall grade
            enrollments = await _paginate(
                client,
                f"{base}/api/v1/courses/{course_id}/enrollments",
                {"type[]": "StudentEnrollment", "user_id": "self"},
            )
    except httpx.HTTPStatusError as e:
        return f"Canvas API error {e.response.status_code}: {e.response.text}"
    except httpx.RequestError as e:
        return f"Network error connecting to Canvas: {e}"

    lines = [f"# Grades — Course {course_id}\n"]

    # Overall grade from enrollment
    if enrollments:
        grades = enrollments[0].get("grades", {})
        current = grades.get("current_grade") or grades.get("current_score")
        final = grades.get("final_grade") or grades.get("final_score")
        lines.append(f"**Overall grade:** {current or 'N/A'}  |  **Final:** {final or 'N/A'}\n")

    if not submissions:
        lines.append("_No graded submissions found._")
        return "\n".join(lines)

    # Sort by assignment due date
    def _due(s: dict) -> str:
        return (s.get("assignment") or {}).get("due_at") or ""

    submissions.sort(key=_due)

    lines.append("## Submissions\n")
    for sub in submissions:
        assignment = sub.get("assignment") or {}
        aname = assignment.get("name", f"Assignment {sub.get('assignment_id')}")
        pts_possible = assignment.get("points_possible")
        score = sub.get("score")
        grade = sub.get("grade")
        due = _fmt_date(assignment.get("due_at"))
        submitted_at = _fmt_date(sub.get("submitted_at"))
        status = sub.get("workflow_state", "unsubmitted")

        score_str = f"{score}/{pts_possible}" if score is not None and pts_possible else (grade or "—")
        lines.append(f"### {aname}")
        lines.append(f"- **Score:** {score_str}  |  **Status:** {status}")
        lines.append(f"- **Due:** {due}  |  **Submitted:** {submitted_at}")

        comments = sub.get("submission_comments", [])
        if comments:
            lines.append(f"- **Comments ({len(comments)}):**")
            for c in comments[-2:]:  # show last 2 comments
                author = c.get("author", {}).get("display_name", "Unknown")
                lines.append(f"  - {author}: {_strip_html(c.get('comment', ''))[:150]}")
        lines.append("")

    return "\n".join(lines)


@mcp.tool()
async def get_course_discussions(course_id: int, account: str = "uchile") -> str:
    """
    List discussion topics (not announcements) for a course.

    Args:
        course_id: The numeric Canvas course ID (get it from get_courses).
    """
    base = _set_account(account)
    if base is None:
        return f"Error: cuenta '{account}' no configurada. Usa account='uchile' o account='udd'."

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            topics = await _paginate(
                client,
                f"{base}/api/v1/courses/{course_id}/discussion_topics",
                {"per_page": 50, "order_by": "recent_activity", "scope": "unlocked"},
            )
    except httpx.HTTPStatusError as e:
        return f"Canvas API error {e.response.status_code}: {e.response.text}"
    except httpx.RequestError as e:
        return f"Network error connecting to Canvas: {e}"

    # Exclude announcements
    topics = [t for t in topics if not t.get("is_announcement", False)]

    if not topics:
        return f"No discussion topics found for course {course_id}."

    lines = [f"# Discussion Topics — Course {course_id}\n"]
    for t in topics:
        posted = _fmt_date(t.get("posted_at"))
        last_reply = _fmt_date(t.get("last_reply_at"))
        replies = t.get("discussion_subentry_count", 0)
        author = t.get("author", {}).get("display_name", "Unknown")
        lines.append(f"## {t.get('title', 'Untitled')}")
        lines.append(f"- **Posted:** {posted} by {author}")
        lines.append(f"- **Last reply:** {last_reply}  |  **Replies:** {replies}")
        if t.get("message"):
            preview = _strip_html(t["message"])[:200]
            if preview:
                lines.append(f"- **Preview:** {preview}{'...' if len(_strip_html(t['message'])) > 200 else ''}")
        if t.get("html_url"):
            lines.append(f"- **Link:** {t['html_url']}")
        lines.append("")

    return "\n".join(lines)


@mcp.tool()
async def get_course_pages(course_id: int, page_url: str = "", account: str = "uchile") -> str:
    """
    List wiki pages in a course, or fetch the body of a specific page.

    Args:
        course_id: The numeric Canvas course ID (get it from get_courses).
        page_url: The URL slug of a specific page to read (e.g. "syllabus"). Leave empty to list all pages.
    """
    base = _set_account(account)
    if base is None:
        return f"Error: cuenta '{account}' no configurada. Usa account='uchile' o account='udd'."

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            if page_url:
                resp = await client.get(
                    f"{base}/api/v1/courses/{course_id}/pages/{page_url}",
                    headers=_headers(),
                )
                resp.raise_for_status()
                page = resp.json()
                title = page.get("title", "Untitled")
                updated = _fmt_date(page.get("updated_at"))
                author = page.get("last_edited_by", {}).get("display_name", "Unknown")
                body = _strip_html(page.get("body") or "")
                lines = [f"# {title}", f"_Updated: {updated} by {author}_\n", body]
                return "\n".join(lines)
            else:
                pages = await _paginate(
                    client,
                    f"{base}/api/v1/courses/{course_id}/pages",
                    {"per_page": 50, "sort": "updated_at", "order": "desc"},
                )
    except httpx.HTTPStatusError as e:
        return f"Canvas API error {e.response.status_code}: {e.response.text}"
    except httpx.RequestError as e:
        return f"Network error connecting to Canvas: {e}"

    if not pages:
        return f"No pages found for course {course_id}."

    lines = [f"# Wiki Pages — Course {course_id}\n"]
    for p in pages:
        updated = _fmt_date(p.get("updated_at"))
        editor = p.get("last_edited_by", {}).get("display_name", "")
        editor_str = f" by {editor}" if editor else ""
        lines.append(f"- **{p.get('title', 'Untitled')}**")
        lines.append(f"  - URL slug: `{p.get('url', '')}` | Updated: {updated}{editor_str}")
    return "\n".join(lines)


@mcp.tool()
async def read_course_file(course_id: int, file_id: int, account: str = "uchile") -> str:
    """
    Download and read the text content of a file from a Canvas course.
    Supports PDF (with OCR fallback for scanned PDFs), Word (.docx),
    PowerPoint (.pptx), Excel (.xlsx), and plain-text/HTML files.
    Use get_course_files to find file IDs.

    Args:
        course_id: The numeric Canvas course ID.
        file_id: The numeric Canvas file ID.
    """
    base = _set_account(account)
    if base is None:
        return f"Error: cuenta '{account}' no configurada. Usa account='uchile' o account='udd'."

    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
            # Get file metadata to find the download URL and content type
            meta_resp = await client.get(
                f"{base}/api/v1/courses/{course_id}/files/{file_id}",
                headers=_headers(),
            )
            meta_resp.raise_for_status()
            meta = meta_resp.json()

            filename = meta.get("display_name", meta.get("filename", "file"))
            mime = meta.get("content-type", "")
            download_url = meta.get("url", "")

            if not download_url:
                return f"No download URL available for file '{filename}'."

            # Download the file (Canvas redirects to an authenticated S3 URL)
            file_resp = await client.get(download_url, headers=_headers())
            file_resp.raise_for_status()
            content_bytes = file_resp.content

    except httpx.HTTPStatusError as e:
        return f"Canvas API error {e.response.status_code}: {e.response.text}"
    except httpx.RequestError as e:
        return f"Network error connecting to Canvas: {e}"

    return _extract_file_text(content_bytes, filename, mime)


if __name__ == "__main__":
    mcp.run(transport="stdio")
