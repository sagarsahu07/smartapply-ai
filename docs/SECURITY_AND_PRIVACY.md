# Security and privacy

This is a plain-language overview. The control-by-control list is in [`SECURITY.md`](../SECURITY.md). Neither document is a
professional audit, and no vulnerability scanner has been run.

## 1. Secret management

- `GROQ_API_KEY` and `SMTP_PASSWORD` live only in `.env` or real environment variables.
- `.env` is git-ignored; `.env.example` has placeholders only.
- Secrets are not stored in the database, not displayed (Settings shows only "Configured / Missing"), and are scrubbed from log lines
  (the actual configured values plus key-shaped text, tracebacks included).
- Use a Gmail **App Password**, not your account password, and revoke it if it is ever exposed.

## 2. File upload and storage

- Only PDFs up to 5 MB; the extension, size and real PDF header are checked. PDFs over 60 pages are rejected.
- Files are stored as `data/resumes/<user>/<random>.pdf`. The uploaded name is only a display label.
- Every path is resolved and checked to be inside the resume folder before being read, attached or deleted.
- Temporary upload files are cleaned at start-up. Where the OS supports it, `data/` and the log are owner-only.

## 3. AI data flow (Groq)

Nothing goes to Groq unless you click an AI action.

| Action | Sent to Groq |
|---|---|
| Upload / Retry / Reprocess a resume (when a key is set) | The extracted resume text (first ~14,000 characters), which may include contact details written in the resume. |
| Analyze Job Description | The job description text (up to 15,000 characters). |
| Generate / Regenerate application email | A summary of facts: your name, education lines, relevant skills, up to 2 projects and 2 experiences with their details, relevant certifications/achievements, company, role, job requirements, your short additional note, and the previous draft when regenerating. Your email, phone and links are **not** sent; the signature is added locally. |
| Generate follow-up | Name, company, role, dates, the original email subject and a ~700-character excerpt, earlier follow-up subjects, and up to 8 skills. |

Raw PDF files are never sent. Groq's own terms and retention policies apply to what it receives; read them before using real data.

Prompt-injection handling: resumes, job descriptions and notes are treated as untrusted. They are cleaned, wrapped in fences, and the
prompts say they are data. The output is verified against your own data (see Architecture §6). This reduces risk; it can't eliminate it.

## 4. Email data flow

**Gmail (recommended).** Connecting: you sign in on Google's page; SmartApply receives a one-time code and exchanges it server-side for
tokens (it never sees your password). It requests send-only permission plus your verified address. Sending: only when you click
**Confirm & Send**, the subject, body, recipient and (if attached) the resume PDF go to Google's Gmail API as your own account. Google's
policies apply. Error text from Google is never shown or logged.

**SMTP (optional).** Only when you click **Confirm & Send**: the same content goes to the SMTP server you configured, over TLS (remote
servers without TLS are refused). Your mail provider's policies apply.

**Gmail token storage.** Refresh/access tokens are stored in the local database **encrypted with Fernet**, using `TOKEN_ENCRYPTION_KEY`
from your environment (never stored in the database), and sealed with your user id. They are deleted when you disconnect (Google is asked
to revoke them) or reset your profile. Anyone holding both the database and the key could use them, so protect both.

## 5. Local data storage

Everything else stays on your computer in `data/` and `logs/`: profile, resumes and their extracted text, applications, drafts,
sent-email copies and follow-ups. **None of it is encrypted** (only the Gmail tokens are). Use full-disk encryption and a locked user account. Logs hold labels,
timings and error class names only.

## 6. Known limitations

- Accounts (email + password, scrypt-hashed) isolate each person's data, but the login lives only in the browser tab's session, and a signed-in tab can send from that account's connected Gmail. The server is bound to `localhost`
  to keep other devices out, and Gmail connections are refused on non-localhost addresses.
- No general encryption at rest (only Gmail tokens); no HTTPS (not needed on localhost).
- Gmail sign-in has only been tested against mocks. Google's Testing mode and verification rules apply (see `docs/GMAIL_OAUTH_SETUP.md`).
- The duplicate-send guard is in memory; check your Sent folder after any crash.
- A hostile PDF could stress `pypdf`; keep dependencies updated and run `pip install pip-audit` then `pip-audit` yourself.
- Do not deploy this app to a server or the public internet without adding HTTPS, hardened sessions and the items in `SECURITY.md`.

## 7. Publishing to GitHub safely

Run these in your own repository **before the first push** (PowerShell):

```powershell
git status
git check-ignore -v .env data logs                      # each should be reported as ignored
git ls-files | Select-String -Pattern '(^|/)\.env($|\.)' | Where-Object { $_ -notmatch '\.env\.example' }
git ls-files | Select-String -Pattern '^data/|^logs/|\.db($|-wal|-shm)|\.pdf$'
git log --all --oneline -- .env data logs               # anything here means they were committed once
git grep -n -I "gsk_"                                    # key-shaped text in tracked files
```

- The two `Select-String` commands should print nothing.
- If a secret was ever committed, **revoke it and create a new one first**. Deleting it in a later commit does not remove it from Git
  history. Then clean history carefully (for example with `git filter-repo`) or start a fresh repository.
- Never commit real resumes, the database, logs, or screenshots showing real names, emails or API keys.
- Add a `LICENSE` file before making the repository public.
- Review the first commit with `git diff --cached --stat` before pushing, and create the repository as private first if unsure.
