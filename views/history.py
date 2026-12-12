"""Application History: every application with its company, recruiter email, job title, date and email status.

A thin page: it runs the existing applications workspace (search, filter, open, edit, status, delete, and the
read-only view of generated or sent emails), which reads from the database, so history survives logging out and in.
"""

from __future__ import annotations

import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).resolve().parent / "applications.py"), run_name="__main__")
