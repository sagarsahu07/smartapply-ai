# Interview preparation

Answers are based on the actual code. Where something isn't built or verified, say so: honesty is stronger than exaggeration.
Don't quote performance numbers; none were measured.

## 1. 30-second introduction

"SmartApply AI is a Streamlit app that helps students apply for internships by email. You save a profile and several resumes once.
For each job it analyzes the job description, matches it against your own resume, and drafts a personalized email using only facts
from your data. The draft is verified, you edit it, and it's only sent after an explicit confirmation. It also tracks applications
and suggests follow-ups. It runs locally with SQLite and uses Groq through LangChain."

## 2. 60–90 second explanation

"The goal was a safe AI application assistant, so most of the engineering is about not trusting the model. Resumes are parsed by a
rule-based parser first; if a Groq key exists, one AI call refines the result, but every value must be found in the PDF text or it's
dropped. Job descriptions go through the same pattern. Matching is deterministic: a weighted keyword comparison with an alias map, with
no LLM. For the email, I send a short set of relevant facts, then check every sentence against the candidate's data and remove
unsupported claims; the greeting, signature and attachment line are added by code. Sending is a two-step confirmation, the exact
saved text is sent, and the status becomes Sent only after the SMTP server accepts it. The app is layered: pages call services, services
call repositories and chains. Each application stores the id of the resume it used, so changing the primary resume never rewrites
history. I added per-run read caching and WAL mode, plus security hardening like path checks and header-injection checks, and a
mocked smoke-test suite for the service layer."

## 3. Problem and solution

- Problem: repetitive applications, generic or fabricated AI cover emails, and no tracking of what was sent.
- Solution: reusable profile and resume library, grounded generation, human approval, history and follow-ups.

## 4. Why it's useful

It saves repeated typing, personalizes per role, keeps claims honest, prevents accidental sends, and keeps a record of every application.

## 5. Architecture

Pages (`views/`) → services (`services/`) → repositories (`db/`) → SQLite, plus `core/chains` for LLM calls, `email_provider` for SMTP, and a
resume file store. Core holds config, models, errors and helpers. UI code has no SQL or LLM calls. See `docs/ARCHITECTURE.md`.

## 6. Technology choices and trade-offs

- **Python / Streamlit:** fast to build a full UI; trade-off: reruns on every interaction (handled with session state and a per-run read scope), and weak fit for multi-user hosting.
- **SQLite:** zero setup, single file, enough for one user, and transactions; trade-off: one writer, no network access, so it would be replaced for a hosted multi-user version. Repositories sit behind Protocols so that is possible.
- **LangChain + Groq:** `langchain-groq` gives a clean client and message classes; Groq gives fast inference. I use direct structured calls, not agents, because the workflow is fixed and predictability matters. The trade-off is that I parse and validate JSON myself.
- **pypdf:** pure Python, no system dependencies, but no OCR.
- **SMTP via the standard library:** no extra dependency and works with Gmail App Passwords; OAuth would be better for a hosted product.

## 7. Why SQLite

Single local user, relational data (applications → analyses, drafts, follow-ups with cascade), transactions for status changes, and no server to run.

## 8. Why Streamlit

It lets me ship a multi-page product-style UI quickly in Python only, with forms, state and navigation built in.

## 9. Why LangChain and Groq

LangChain's `ChatGroq` is a small, stable wrapper around the provider and keeps the LLM swappable. Groq's hosted models are fast enough for interactive drafting. I did not use agents because nothing here needs the model to choose tools.

## 10. How resume parsing works

PDF validated and stored → `pypdf` extracts text (page/size limits) → rule-based parser builds `ResumeData` (headings, contacts, education, skills, experience, projects) → optional single Groq call returns JSON → grounding drops any value not in the text → merge, store, and cache by file hash. Scanned PDFs fail with a clear message because there is no OCR.

## 11. Avoiding duplicate PDF processing

SHA-256 of the file: an identical upload is detected (and a unique index backs it). Parsed results are cached in `parsed_resumes` and reused while the hash matches. Re-parsing happens only on upload or an explicit Retry/Reprocess, and a repeat click within 8 seconds returns the fresh result.

## 12. JD analysis and matching

Analysis: a rule-based extractor plus an optional AI call, again grounded against the job text; required vs. preferred skills are only assigned when the text clearly says so. Matching: deterministic. Terms are normalized (plural stemming, aliases such as ML = machine learning) and looked up in your profile skills, resume skills, project technologies and resume text. Score weights: required skills 60, preferred 20, other technologies 10, education/experience fit 10; components with nothing to measure are dropped and the rest rebalanced. It's labelled an estimate, not a hiring prediction.

## 13. Reducing hallucinations

Layered: (1) prompts restrict the model to supplied facts and list "not found" skills; (2) grounding of AI parse results against source text; (3) email guard that removes sentences with unknown technologies, unsupported numbers, award/certification/leadership claims, implied experience, or links not in your data; (4) one correction retry; (5) code-controlled greeting, signature, recipient and resume line; (6) human review. It reduces, not eliminates, the risk. A mocked test checks that a draft containing an invented technology, certification and "5 years" is stripped of them.

## 14. Email generation

Context builder selects relevant facts → one Groq call returning `{subject, body}` → verification and repair → assembled and saved as the application's single draft. Regeneration replaces it after a confirmation.

## 15. SMTP sending and duplicate-send protection

Send Application only opens a confirmation. Confirm then calls `send_application`, which takes an in-process lock, re-reads the saved email, validates the recipient, config and attachment path, sends via `smtplib` with STARTTLS/SSL, and records SENT with `sent_at` and a snapshot in one transaction guarded by `WHERE status='DRAFT'`. If delivery succeeds but recording fails twice, the app warns and blocks re-send until restart. Limitation: the lock is in memory. Mocked tests cover failed sends (stay Draft), a missing attachment (blocked), a successful send (recorded once, exact text) and a refused second send.

## 16. Statuses and history

Draft, Sent, Follow-up, Interview, Selected, Rejected, defined once. Sent can only be set by sending; a sent application can't go back to Draft; the rest are manual. History search, filters and sorting run in SQL with paging. `sent_at` never changes.

## 17. Multiple resumes and applications

Each upload is its own record; applications store `resume_id`; matching, email generation and attachments all resolve from it, never from the primary. A used resume is archived instead of deleted, and a sent application's resume is locked, so history stays accurate.

## 18. Dashboard analytics

One aggregation query gives counts per status and "sent per status" (sent = `sent_at` set). Rates: send rate = ever-sent ÷ total; interview and selection rates = sent applications currently in Interview/Selected ÷ ever-sent, each shown as "—" with no denominator. Activity charts group `created_at` and `sent_at` by UTC day/week/month. They are tracking metrics, not predictions.

## 19. Caching and performance

A per-run read scope memoizes repository reads inside one Streamlit run and is cleared by any write; the candidate match is cached by content; SQLite uses WAL; list queries skip large columns. These came from reading the code paths; nothing was benchmarked. Timing logs (`LOG_LEVEL=DEBUG`) exist so it can be measured.

## 20. Security protections

Localhost binding and XSRF, hidden browser errors, secrets only in `.env` with log redaction, PDF header/size/page checks, random file names and path containment, parameterized SQL and allow-lists, service-layer limits, header-injection checks, TLS requirement, prompt fencing and output verification. See `SECURITY.md`. It is not an audited system.

## 21. Limitations and future work

No authentication or encryption, local single-user only, no OCR, keyword (not semantic) matching, in-memory duplicate-send guard, placeholder Settings preferences, and tests only for the service layer (the Streamlit pages and real Groq/SMTP are untested). Future: page tests, auth and multi-user, encryption, OCR, Gmail OAuth, embedding-based matching, deployment.

## Likely follow-up questions

- **"Did you test it?"** "There's a mocked smoke-test suite for the service layer: temp database, synthetic PDFs, mocked Groq and SMTP. I haven't tested the UI pages or real Groq/SMTP yet; that's my next step."
- **"Is it an agent?"** "No. The flow is fixed, so plain structured calls with validation are more predictable."
- **"What would break at scale?"** "SQLite's single writer, in-memory locks, and the lack of auth; I'd move to a server database and add login."
- **"How do you know the AI didn't invent something?"** "I don't rely on it: values are checked against source text, and the user reviews every email."
