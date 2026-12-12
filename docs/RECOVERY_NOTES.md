# Recovery notes

This project was **recovered from the development conversation**, not copied from the author's original folder. This file
records what was recovered, what was retyped, what is new, and what has and hasn't been verified. Read it before trusting
the package.

## Sources used

1. **Conversation transcript (Phases 0–13).** Every file from those phases had been delivered in full in the chat. The
   latest version of each was extracted *programmatically* from the transcript (74 files), not retyped.
2. **Phases 14–16 replies** (performance, security, documentation). Files changed in those phases were taken from the replies
   and written out, because they supersede the transcript versions.

## What came from where

| Group | Origin |
|---|---|
| `ui/*` (all 16 modules + `ui/assets/logo.svg`) | Extracted from the transcript (Phase 13 versions). Unchanged by Phases 14–16. |
| `views/dashboard.py, profile.py, resumes.py, new_application.py, applications.py, follow_ups.py` | Extracted from the transcript. |
| `core/models.py, jd_models.py, email_models.py, send_models.py, followup_models.py` | Phase 13 versions. Retyped from the replies; diffed against the transcript and **identical**. |
| `services/email_context.py, email_draft_service.py, email_generation_service.py, jd_analyzer.py, match_engine.py, resume_parser.py, profile_service.py, app_service.py` | Transcript versions. `email_generation_service.py` and `jd_analyzer.py` were copied from the transcript; the others were diffed and are identical. (A retyped `jd_analyzer.py` had a small regex slip and was replaced with the transcript copy.) |
| `app.py, core/{config,llm,logging_setup,perf,prompt_safety}.py, core/chains/*, db/*, services/{validation,resume_service,resume_extractor,resume_intelligence,application_service,jd_analysis_service,email_guard,email_provider,email_sending_service,follow_up_service,dashboard_service}.py, views/settings.py, requirements.txt, .gitignore, .env.example, .streamlit/config.toml` | Phase 14–15 versions from the replies. They intentionally differ from the Phase 13 transcript copies. |
| `README.md, SECURITY.md, docs/*` | Phase 15–16 text from the replies, **edited** to match reality (tests now exist, UI unverified, placeholders flagged). |

## Newly written for the recovery (not original source)

- `tests/` (`_support.py`, `test_services_smoke.py`): a service-layer smoke-test suite.
- `docs/RECOVERY_NOTES.md` (this file).

## Added after the recovery: Gmail OAuth (Phase 18)

New: `services/gmail_oauth_service.py`, `db/oauth_repository.py`, `core/identity.py`, `core/token_crypto.py`, `scripts/generate_key.py`,
`docs/GMAIL_OAUTH_SETUP.md`, `tests/test_gmail_oauth.py`, `tests/test_ui_glue.py`.
Modified: `core/config.py`, `core/errors.py`, `core/prompt_safety.py`, `db/database.py`, `services/email_provider.py`,
`services/email_sending_service.py`, `services/follow_up_service.py`, `services/profile_service.py`, `services/app_service.py`,
`views/settings.py`, `views/applications.py`, `app.py`, `requirements.txt`, `.env.example`, `.gitignore`, `README.md`, `SECURITY.md`, `docs/*`,
`tests/_support.py`. (`views/settings.py` and `views/applications.py` are now edited versions of the recovered files.)

No module had to be *invented*; every source file was recoverable. `scripts/__init__.py` does not exist (it never did);
`python -m scripts.check_llm` works as a namespace package.

## Verification actually performed (recovery environment: Linux, Python 3.12)

| Check | Result |
|---|---|
| `py_compile` on all 80 `.py` files | passed |
| Static cross-module check: every `from X import name` and `module.attr` use across `core`, `db`, `services`, `ui`, `views` (1,129 references) resolved against the real modules | 0 problems |
| `python -m unittest discover -s tests` with **all network sockets blocked** | 77 tests, 0 failures, 0 errors (26 original + 44 Gmail OAuth + 7 UI-glue) |
| Mutation checks on the Gmail code (token not tied to its owner; reusable state; unverified ID token; plain-text token storage; send permission not checked) | each fault was caught by failing tests |
| Mutation check: guard disabled | `test_50` failed as intended |
| Mutation check: failed send treated as success | send and follow-up tests failed as intended |
| Scan for key-shaped strings, `.env`, databases, PDFs in the project tree | none found |
| Real `data/` and `logs/` untouched by tests | confirmed (temp folder used) |

The tests use a temporary database, synthetic PDFs, a mocked LLM and a mocked SMTP provider. No real email was sent and no
Groq call was made.

## NOT verified

- **Gmail sign-in against real Google** (mocked only). The callback handler is tested against a fake `streamlit` module, not a browser.
- **The Streamlit pages were never run.** `streamlit` and `langchain` were not installed in the recovery environment (no network),
  so `app.py`, `views/*` and `ui/*` were only compiled and cross-checked statically. Expect to find first-run issues.
- Real Groq responses and real SMTP servers (needs your credentials).
- Windows behavior (recovery ran on Linux).
- Dependency vulnerability scanning (`pip-audit` was not run).
- Performance (nothing measured).

## Known placeholders to replace before relying on it

- ~~`services/app_service.py`: `get_resumes()` returns sample resumes~~ **Fixed after recovery**: it now returns the user's real
  active resumes (regression test `Settings.test_h05`).
- ~~`views/settings.py`: unsaved "Application preferences" and the "UI state previews" expander~~ **Removed in Phase 6.**

## Later changes

This file describes the state at recovery (77 tests; Streamlit pages never executed). Since then the pages have been executed
against a **fake** Streamlit (still not real Streamlit), the suite has grown to 127 tests, and security/reliability, deployment
and documentation work was done. See [`../PROJECT_PROGRESS.md`](../PROJECT_PROGRESS.md) for the current status.

## Suggested first steps on your machine

1. `pip install -r requirements.txt`, then `python -m unittest discover -s tests -v`.
2. `streamlit run app.py` and click through every page with fake data (no `.env` is needed to see the pages).
3. Add your `.env`, run the two connection tests in Settings, then try one application addressed to yourself.
