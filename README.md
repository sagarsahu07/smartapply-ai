# SmartApply AI

Write a personalised job-application email in seconds, review and edit it, and send it from your own Gmail, only after you confirm.

SmartApply AI is a local web app (Python + Streamlit). You save your profile and resume once. For each job you paste the
company, recruiter email and job description; an AI (Groq, through LangChain) writes the email from **your real profile and
resume**. You edit it, preview it and press **Confirm & Send**. Nothing is ever sent automatically.

![Dashboard](docs/screenshots/02-dashboard.png)

## Contents

1. [What you get](#1-what-you-get)
2. [Project structure](#2-project-structure)
3. [What you need first](#3-what-you-need-first)
4. [Install on Windows 10/11 (step by step)](#4-install-on-windows-1011-step-by-step)
5. [The `.env` file (settings)](#5-the-env-file-settings)
6. [Get a Groq API key](#6-get-a-groq-api-key)
7. [Connect Gmail (Google OAuth)](#7-connect-gmail-google-oauth)
8. [How to use the app](#8-how-to-use-the-app)
9. [Troubleshooting](#9-troubleshooting)
10. [Security notes](#10-security-notes)
11. [Run the app, run the tests](#11-run-the-app-run-the-tests)
12. [Developer information](#12-developer-information)

---

## 1. What you get

The sidebar guides you through four steps, then keeps a history:

| Step | Page | What you do |
|---|---|---|
| 1 | **My Profile** | Save your name, contact details, education, skills, projects. Used in every email. |
| 2 | **Upload Resume** | Upload a PDF, preview it, replace it. Invalid or empty PDFs are rejected. |
| 3 | **Gmail & Job Details** | Connect Gmail, then enter company, job title, recruiter email, job description. |
| 4 | **Generate & Send** | AI writes the email. Edit subject and body, preview, then **Send** and a final **Confirm & Send**. |
| - | **Application History** | Every application with its email status: *No email yet*, *Email generated*, *Email sent*, *Email failed*. |

Each step shows a tick when it is complete ("3 of 4 done"). Other features: sign-up / sign-in with a recovery code, a
dashboard with status cards, follow-up reminders, duplicate-send protection (a sent application can never be sent twice),
and a layout that works on desktop and phone widths.

| Profile | Resume preview | Job details |
|---|---|---|
| ![Profile](docs/screenshots/03-profile.png) | ![Resume](docs/screenshots/04-resume.png) | ![Step 3](docs/screenshots/05-gmail-job-details.png) |

| Generated email | Final confirmation | History |
|---|---|---|
| ![Email](docs/screenshots/06-generate-email.png) | ![Confirm](docs/screenshots/07-confirm-send.png) | ![History](docs/screenshots/09-history.png) |

More in [`docs/screenshots/`](docs/screenshots/) (login, sent, failed send, phone layout, settings).

## 2. Project structure

```
SmartApply-AI/
├── app.py                 Starts the app: theme, sign-in gate, sidebar, page navigation, Gmail callback
├── requirements.txt       Python packages
├── .env.example           Template for your settings (copy it to .env)
├── .streamlit/config.toml Theme and server settings
├── core/                  Settings, sign-in session, errors, Groq/LangChain client and prompt chains
├── db/                    SQLite schema (auto-created and auto-upgraded) and data access code
├── services/              Business logic: accounts, profile, resumes, applications, email generation and sending, Gmail OAuth
├── ui/                    Sidebar, theme, logo (ui/assets/*.svg), workflow progress, shared widgets
├── views/                 The pages: dashboard, profile, resumes, connect_details (step 3), generate_send (step 4), history, settings
├── scripts/               generate_key.py (encryption key), check_llm.py (test your Groq key)
├── tests/                 Automated tests (no network, no real email)
├── docs/                  Gmail setup, architecture, security, screenshots
└── data/  logs/           Created when you run the app: your database, resumes and logs (private, never share)
```

## 3. What you need first

- **Windows 10 or 11**
- **Python 3.11** (3.11 or newer works). Download from <https://www.python.org/downloads/windows/> and tick **"Add python.exe to PATH"** in the installer.
- **VS Code** (optional but recommended): <https://code.visualstudio.com/> with the "Python" extension.
- **Git** (optional, only if you clone instead of unzipping): <https://git-scm.com/download/win>
- A **Groq API key** (free): see [section 6](#6-get-a-groq-api-key)
- A **Google account** and a Google Cloud OAuth client to send from Gmail: see [section 7](#7-connect-gmail-google-oauth)
- An internet connection (the AI and Gmail are online services)

Check Python in PowerShell:

```powershell
python --version
```

It should print `Python 3.11.x` or newer. If Windows says Python is not recognised, see [Troubleshooting](#9-troubleshooting).

## 4. Install on Windows 10/11 (step by step)

1. **Get the project.** Unzip `SmartApply-AI.zip` (right-click → *Extract All*), or `git clone` your copy. Example location: `C:\Projects\SmartApply-AI`.
2. **Open it in VS Code:** *File → Open Folder…* → choose the `SmartApply-AI` folder. Open a terminal with **Terminal → New Terminal** (PowerShell).
3. **Create a virtual environment** (a private Python for this project):

   ```powershell
   python -m venv .venv
   ```

4. **Activate it:**

   ```powershell
   .venv\Scripts\Activate.ps1
   ```

   Your prompt now starts with `(.venv)`. If PowerShell says *running scripts is disabled*, run this once, then activate again:

   ```powershell
   Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
   ```

   (Command Prompt users: `.venv\Scripts\activate.bat`.) In VS Code, if it asks which interpreter to use, pick the one inside `.venv`.

5. **Install the packages:**

   ```powershell
   python -m pip install --upgrade pip
   pip install -r requirements.txt
   ```

6. **Create your settings file:**

   ```powershell
   copy .env.example .env
   ```

7. **Add your Groq key** to `.env` (section 6), then optionally connect Gmail (section 7).
8. **Start the app:**

   ```powershell
   streamlit run app.py
   ```

   Your browser opens at **http://localhost:8501/**. Create an account on the first screen and **save the recovery code** it shows (it is the only way to reset a forgotten password).

> Next time: open the folder, run `.venv\Scripts\Activate.ps1`, then `streamlit run app.py`.

## 5. The `.env` file (settings)

`.env` holds your private settings. It is ignored by Git and is **never** part of the shared ZIP. Restart the app after editing it.
Everything below is already listed, with comments, in `.env.example`.

| Variable | Needed? | Meaning |
|---|---|---|
| `GROQ_API_KEY` | **Yes** | Your Groq key. Without it the email cannot be generated. |
| `GROQ_MODEL` | No | AI model. Default and the one this project uses: `llama-3.3-70b-versatile`. |
| `LLM_TIMEOUT_SECONDS` | No | Seconds to wait for the AI (5-120, default 30). |
| `LLM_MAX_RETRIES` | No | Retries when the AI is busy (0-5, default 2). |
| `GOOGLE_CLIENT_ID` | For Gmail | From your Google OAuth client. |
| `GOOGLE_CLIENT_SECRET` | For Gmail | From your Google OAuth client. Keep private. |
| `GOOGLE_REDIRECT_URI` | For Gmail | Must be exactly `http://localhost:8501/` (with the final slash) and also listed in Google. |
| `TOKEN_ENCRYPTION_KEY` | For Gmail | Encrypts saved Gmail tokens. Make one with `python -m scripts.generate_key`. |
| `EMAIL_PROVIDER` | No | `auto` (default: Gmail if connected, else SMTP), `gmail_oauth`, or `smtp`. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_USE_TLS`, `EMAIL_FROM` | Optional | A fallback if you do not use Gmail OAuth. For Gmail SMTP use an *App Password*, not your normal password. |
| `LOG_LEVEL` | No | `INFO` by default. |

Generate the encryption key (PowerShell, venv active), then paste the printed line into `.env`:

```powershell
python -m scripts.generate_key
```

## 6. Get a Groq API key

1. Go to <https://console.groq.com/> and sign in (a free account is enough).
2. Open **API Keys** → **Create API Key** → copy it (it starts with `gsk_`).
3. In `.env` set `GROQ_API_KEY=` to that value. Leave `GROQ_MODEL=llama-3.3-70b-versatile`.
4. Restart the app. **Account & Settings → Security & privacy** should now say Groq is *Configured*.

Test the key from the terminal (it makes one tiny request):

```powershell
python -m scripts.check_llm
```

## 7. Connect Gmail (Google OAuth)

Gmail sending uses Google's sign-in: you never type your Gmail password into SmartApply. The app asks only for permission to
**send** email (`gmail.send`), not to read your mailbox. Full detail with every console screen: [`docs/GMAIL_OAUTH_SETUP.md`](docs/GMAIL_OAUTH_SETUP.md). The short version:

1. Open <https://console.cloud.google.com/> → create a project (for example `smartapply`).
2. **APIs & Services → Library** → search **Gmail API** → **Enable**.
3. **OAuth consent screen** (now called *Google Auth Platform*): choose **External**, fill in app name and your email.
4. **Data Access / Scopes** → **Add or remove scopes** → under *Manually add scopes* paste
   `https://www.googleapis.com/auth/gmail.send` → Add → Update → Save.
5. **Audience / Test users** → **Add users** → add the Gmail address you will send from (required while the app is in *Testing* mode).
6. **Credentials → Create credentials → OAuth client ID** → type **Web application**.
   Under **Authorized redirect URIs** add exactly `http://localhost:8501/` → **Create**.
7. Copy the **Client ID** and **Client secret** into `.env` as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.
   Set `GOOGLE_REDIRECT_URI=http://localhost:8501/`, and put the output of `python -m scripts.generate_key` in `TOKEN_ENCRYPTION_KEY`.
8. Restart the app → **Step 3: Gmail & Job Details** → **Connect Gmail** → choose your account → *Continue* on the "Google hasn't verified this app" warning → **Allow**.

You return to the app with "Gmail connected". Good to know:

- In *Testing* mode Google expires the connection after **7 days**; just press Connect Gmail again.
- Only the Gmail addresses listed as Test users can connect.
- You can disconnect at any time from the Gmail card (Step 3 or Account & Settings); that also revokes the token at Google.

## 8. How to use the app

1. **Sign up / sign in.** Save the recovery code. (Refreshing the browser page signs you out; this is by design.)
2. **Step 1 - My Profile:** fill in the form and save. Required fields are marked.
3. **Step 2 - Upload Resume:** upload a PDF (up to 5 MB). Use **Preview** to check it; **Replace resume** swaps it for a new one.
4. **Step 3 - Gmail & Job Details:** connect Gmail (once), then enter *Company name*, *Job title*, *Recruiter email*, *Job description*. Missing or invalid values are reported and your typing is kept. **Save & continue to Step 4.**
5. **Step 4 - Generate & Send:** press **Generate Application Email**. Edit the subject and body, check the **Preview** tab, then **Send application** → **Confirm & Send**. Cancel at the confirmation sends nothing.
6. **Application History:** see every application and whether its email is *generated*, *sent* or *failed*. A failed send leaves the application as a draft so you can fix the problem and send again; a sent one can never be sent twice.

Use **Start New Application** on the dashboard for the next job, and **Log out** at the bottom of the sidebar when done.

## 9. Troubleshooting

| Problem | What to do |
|---|---|
| **"python" is not recognized** | Reinstall Python and tick *Add python.exe to PATH*, or try `py --version` and use `py -m venv .venv`. Open a **new** terminal afterwards. |
| **PowerShell: running scripts is disabled** (activation fails) | `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned`, then `.venv\Scripts\Activate.ps1`. Or use Command Prompt and `.venv\Scripts\activate.bat`. |
| **ModuleNotFoundError** (for example `streamlit`, `langchain_groq`, `pypdf`) | The venv is not active or packages are missing. Activate it (prompt shows `(.venv)`) and run `pip install -r requirements.txt`. |
| **"streamlit" is not recognized** | Same cause. Use `python -m streamlit run app.py` after activating the venv. |
| **Missing API key / "Groq key Missing" in Settings** | `.env` must be in the project root (same folder as `app.py`), named exactly `.env` (not `.env.txt`; in File Explorer enable *View → File name extensions*), contain `GROQ_API_KEY=gsk_...` with no quotes or spaces, and the app must be restarted. |
| **Groq errors** ("could not reach the AI", rate limit, invalid key, timeout) | Run `python -m scripts.check_llm`. Check the key at console.groq.com, your internet connection, and wait a minute if you hit the free-tier rate limit. Raise `LLM_TIMEOUT_SECONDS` on a slow network. |
| **OAuth error 400: redirect_uri_mismatch** | `GOOGLE_REDIRECT_URI` in `.env` and the *Authorized redirect URI* in Google must be identical, including `http://`, `localhost`, port `8501` and the trailing `/`. Open the app at `http://localhost:8501/` (not `127.0.0.1`). |
| **Error 403: access_denied / app not verified** | Add your Gmail address under *Audience → Test users*, then try again and click *Continue* on the warning. |
| **OAuth error: invalid_client / invalid_grant** | Re-copy the Client ID/secret without spaces; create a new client secret if needed; press Connect Gmail again. |
| **Gmail shows "Not connected" or "isn't available"** | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `TOKEN_ENCRYPTION_KEY` must all be set; restart the app; then press **Connect Gmail**. Reconnect every 7 days while the Google app is in *Testing*. |
| **Resume upload errors** | Only PDF files up to 5 MB. "doesn't look like a valid PDF" means the file is damaged or is not really a PDF. Scanned image-only PDFs may have no readable text: export a text PDF from Word/Docs. |
| **Database errors** ("could not open/save") | Close any other copy of the app, make sure the folder is writable and not full, and that `data/smartapply.db` is not open in another program. The database and its tables are created and upgraded automatically at start-up. Never delete `data/` unless you want to erase everything. |
| **Port 8501 is already in use** | Another copy is running: close its terminal (Ctrl+C), or run `streamlit run app.py --server.port 8502`. If you change the port, also change `GOOGLE_REDIRECT_URI` and the redirect URI in Google to match. |
| **Signed out after refreshing the page** | Expected: the sign-in lives in the browser tab's session. Sign in again; your data is kept. |
| **"Profile needed"** | Finish Step 1 and press **Save**. |

## 10. Security notes

- **No secrets in the code.** Keys come only from `.env` (ignored by Git). `.env.example` contains placeholders only. Never share `.env`.
- **Passwords** are stored only as salted scrypt hashes. Forgotten passwords are reset with the one-time recovery code, not by email.
- **Gmail tokens** are stored **encrypted** (key: `TOKEN_ENCRYPTION_KEY`) and never shown in the UI or logs. The app requests only the send permission.
- **Each account sees only its own** profile, resumes, applications and email history.
- **Nothing is sent without you.** Generating an email never sends it; sending needs a second, explicit confirmation; a sent application is locked.
- **Failed sends** are recorded (a category and a time only, never the email text or any server message).
- **Your data stays on your computer** in `data/` (SQLite database + uploaded resumes) and `logs/`. Do not share these folders. Only your profile/resume/job text is sent to Groq to write the email.
- The server listens on `localhost` only. If you ever host it elsewhere, read [`SECURITY.md`](SECURITY.md) and [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) first.

## 11. Run the app, run the tests

Start (venv active, project folder): 

```powershell
streamlit run app.py
```

Open **http://localhost:8501/**. Stop with `Ctrl+C` in the terminal.

Run the automated tests (they use a temporary database, no network, and send no real email):

```powershell
python -m unittest discover -s tests
```

## 12. Developer information

- **Stack:** Python 3.11+, Streamlit, LangChain (`langchain-core`, `langchain-groq`), Groq (`llama-3.3-70b-versatile`), SQLite, `pypdf`, `cryptography`, Gmail API via OAuth 2.0 (PKCE).
- **Database:** `data/smartapply.db` is created and upgraded automatically; upgrades are additive, so existing accounts and records are kept when you update the app.
- **Docs:** [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/SECURITY_AND_PRIVACY.md`](docs/SECURITY_AND_PRIVACY.md), [`docs/SETTINGS_GUIDE.md`](docs/SETTINGS_GUIDE.md), [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).
- **Developer:** add your name, email and GitHub link here before publishing.
