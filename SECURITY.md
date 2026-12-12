# Security notes

SmartApply AI is a **local / private-use** application with per-user accounts (not a public service). This file lists what is implemented, what is not,
and what you must add before running it anywhere other than your own computer.
It is the result of a code review and hardening pass. It is **not** a professional security audit, a
penetration test or a vulnerability-scan report, and no scanner was run.

## Implemented controls

**Access**
- `.streamlit/config.toml` binds the server to `localhost` and enables XSRF protection, so other
  devices on your network can't open the app. Settings warns if this is not the case.
- Browser error details are hidden (`showErrorDetails = "none"`); technical details go to `logs/`.

**Secrets**
- API keys and the mail password are read only from environment variables / `.env` (git-ignored).
  `.env.example` holds placeholders only.
- They are never shown in the UI, never stored in the database, and are scrubbed from every log line
  (configured values and key-shaped text, including tracebacks).

**Files and paths**
- Uploads must be PDFs: extension, size (5 MB) and a real `%PDF-1.x/2.x` header are checked. Files are stored
  under random names in one folder; the uploaded name is a display label only.
- Every stored path is resolved and checked to be inside the resume folder before it is read, attached or
  deleted. Symlinks are resolved first.
- PDFs with more than 60 pages are rejected, and text extraction stops early on very large content.
- Files are written to a temp name and renamed; stale temp files are removed at startup.
  Data folders and the database file are set owner-only where the OS supports it.

**Database**
- All SQL uses bound parameters; the few dynamic fragments are fixed constants. Sort keys and status
  values are validated against allow-lists. Search input is length-limited and wildcard-escaped.
- Every query is scoped by user id. Multi-step resume operations run in write-locked transactions.
- A resume used by applications is archived, never deleted. A unique index prevents storing the same PDF twice.
- Migrations only add columns, tables and indexes; existing data is kept. A quick integrity check runs at startup.

**Input validation (enforced in the services, not only the UI)**
- Lengths for names, roles, URLs, messages, job descriptions, skills and email text; single plain email
  addresses; http/https URLs without embedded credentials; valid status values.

**Email**
- Sending happens only after an explicit Confirm. The saved subject and body are what is sent.
- Recipient, sender and Reply-To addresses are re-validated and every header value is checked for
  control characters (header injection). TLS is required for remote servers; server error text is never shown.
- Attachments come from the application's own `resume_id`, must exist inside the resume folder, and a missing
  file blocks sending. SENT is recorded only after the mail server accepts the message.

**AI**
- Resumes, job descriptions, notes and previous drafts are treated as untrusted: they are cleaned, placed inside
  fences, and the prompts say they are data, not instructions. AI output is parsed as JSON and verified: resume and job
  values must be found in the source text, and email sentences are removed if they claim skills, numbers, awards or
  experience not in your data, contain links or addresses not in your data, include secret-like text, or repeat the
  app's own instructions.
- No agents, tools or automatic actions are driven by document contents.

## Gmail OAuth (token lifecycle)

- **Permission:** `gmail.send` (send only, no mailbox access) plus `openid email` to learn the verified address. No Google password is
  ever requested or stored. Users sign in on Google's own page.
- **Authorization:** random `state` (stored only as a SHA-256 hash, single use, expires in 10 minutes) and PKCE (S256). The unfinished
  request lives in the database because the browser session is lost on redirect. The callback must come from the same user who started it.
- **Exchange:** done server-side with the client secret. The ID-token claims (issuer, audience, expiry, verified email) and the granted
  scopes are checked; a connection without the send permission is rejected.
- **Storage:** refresh/access tokens are encrypted with Fernet (`TOKEN_ENCRYPTION_KEY`, multi-key rotation supported) and sealed together
  with the owning user id, so a blob copied into another user's row is rejected. The key is never stored in the database.
- **Refresh and revoke:** access tokens refresh automatically. If Google reports the refresh token invalid (revoked, expired, Testing-mode
  7-day limit ...) the secrets are discarded, the connection is marked "needs reconnect", and sending is blocked with a clear message.
  Disconnect asks Google to revoke the token and deletes it locally; profile reset does the same.
- **Sending:** only after the user's explicit Confirm. The sender must equal the connected address, the recipient is the application's
  address, and an application becomes Sent only when Gmail returns a message id. A timeout leaves it a Draft and tells the user to check
  the Gmail Sent folder (the message may have been delivered).
- **Logging:** tokens, codes, states, verifiers, the client secret, the encryption key, response bodies and email text are never logged;
  the log formatter also scrubs Google token shapes, bearer headers and OAuth URL parameters.
- **Accounts and isolation:** passwords are hashed with scrypt (random salt, constant-time compare); a one-time recovery code (also
  hashed) resets a forgotten password; 5 failures lock an account for 15 minutes and sign-in errors never reveal whether an email
  exists. Every service call is scoped to the signed-in user (`core/identity.py`: with no session the real app raises instead of
  falling back to any user), and Gmail tokens are sealed for the account that connected. The Gmail redirect returns in a new browser
  session; the single-use hashed `state` identifies the account to sign back in. Sessions end on sign-out, after 8 h idle or 24 h.
  The app still **refuses a Gmail connection on any non-localhost redirect address** (no HTTPS / persistent login yet).

## Known limitations (read before relying on this)

- **Not safe to host publicly yet.** Accounts exist, but there is no HTTPS, no rate limiting beyond the per-account lockout, and the
  login lives only in the tab's session. See `docs/DEPLOYMENT.md`.
- **Gmail tokens are only as safe as the key.** Anyone with both the database and `TOKEN_ENCRYPTION_KEY` can use the tokens. Keep the key
  out of the database, backups and the repository. Concurrent refreshes are last-write-wins.
- **Untested against real Google.** The flow is verified with mocks only.

- **Recovery code = password reset.** Anyone with your email and recovery code can reset your password; store it privately. If it is lost the
  password can't be reset (no mail server). Passwords can't be changed while signed in yet.
- **No general encryption at rest.** Only the Gmail tokens are encrypted. The database, resume PDFs and logs are otherwise plain files. Use disk encryption.
- **Secrets are plain text in `.env`.** Keep the file private and never commit it. With Gmail sign-in no App Password is needed.
- **Prompt injection can't be eliminated.** The mitigations above reduce the risk; always read an email before sending.
- **Duplicate-send protection is in memory.** It stops double clicks and a second tab, but if the app crashes between
  the mail server accepting a message and SmartApply recording it, a restart can't know the email went out.
  Check your Sent folder.
- **Profile reset deletes every resume**, including ones used by past applications (their records stay, marked
  "resume file unavailable").
- **PDF parsing uses the `pypdf` library** on files you choose. Page and size limits help, but a hostile PDF could
  still stress it. Keep dependencies updated and run a scanner such as `pip-audit` yourself.
- **Windows:** owner-only file permissions are best effort and may have no effect.
- **SQLite WAL files** (`smartapply.db-wal`, `smartapply.db-shm`) sit next to the database while the app runs.
- **Verification scope:** the controls above were reviewed in code, and the service-layer ones (validation, attachment
  handling, send recording, log redaction, guard) are exercised by the mocked tests in `tests/`. The Streamlit settings
  (`localhost` binding, hidden errors) have not been observed in a running app.

## Before any real deployment

Not implemented, and required if the app ever leaves your own computer: HTTPS, persistent hardened sessions, e-mailed password reset, per-IP rate limiting behind a reverse proxy, encryption of stored data, a secrets manager, rate limiting,
audit logging, backups, a proper database server, dependency scanning in CI, and an independent security review.

## Audit log (Phase 5, mock-based)

Reviewed by code reading and automated tests; **no real services, browser or real Streamlit were involved**.

| Area | Result |
|---|---|
| Email-address validation | **Fixed:** domain labels over 63 characters or starting/ending with a hyphen were accepted. Tests: `tests/test_validation.py`. International (non-ASCII) domains are deliberately unsupported. |
| Header injection | CR, LF, U+2028/2029, NEL, VT, FF in recipient, subject, reply-to never create extra headers (tests). |
| Double send / lost record | A send that succeeded but could not be recorded is never resent; re-entrant clicks are refused; a failed send releases the lock (`tests/test_reliability.py`). |
| Secret leakage | SMTP and LLM errors containing passwords/keys do not reach logs or user messages (tests, mutation-checked). |
| TLS | SMTP uses a default SSL context with certificate and hostname verification (test). |
| Uploads | PDF magic bytes, 5 MB, page limits, safe stored names; hostile filenames probed manually. A right-to-left-override character in a file name is kept (cosmetic, shown escaped). |
| HTML injection | User text is escaped on every page (fake-Streamlit test, plus a static check in headless Chromium). |
| Not audited | Real Streamlit behaviour, real Google/Groq/SMTP, dependency CVEs (`pip-audit` not run), Windows/macOS file-permission behaviour. |
