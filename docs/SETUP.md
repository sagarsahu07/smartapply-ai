# Local setup guide (Windows, macOS, Linux)

The short version is in the [README](../README.md#installation). This guide adds detail and checks.

## 1. Install prerequisites

- **Python 3.11 or newer.** Windows: python.org (tick "Add python.exe to PATH"), check `python --version`.
  macOS/Linux: your package manager or python.org, check `python3 --version`. The commands below are PowerShell. On
  macOS/Linux use `python3`/`source .venv/bin/activate`, `cp` instead of `copy`, and `/` in paths; the full bash sequence is in
  the [README](../README.md#installation). Only Linux was exercised by the authors.
- A code editor such as VS Code (optional). Git is only needed if you keep the project in a repository.

## 2. Get the code

Extract `SmartApply-AI.zip` and open PowerShell in the extracted folder (the one containing `app.py`):

```powershell
cd path\to\SmartApply-AI
```

## 3. Create and activate a virtual environment

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

If activation is blocked (Windows): `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then try again. Your prompt should show `(.venv)`.

## 4. Install dependencies

```powershell
pip install -r requirements.txt
```

(Same command on macOS/Linux.) The app imports `streamlit` and `langchain_groq` at startup; an `ImportError` means this step
did not complete in the active environment.

The dependencies are `streamlit`, `langchain-core`, `langchain-groq`, `python-dotenv`, `pypdf` and `cryptography`.

## 5. Configure `.env`

```powershell
copy .env.example .env
```

Open `.env` and set:

1. `GROQ_API_KEY`: from the Groq console. Needed for email and follow-up generation (and for AI-assisted analysis).
2. **Gmail sign-in (recommended):** `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` and `TOKEN_ENCRYPTION_KEY`
   (make one with `python -m scripts.generate_key`). Follow [`GMAIL_OAUTH_SETUP.md`](GMAIL_OAUTH_SETUP.md) to create the Google Cloud client.
   Users then connect their own Gmail in Settings; no App Password is needed.
3. *Optional fallback:* `SMTP_USERNAME` and `SMTP_PASSWORD` (for Gmail SMTP a **16-character App Password**), `SMTP_HOST`, `SMTP_PORT`, `SMTP_USE_TLS`.
4. Optionally `EMAIL_PROVIDER`, `EMAIL_FROM`, `GROQ_MODEL`, timeouts and `LOG_LEVEL` (see the README table).

`.env` is git-ignored. Never commit it or paste it into chats or issues.

## 6. Run the tests (optional, recommended first)

```powershell
python -m unittest discover -s tests -v
```

These use mocks and a temporary folder; they send no email and make no AI calls. They cover the service layer only.

## 7. Start the app

```powershell
streamlit run app.py
```

On first start the app creates `data/` (database and resumes) and `logs/`, and migrates an older database automatically. There is
no separate initialization command. Restart after any `.env` or `.streamlit/config.toml` change.

## 8. Verify the setup

1. Open **Settings**. The Security & privacy card should show "Only this computer can open the app: Yes".
2. Click **Test AI connection**: a green "Connected" message.
3. In the **Gmail** card click **Connect Gmail**, approve on Google's page, then **Test Gmail connection** (sends nothing). The SMTP card's
   **Test email connection** is only for the optional SMTP fallback.
4. Optional command-line check: `python -m scripts.check_llm`

Because the pages have not been run in the recovered copy, report or fix any first-run errors you see (the terminal and
`logs/smartapply.log` show details).

## 9. Try it safely

Use fake data and your **own** email address as the recruiter address. See [`DEMO_GUIDE.md`](DEMO_GUIDE.md).

## 10. Backing up and resetting

- Back up: stop the app, copy the `data/` folder.
- Start fresh: stop the app and delete `data/` (this erases your profile, resumes and applications).

## 11. Common problems

See the [README troubleshooting table](../README.md#troubleshooting).

## First start

Open http://localhost:8501 and choose **Create account**. Save the recovery code shown once (it resets a forgotten password).
If you used an earlier single-user version, the first account takes over the existing profile, resumes and applications.
Gmail connections made before accounts existed must be reconnected in Settings.
