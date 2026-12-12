# Architecture

This document describes how SmartApply AI is organized. It reflects the code, not a plan.

## 1. Overview

SmartApply AI is a local Streamlit app. Pages call services; services call repositories (SQLite), the file store, the AI
chains, or the SMTP provider. There is one process, one user (`user_id = "local"`), and no background workers.

```mermaid
flowchart TD
    app["app.py: config, theme, navigation, read scope"] --> views["views/*.py pages"]
    views --> ui["ui/*: components and widgets"]
    views --> services["services/*"]
    services --> repos["db/*: repositories"]
    repos --> sqlite[("SQLite: data/smartapply.db")]
    services --> store[("data/resumes/")]
    services --> chains["core/chains/*"]
    chains --> groq["Groq API"]
    services --> provider["services/email_provider.py"]
    provider --> smtp["SMTP server"]
    core["core/*: config, models, errors, logging, perf, prompt_safety"] -.-> services
```

## 2. Module responsibilities

| Layer | Modules | Responsibility |
|---|---|---|
| Entry | `app.py` | Page config, cached start-up (folders, logging, database), navigation, wraps each run in a read scope and a timer. |
| Pages | `views/dashboard.py`, `profile.py`, `resumes.py`, `new_application.py`, `applications.py`, `follow_ups.py`, `settings.py` | Layout and user interaction. They call services and show friendly errors. No SQL, no LLM calls. |
| UI | `ui/theme.py`, `components.py`, `navigation.py`, `state.py`, `*_widgets.py`, `email_editor.py`, `resume_selector.py`, `resume_library.py` | Design system, reusable cards/badges/notices, session-state helpers (UI-only state). |
| Services | `profile_service`, `resume_service`, `resume_extractor`, `resume_parser`, `resume_intelligence`, `application_service`, `jd_analyzer`, `jd_analysis_service`, `match_engine`, `email_context`, `email_guard`, `email_generation_service`, `email_draft_service`, `email_provider`, `email_sending_service`, `follow_up_service`, `dashboard_service`, `gmail_oauth_service`, `app_service`, `validation` | Business rules, validation, orchestration. Re-enforces limits so they hold without the UI. |
| Data | `db/database.py`, `repositories.py`, `jd_repository.py`, `email_repository.py`, `send_repository.py`, `followup_repository.py`, `dashboard_repository.py`, `oauth_repository.py` | All SQL. Connection handling, schema, migrations, transactions. |
| Core | `core/config.py`, `models.py`, `jd_models.py`, `email_models.py`, `send_models.py`, `followup_models.py`, `errors.py`, `logging_setup.py`, `llm.py`, `perf.py`, `prompt_safety.py`, `identity.py`, `token_crypto.py` | Settings, dataclass models, error types, logging with redaction, the Groq client, performance helpers, untrusted-text helpers. |
| AI | `core/chains/resume.py`, `job.py`, `email.py`, `followup.py` | The prompts and the LLM calls. They parse the JSON reply and raise friendly errors. They do not decide what to trust. |
| Tests | `tests/` | Service-layer smoke tests with a temporary database, mocked LLM and mocked SMTP. |

`core/chains` uses `ChatGroq` and LangChain message classes with direct `invoke` calls. There are no agents, tools or
LCEL pipelines; JSON is parsed and validated by the app.

## 3. Data flow: application lifecycle

```mermaid
flowchart LR
    P["Profile saved"] --> R["Resume uploaded, parsed, cached"]
    R --> N["Application created (resume_id stored)"]
    N --> J["Job description analyzed (cached by hash)"]
    J --> M["Match computed locally"]
    M --> D["Email draft generated and verified"]
    D --> E["User edits and saves"]
    E --> S["User confirms send"]
    S --> T["SMTP accepts -> status SENT, sent_at set, snapshot saved"]
    T --> F["Follow-ups (day 7 / 14), manual statuses"]
```

Statuses (defined once in `core/models.py`): `DRAFT → SENT` (automatic, only by sending), then `FOLLOW_UP`, `INTERVIEW`,
`SELECTED`, `REJECTED` (manual, any order). A sent application can't return to Draft. `sent_at` never changes.

## 4. Resume-to-application relationships

- The `resumes` table holds many rows per user; at most one active row is primary (enforced by a partial unique index).
- `applications.resume_id` stores the exact resume chosen. There is deliberately **no foreign key**: it is `''` when no
  resume was chosen, and deleting a resume must never delete applications.
- Everything resolves the resume from `application.resume_id`, never from the current primary: job matching
  (`jd_analysis_service.get_candidate_match`), email generation, the attachment (`email_draft_service.get_attachment`) and
  follow-up re-attachment.
- `resume_service.remove_resume` calls `delete_if_unused` (check and delete in one write-locked transaction). If any
  application uses the resume it is **archived** (`is_active = 0`, file and analysis kept) instead.
- A unique `(user_id, file_hash)` index plus a lookup in `add_resume` prevent storing the same PDF twice.

## 5. Resume parsing

1. `resume_service.add_resume` validates the PDF (extension, size, header), stores it under a random name, and inserts a record.
2. `resume_intelligence.parse_resume` checks the SHA-256 cache (`parsed_resumes`, valid only while `file_hash` matches).
3. On a miss: `resume_extractor` extracts text (page and size limits), `resume_parser` runs the rule-based parser, and if a
   Groq key exists, `core/chains/resume.py` asks for structured JSON. `resume_parser._ground` drops any AI value that
   can't be found in the PDF text.
4. The result and the parse status are stored. A failure marks `PARSE_FAILED` and keeps the upload; **Retry Parsing** is explicit.

## 6. AI email generation

1. `email_generation_service.generate_email` checks the Groq key and profile, then gets the application's resume status.
2. It reads the cached job analysis (or analyzes once if needed) and computes the local match.
3. `email_context.build_email_context` selects only relevant facts (skills, up to 2 projects/experiences, certifications,
   job facts, a "NOT FOUND IN CANDIDATE DATA" list) and builds the verification data.
4. `core/chains/email.py` calls Groq once with fenced, sanitized facts.
5. `email_guard.find_issues` checks each sentence (unknown technologies, unsupported numbers, award/certification/leadership
   claims, implied experience, attachment mentions, links or addresses not in your data, secret-like text, prompt wording).
   If issues exist, the model gets one correction pass; remaining unsupported sentences are removed.
6. Code adds the greeting, the resume sentence (only if a resume exists) and the signature from your profile. The recipient
   is always `application.recruiter_email`.
7. The draft is saved in `generated_emails` (one row per application) with a fingerprint of its inputs for staleness hints.

## 7. Email sending workflow

```mermaid
sequenceDiagram
    participant U as User
    participant V as views/applications.py
    participant S as email_sending_service
    participant P as SMTP provider
    participant DB as SQLite
    U->>V: Send Application
    V-->>U: Confirmation panel (nothing sent)
    U->>V: Confirm and Send
    V->>S: send_application(id)
    S->>S: in-flight lock, re-check saved email, config, attachment path
    S->>P: build MIME, connect, login, send
    P-->>S: accepted or error
    S->>DB: mark_sent (status, sent_at, snapshot) in one transaction, only if still DRAFT
    S-->>V: receipt or friendly error
```

If the server rejects the message, nothing is recorded and the application stays a draft. If the server accepted it but
recording fails twice, the app says so and blocks re-sending until restart.

## 7b. Gmail OAuth and sender selection

```mermaid
sequenceDiagram
    participant U as User (browser)
    participant S as views/settings.py
    participant O as gmail_oauth_service
    participant DB as oauth_states / oauth_tokens
    participant G as Google
    U->>S: Connect Gmail
    S->>O: start_authorization(user)
    O->>DB: store hashed state + encrypted PKCE verifier (10 min, single use)
    O-->>S: Google URL (state, code_challenge)
    U->>G: sign in and allow "send email"
    G-->>U: redirect to app root ?code&state
    U->>S: app.py handle_gmail_callback
    S->>O: handle_callback(params, user)
    O->>DB: consume state (same user?)
    O->>G: exchange code + verifier + client secret
    G-->>O: tokens + ID token
    O->>DB: store Fernet-sealed tokens (bound to user)
```

- `core/token_crypto.py` seals tokens with the owning user id; `db/oauth_repository.py` never sees plain tokens and is not cached.
- `services/email_sending_service.resolve_backend` picks the sender per user (`EMAIL_PROVIDER`: auto prefers a connected Gmail, else SMTP).
  `_check`, `deliver_email`, `check_email_connection` and `follow_up_service._send_problems` all use it, so applications and follow-ups share
  the same rules. `GmailAPIEmailProvider` implements the existing provider interface and reuses `build_mime_message`.
- `core/identity.py` marks that there is no login yet: `multi_user_ready()` is False, so `connect_problem()` refuses non-localhost redirect addresses.
- The Google calls go through a replaceable `transport`, which is how the tests run with no network.

## 8. Follow-up workflow

`follow_up_service.evaluate` is pure date arithmetic on the original `sent_at` (UTC days): first follow-up at 7 days, second at
14 days and at least 7 days after the first, maximum 2. Only applications that were sent and are currently Sent or Follow-up
are eligible. The LLM runs only in `generate_follow_up` (one call, same verification as application emails). The draft lives in
`follow_ups` (status DRAFT → SENT). Sending reuses `email_sending_service.deliver_email`; `follow_up_repository.mark_sent` marks the
follow-up sent and moves the application Sent → Follow-up in one transaction without touching `applications.sent_at`.

## 9. Database responsibilities

Repositories hold all SQL with bound parameters; sort keys come from a fixed dictionary. `db/database.py` creates tables,
migrates older databases (adds columns, indexes), enables WAL, foreign keys and `synchronous=NORMAL`, runs a quick integrity
check at start, and offers `connection(immediate=True)` for read-then-write operations. Deleting an application cascades to
its analysis, draft, sent copy and follow-ups.

## 10. Performance mechanisms

`core/perf.py` provides a per-run read scope (repository reads are memoized during one page run and cleared by any write), a
small LRU used for the candidate-match result (keyed by content), and timing logs. A repeat Re-analyze/Reprocess within 8
seconds returns the fresh result. There are no cross-session caches of user data. No performance figures have been measured.

## 11. Error-handling boundaries

- Services and repositories raise `SmartApplyError` subclasses whose `user_message` is safe to display.
- Repositories convert SQLite errors to `StorageError`; the SMTP provider maps exceptions to `EmailSendError` categories without
  server text; `core/llm.classify_llm_error` maps provider errors.
- Pages catch `SmartApplyError` and show notices. Unexpected exceptions are logged by class name; the browser shows no traceback
  (`showErrorDetails = "none"`).
- A redacting log formatter scrubs configured secrets from every line.
