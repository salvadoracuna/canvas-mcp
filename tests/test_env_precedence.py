"""The project .env must win over stale credentials injected by the launcher.

Claude Desktop starts the server with CANVAS_API_TOKEN already set in the process
environment (from the connector's stored config). That copy goes stale whenever the
token is rotated, so .env -- the file the user actually edits -- has to take priority.
"""
import os
import subprocess
import sys

from dotenv import dotenv_values

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Reads ACCOUNTS after main.py has done its own load_dotenv() at import time.
PROBE = "import main; print(main.ACCOUNTS['uchile'][1])"


def _token_seen_by_server(injected: str) -> str:
    env = {**os.environ, "CANVAS_API_TOKEN": injected}
    result = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=PROJECT_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def test_dotenv_wins_over_stale_launcher_token():
    expected = dotenv_values(os.path.join(PROJECT_DIR, ".env"))["CANVAS_API_TOKEN"]

    assert _token_seen_by_server("15672~stale_token_from_connector_config") == expected
