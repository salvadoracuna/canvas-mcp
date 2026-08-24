# Canvas MCP — Setup Guide (for use with Claude Desktop)

This guide is written so you can follow it yourself **or** paste it into the
normal **Claude Desktop** app and ask Claude to walk you through it step by step.
(This is the regular Claude app, **not** Claude Code.)

> 💬 **Tip:** Open Claude Desktop and say:
> *"Help me set up this Canvas MCP server. Here are the setup instructions:"*
> then paste this whole file. Claude can answer questions as you go.

---

## What this is

An MCP (Model Context Protocol) server that lets Claude read your Canvas LMS
data — your courses, assignments, announcements, files, grades, and more —
directly inside a conversation. Once installed, you can ask Claude things like
*"What assignments do I have due this week?"* and it will fetch them from Canvas.

---

## Before you start — you need 3 things

1. **A Windows or macOS computer** with the **Claude Desktop app** installed
   (download from <https://claude.ai/download> if you don't have it).
2. **uv** — a small Python tool that runs the server. Install it:
   - **Windows (PowerShell):**
     ```powershell
     powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
     ```
   - **macOS / Linux (Terminal):**
     ```bash
     curl -LsSf https://astral.sh/uv/install.sh | sh
     ```
   Close and reopen your terminal after installing.
3. **Your own Canvas API token** (see Step 2 below). The version you were sent
   does **not** include anyone else's token — you create your own.

---

## Step 1 — Put the project somewhere permanent

Unzip `canvas-mcp.zip` to a folder you won't move or delete, for example:

- **Windows:** `C:\Users\<your-name>\canvas-mcp`
- **macOS:** `/Users/<your-name>/canvas-mcp`

**Write down the full path to this folder — you'll need it twice below.**

---

## Step 2 — Generate your Canvas API token

1. Log in to your school's Canvas site in a browser
   (for University of Chile FEN this is `https://canvas.fen.uchile.cl` — yours
   may differ).
2. Go to **Account → Settings**.
3. Scroll to **Approved Integrations** and click **+ New Access Token**.
4. Give it a name (e.g. "Claude"), leave the expiry blank, click **Generate**.
5. **Copy the token now** — Canvas only shows it once.

> 🔒 Keep this token private. It gives access to your Canvas account. Don't
> paste it into chats or share it with anyone.

---

## Step 3 — Create your `.env` file

In the project folder, find `.env.example`. Make a **copy** of it named `.env`
(just `.env`, no `.example`).

Open `.env` in a text editor and fill it in:

```
CANVAS_URL=https://canvas.fen.uchile.cl
CANVAS_API_TOKEN=paste_your_token_here
```

- Replace `paste_your_token_here` with the token from Step 2.
- Change `CANVAS_URL` if your school uses a different Canvas address.

Save the file.

---

## Step 4 — Install the dependencies

Open a terminal **in the project folder** and run:

```bash
uv sync
```

This downloads everything the server needs (takes a minute the first time).

To confirm it works:

```bash
uv run python main.py
```

It will look like it's "hanging" with no output — that's **correct**. The
server talks to Claude over a silent channel and only responds when Claude
connects. Press **Ctrl+C** to stop it.

---

## Step 5 — Connect it to Claude Desktop

Claude Desktop reads a config file. Open (or create) it:

- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`

> Easiest way in Claude Desktop: open **Settings → Developer → Edit Config**.
> That button opens the exact file for you.

Add this, replacing the path with **your** project folder path from Step 1:

```json
{
  "mcpServers": {
    "canvas": {
      "command": "uv",
      "args": ["run", "--project", "C:/Users/your-name/canvas-mcp", "python", "main.py"]
    }
  }
}
```

Notes:
- Use **forward slashes** `/` in the path, even on Windows.
- If the file already has other `mcpServers`, just add the `"canvas"` block
  alongside them — don't delete what's there.
- You don't need to put the token here; it's read from your `.env` file.

Save the file.

---

## Step 6 — Restart Claude Desktop

Fully **quit** Claude Desktop (not just close the window) and reopen it.

You'll know it worked when you see a tools/connector icon in the chat box. Try
asking:

> *"What courses am I enrolled in?"*

Claude will use the Canvas tools to answer.

---

## Available tools

Once connected, Claude can use these automatically:

| Tool | What it does |
|------|--------------|
| `get_courses` | Lists your active enrolled courses |
| `get_assignments` | Upcoming assignments sorted by due date |
| `get_announcements` | Recent announcements per course |
| `get_course_files` | Files posted in a course |
| `read_course_file` | Reads the contents of a course file (incl. PDFs) |
| `get_course_grades` | Your grades in a course |
| `get_course_modules` | Course modules / sections |
| `get_course_pages` | Course wiki pages |
| `get_course_discussions` | Discussion topics |
| `get_course_people` | People enrolled in a course |

(You don't call these by name — just ask Claude in plain language.)

---

## Troubleshooting

- **"CANVAS_API_TOKEN is not set"** — your `.env` is missing, misnamed, or the
  token line is blank. It must be named exactly `.env` and sit in the project
  folder.
- **The canvas tools don't appear in Claude** — double-check the path in the
  config uses forward slashes and points at the real folder; make sure you
  fully quit and reopened Claude Desktop.
- **`uv` not found** — reinstall uv (Step 0) and reopen your terminal so the
  command is on your PATH.
- **Empty results / 401 errors** — your token may be wrong, expired, or
  `CANVAS_URL` points at the wrong school. Regenerate the token and try again.

---

That's it — enjoy asking Claude about your classes! 🎓
