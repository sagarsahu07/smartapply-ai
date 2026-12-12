# SmartApply AI - Project Progress

Source of truth: this directory. Last updated after the Phase 4/5/7 work that does not need blocked dependencies (Phase 3 still BLOCKED). If the environment resets, recover from
`SmartApply-AI-phase2.zip` (Phase 2 state, 111 tests) and re-apply the "Changes since the Phase 2 backup" below.
No final ZIP has been created (by instruction: one final ZIP only when the whole project is complete).

Status legend: DONE = implemented and tested | PENDING = not started | BLOCKED = cannot be done in the current environment |
UNVERIFIED = exists but has never been checked against the real thing.

## Test status (exact, final run)

Full suite (discover): **167 tests, all passed, 0 failures, 0 errors.** Per module (each also run alone): accounts 21, dashboard_nav 8,
gmail_oauth 44, reliability 9, services_smoke 26, ui_glue 9, ui_polish 3, ui_workflows 42, validation 5. `compileall` passes.
Tests use mocks and a fake Streamlit; they are NOT integration tests and NOT browser tests. Upgrade of an OLD-schema database
(release 1 ZIP) to the new schema was checked by running both versions: the `users` table is added, nothing else changes.

## Changes since the Phase 2 backup

- `services/app_service.py`: `get_resumes()` returns the user's real active resumes (was three invented sample resumes). Regression test `Settings.test_h05...`.
- `README.md`: corrected the matching known-limitation note.
- `tests/_fake_streamlit.py` (test harness): fake Streamlit used to execute the real `views/*.py`. Phase 3 fix: it now swaps only `streamlit` and `ui.*` in `sys.modules`; before, it also evicted numpy/pandas, which made the full suite fail with "cannot load module more than once per process" once `views/dashboard.py` had run.
- `tests/test_ui_workflows.py`: 36 tests. Added this session: `SecurityRegression.test_j01` (user text is HTML-escaped on every page) and `Settings.test_h06` (out-of-range SMTP ports, non-numeric and out-of-range timeout/retry values).
- `services/validation.py`: email domain labels limited to 1-63 chars and may not start/end with a hyphen (genuine bug found in Phase 5). Tests in `tests/test_validation.py` (5).
- `tests/test_reliability.py` (9): no resend after an unrecorded successful send (applications and follow-ups), recording retry, re-entrant send refused, lock released after failure, secrets absent from logs/messages, TLS verification. Mutation-checked (each mutation made a test fail).
- Docs (Phase 7): README (status banner, macOS/Linux install, input-limits table, test table, troubleshooting, deployment pointer), `docs/SETUP.md` (macOS/Linux), `docs/DEPLOYMENT.md` (new), `docs/RECOVERY_NOTES.md` (stale items corrected), `SECURITY.md` (Phase 5 audit log).
- `PROJECT_PROGRESS.md`: this file.

## Phase status

| Phase | Status |
|---|---|
| 1 Core features | DONE (earlier phases) |
| 2 Recovery, workflow testing | DONE (111 tests at the time; see Phase 2 report) |
| 3 Real app setup and UI testing | PARTIAL, BLOCKED on dependencies (details below) |
| 4 Integration readiness | PARTIAL: code/config/mock review DONE; real Groq/SMTP/Gmail UNVERIFIED (needs your keys and authorization), package check BLOCKED |
| 5 Security and reliability | DONE for what is checkable with mocks; real-app behaviour and `pip-audit` UNVERIFIED/BLOCKED |
| 6 UI/UX polish | DONE at code level; layout inside real Streamlit UNVERIFIED (blocked) |
| 7 Documentation and deployment | DONE as written; install steps UNVERIFIED (cannot run a clean install here), container example UNTESTED |
| 8 Final testing and release | DONE for what is possible here; release ZIP built with Phase 3 still BLOCKED (see below) |

## Phase 3 detail

### BLOCKED
- Installing dependencies: the environment has no package-index access (`pip download` fails with a DNS error; the account's
  network setting disables package installs). `streamlit`, `langchain-core`, `langchain-groq` are NOT installed and no local
  copy exists anywhere on the machine. Needed to unblock: allow package installs in the account network settings and start a new chat.
- Running the real Streamlit app, real navigation, real widget behaviour, real error display: BLOCKED (needs streamlit).
- Verifying the README install instructions from a clean setup: BLOCKED (same reason).
- Real-package check of `ChatGroq(...)` arguments: BLOCKED. Code review only (see below).

### DONE and verified
- SMTP invalid port handling: ports 0, -5 and 99999 mark email as not configured, name `SMTP_PORT` as missing and disable the
  Settings "test email" button; a non-numeric port falls back to 587; bad timeout/retry values fall back or are clamped. Test `h06`.
- Settings page UI (through the fake Streamlit): reflects configuration, never shows secrets, connection tests use mocks,
  preferences form says it is not saved, reset/delete need the confirmation checkbox.
- Groq configuration (code review only): default model `llama-3.3-70b-versatile` is set in `core/config.py`, `.env.example` and the
  README, and can be overridden with `GROQ_MODEL`. `core/llm.py` builds `ChatGroq(model, api_key, temperature, timeout, max_retries)`.
  Not verified against the real package or a live model list (no network, no API key). Model availability can change.
- HTML injection: hostile text (script tags, `onerror` images, SVG `onload`) in profile, resume name, company, role and job
  description is escaped on every page (fake-Streamlit test, regression `j01`).
- Real Chromium check (partial, honest scope): the HTML and CSS that the real pages emit were saved to static files and loaded in
  headless Chromium (Playwright), 9 pages x 2 viewports (1280 and 390 px). Result: 0 JavaScript dialogs, 0 injected-script flags,
  0 live script/handler elements, no horizontal overflow, no console errors. The checker was validated with a deliberately unsafe
  control file, which it flagged. This is NOT the running application: Streamlit's own layout, columns, widgets and spacing
  were not present.

### UNVERIFIED (needs real Streamlit)
- Page layout, spacing and responsive behaviour inside Streamlit (the screenshots from the static render are only indicative).
- Real widget behaviour: forms, file uploader, reruns, `st.switch_page`, query-param OAuth callback in a real browser.
- Real startup: `streamlit run app.py`, `.streamlit/config.toml` options (XSRF, upload cap, error details), page icons.
- Real Groq, SMTP and Gmail calls (no keys, no network; also not to be done without explicit authorization).

## Phase 6 (UI/UX polish, code level)
- Removed all emoji from UI code; navigation, toasts and popover buttons use Material icons; notices use a CSS mark with `role`
  attributes; file tiles show "PDF"; stat/empty-state decorative icons dropped (API kept).
- Removed developer-only text: "later phases" notes, "Coming soon", the Settings "UI state previews" expander, and the Settings
  "Application preferences" form (it saved nothing). Settings subtitle rewritten; the email-attachment captions now describe current behaviour.
- CSS: keyboard focus outlines, nav hover state, long-text wrapping, rows stack on narrow screens, smaller empty states.
- Checks run: ui_workflows + ui_glue (43 pass), new `tests/test_ui_polish.py` (3), static Chromium render of emitted HTML (18 page/viewport
  combinations, 0 flagged). The static render does NOT include Streamlit's own layout.
- UNVERIFIED (needs real Streamlit): that the Material icon strings render in `st.Page`/`st.toast`/popover on the user's Streamlit version
  (requirements say >=1.40), the visual result of all CSS, column layout, responsive behaviour. Not done: persisted preferences (feature).

## Phase 8 (release)
- Final review: unused import removed; no secrets/data/caches in the project tree. Release ZIP: `SmartApply-AI-Final.zip` (contents verified).
- STILL UNVERIFIED because of the environment: real Streamlit run, real browser UI test, clean `pip install`, real Groq/SMTP/Gmail, Windows/macOS.
  First thing to do on your machine: install, `streamlit run app.py`, click each page; report any issue.

## Release 2: accounts, simplified navigation, new core workflow (request of 2026-11-20/21)
Implemented (all tested against mocks / the fake Streamlit only):
- New Application: form always visible (the old page hid it until a profile existed). Company, role, recruiter email and job
  description required; URL, notes optional; a resume must be chosen when resumes exist (default preselected). Generate Email saves
  and writes the email, Save Draft only saves; a missing profile/AI key never blocks saving, entries are kept on errors.
  Copy boxes added to the preview.
- Accounts: signup/login/logout/forgot-password (`services/auth_service.py`, `ui/auth_pages.py`). scrypt hashes, recovery code,
  lockout, generic errors, 8 h idle / 24 h session limit. Every service call is scoped to the signed-in user; the real app refuses
  to run without a session. First account adopts pre-accounts data (rows and resume files).
- Gmail: shared panel (`ui/gmail_panel.py`) with Connected / Not connected / Connection failed, address, Test, Disconnect, plain
  explanation of permissions; technical details in an expander. The Google redirect (new browser session) signs the right account
  back in via the single-use state.
- Navigation: sidebar = Dashboard, New Application, Resumes, My Profile, Settings + account chip + Sign out. Applications and
  Follow-ups open inside the Dashboard.
- Dashboard: hero (requested headline), CTAs, resume/Gmail/profile status, next steps, real stats, recent applications.
- Onboarding wizard (profile, resume, Gmail optional, first application), skippable.
- Resume processing messages explain AI vs built-in text reader.
NOT implemented / honest gaps:
- **Google Sign-In (optional in the request): not implemented** (cannot be tested without real Google; no fake button shown).
- **Login does not survive a browser reload** (session lives in the tab; no cookies/URL tokens by design). Reload = sign in again.
- Forgot password uses a recovery code, not an e-mailed link (no mail server of its own). Change-password while signed in is available under Settings > Account (current password required, new recovery code issued).
- UNVERIFIED (blocked): everything above inside real Streamlit/browser: hero CSS/SVG, `st.container(key=...)` styling, Material icons,
  form/tab behaviour, the Google redirect round trip, `autocomplete` attributes. Real Groq/Gmail/SMTP not exercised.

## Phase 4 (integration readiness, no external calls)
- DONE (code review + mocks): Groq config (`core/llm.py`, model/timeouts/retries from env), SMTP validation, TLS and error mapping,
  Gmail OAuth (44 mocked tests: state/PKCE, encrypted user-bound tokens, refresh/revoke, public redirect refused), config
  variable names consistent between code, `.env.example` and docs, failure messages that do not leak secrets.
- UNVERIFIED: real Groq responses and the `ChatGroq` arguments against the installed package; real SMTP server; real Google sign-in
  and Gmail send. Need the user's keys/accounts and explicit authorization; none were used.
- BLOCKED: anything needing `langchain_groq` / `streamlit` installed.

## Phase 5 (security and reliability)
- DONE: upload filename/PDF probing; email validation fix; header-injection tests; double-send and unrecorded-send protection
  tests; secret-leak and TLS tests; HTML escaping on all pages; docs-vs-code env var/path/command cross-check. Details in `SECURITY.md`.
- Observations, not changed: right-to-left-override characters in file names are kept (cosmetic); page-bomb PDFs are stored with an
  "unreadable" status; international email domains unsupported (documented).
- UNVERIFIED/BLOCKED: `pip-audit` (no network), behaviour inside real Streamlit, Windows/macOS file permissions.

## Phase 7 (documentation)
- DONE: items listed under "Changes". UNVERIFIED: the install steps were never executed from a clean environment; requirements are
  lower-bound only (pin versions after a real install). UNTESTED: Dockerfile example (Docker daemon unavailable).

## Observations for later phases (not bugs, not changed)
- Phase 6: user-facing pages contain developer-only text, for example the Applications page note "The dashboard and the follow-up
  assistant will build on this history in later phases", and the Settings "UI state previews" expander (static example messages
  including a sample success notice).
- Phase 6: Settings "Application preferences" are not saved (the page says so honestly).
- (Done) README/SETUP now state the required packages and the `ImportError` symptom.

## Phase 3 blocker re-check (2026-11-20, 15:25 IST)
- `import streamlit` -> ModuleNotFoundError. `pip download streamlit` -> `NameResolutionError: Failed to resolve 'pypi.org'`
  (the sandbox has no package-index access; the account's network setting disables package installs). No workaround was attempted.
- Exact unblock: enable package installs in the account network settings, then start a new chat (the current one may not pick the
  change up), or run the project on your own computer (`pip install -r requirements.txt`, `streamlit run app.py`).
- Consequence: Phase 3 remains BLOCKED, so Phase 6 and Phase 8 have NOT been started. No independent pending work remains
  that does not depend on the real app.

## Next steps
1. If dependencies become installable: finish Phase 3 (run the real app, real browser pass over all pages, fix UI bugs).
2. Phase 6 (UI polish) and Phase 8 (final release) do not start until the real app has been run. Real-integration checks wait for your keys and authorization.
3. Final ZIP only after all phases are complete and the final tests pass from an extracted copy.

## Dashboard redesign (premium front page)
- DONE (mock-tested, 169 tests pass): new `ui/dashboard_home.py` (CSS, inline SVG art, builders) and rewritten `views/dashboard.py`: gradient hero with welcome, headline, subheading and two CTAs; four quick-action cards with status chips; getting-started checklist with progress (hidden once all four steps are done); stat tiles only when real applications exist; recent activity rows with Open buttons; illustrated empty state with CTA; follow-up reminder; existing insights expander kept.
- UNVERIFIED: the visual result in real Streamlit/browser (CSS, SVG, `st.container(key=)` styling, responsive breakpoints) has never been rendered; only logic and actions were tested with the fake harness.

## Runtime verification and auth follow-up
- Real Streamlit run: NOT POSSIBLE here (streamlit is not installed, no network). Not verified.
- Browser check: the dashboard markup produced by the page script (captured through the fake harness) plus the app's real theme CSS was rendered in headless Chromium at 1280 px and 390 px. Hero gradient, SVG illustration, quick-action cards, checklist, stat tiles, activity rows and empty state looked right and nothing overflowed horizontally. In that static copy the keyed-container wrappers (`st-key-*`) were imitated by hand, so whether real Streamlit produces those classes, and how its own widget spacing looks, is UNVERIFIED. One risky rule (`height:100%` on quick-action cards) was removed because it could stretch cards in Streamlit's flex layout.
- Session persistence across reloads: NOT implemented. Streamlit can read cookies but cannot set them without an extra component (a new dependency), and a token in the URL would leak through history and logs. Reload signs you out, as documented.
- Change password: DONE, tested (tests h01-h05). Wrong current password counts towards the sign-in lockout; a new recovery code replaces the old one.
- Password reset: recovery-code flow only. E-mailed reset is NOT implemented (it needs a verified mail channel; the sending path is Gmail OAuth/SMTP, untested against real servers).
- Integration review: existing tests already cover config validation, OAuth state/callback, token encryption, and log redaction. Added: passwords/recovery codes never logged, Settings repr hides secrets. Real Groq and Gmail calls still UNVERIFIED.

## UI/UX redesign: four-step workflow (latest)

- Sidebar is now: logo, Dashboard, 1 My Profile, 2 Upload Resume, 3 Gmail & Job Details, 4 Generate & Send, Application History,
  account chip, Account & Settings, Log out. Each step shows a tick when complete. The onboarding wizard and the separate
  "New Application" page were removed (replaced by Step 3 + Step 4).
- New: SVG logo set (`ui/assets`), `ui/brand.py`, `ui/workflow.py` (progress), `ui/email_section.py` (shared email editor/sender),
  `views/connect_details.py`, `views/generate_send.py`, `views/history.py`.
- Application History shows email state: No email yet / Email generated / Email sent / Email failed. Failed sends are recorded in the
  new additive table `send_failures` (category + time only); old databases are upgraded automatically with no data loss.
- Tests were ported to the new workflow (see tests/test_workflow_history.py for the history, duplicate-send and migration tests).
