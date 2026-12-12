# Deployment guide

SmartApply AI has **per-user accounts (email + password) but no HTTPS and no login that survives a page reload**, and was built and tested for local use. That decides how it can be deployed. Read
[What is and is not supported](#what-is-and-is-not-supported) before choosing a setup.

## What is and is not supported

| Setup | Status | Notes |
|---|---|---|
| **A. On your own computer** (`streamlit run app.py`) | Supported. This is what the app is designed for. | Binds to `localhost`. Nobody else can reach it. |
| **B. On a private machine you reach through an SSH tunnel or VPN** | Supported in design, not tested by the authors. | The app still binds to `localhost` on that machine; you forward the port. No config change. |
| **C. In a container on your own computer** | Example only, **not tested** (no container runtime was available while this guide was written). | See [Container example](#container-example-untested). Publish the port to `127.0.0.1` only. |
| **D. Public internet or shared hosting** (Streamlit Community Cloud, Render, Heroku, a public VPS ...) | **Not supported. Do not do this.** | See [Why not public hosting](#why-not-public-hosting). |

## Why not public hosting

- **Passwords would cross the network unencrypted** without HTTPS, and anyone can create an account on a public address and
  use the shared AI key and SMTP settings you configured in `.env`.
- **Gmail sign-in is deliberately refused on public addresses.** The app rejects a non-local `GOOGLE_REDIRECT_URI`
  because every visitor would share one Gmail connection.
- **The data lives in local files** (a SQLite database and your PDF resumes). Many hosting platforms have a temporary
  disk that is wiped on every restart or deploy, and SQLite must not be shared by several app instances.
- Google requires **app verification** for the `gmail.send` scope before ordinary users can connect (see
  [`GMAIL_OAUTH_SETUP.md`](GMAIL_OAUTH_SETUP.md)).

Making public hosting safe still needs HTTPS, a hardened persistent session, e-mailed password reset, abuse limits and an
independent security review. That work is not done. Putting an authenticating reverse proxy in front of the current app (for example OAuth2 Proxy, Authelia or
Cloudflare Access) would keep strangers out, but it is **not tested here and not supported**: you would still have a
single shared user, HTTPS to arrange, and a persistent disk to provide.

## Before any deployment: checklist

1. `pip install -r requirements.txt` completes without errors in a clean virtual environment.
2. `python -m unittest discover -s tests` passes (the tests never touch real services or your real `data/` folder).
3. `.env` exists, was created from `.env.example`, and is **not** in any repository, image or backup you share.
4. `TOKEN_ENCRYPTION_KEY` was generated with `python -m scripts.generate_key` and is stored somewhere safe.
5. Open **Settings** and run the AI and email connection tests. Then send one test application to **yourself**.

## Configuration

All settings are environment variables, normally read from the `.env` file in the project root. The full table is in the
[README](../README.md#environment-variables). In a deployment:

- Provide them through the platform's secret mechanism or an env file that stays out of version control. **Never bake
  `.env` into a container image or commit it.**
- **Keep `TOKEN_ENCRYPTION_KEY` stable.** It encrypts the saved Gmail tokens. If it is lost or changed, nothing is
  corrupted: Settings shows "Reconnect needed" and you sign in with Google again. To rotate it, put the new key first in a
  comma-separated list and keep the old one after it until you have reconnected.
- `LOG_LEVEL`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` and `SMTP_TIMEOUT_SECONDS` are optional tuning values.

## Data, backups and upgrades

Everything the app stores is in two folders next to `app.py`:

| Folder | Contents | Back it up? |
|---|---|---|
| `data/` | `smartapply.db` (+ `-wal`/`-shm` files while running) and `resumes/` (your uploaded PDFs) | **Yes.** |
| `logs/` | `smartapply.log`, rotated at about 1 MB, 3 old copies kept. Secrets are redacted before they are written. | Optional. |

- **Back up:** stop the app, then copy the whole `data/` folder. (Copying only the `.db` file while the app runs can miss
  recent changes that are still in the `-wal` file.)
- **Restore:** stop the app, replace `data/` with the backup, start the app.
- **Upgrade:** stop the app, back up `data/`, replace the code (keep your `.env` and `data/`), run
  `pip install -r requirements.txt`, start the app. Database upgrades only add tables, columns and indexes, and run
  automatically on start.
- **Start fresh:** stop the app and delete `data/`. This erases your profile, resumes and applications.
- Files and folders are created owner-only (folders `0700`, database `0600`) where the operating system supports it.

## Option B: private machine with an SSH tunnel

On the machine that runs the app, start it normally (it listens on `localhost:8501`). On your own computer:

```bash
ssh -L 8501:localhost:8501 you@your-server
```

Then open `http://localhost:8501` locally. For Gmail sign-in, register `http://localhost:8501/` as the redirect URI, because
the browser really is on `localhost`. Use `tmux`/`screen` or a service manager to keep the app running on the server.

## Container example (UNTESTED)

> **Not verified.** The authors could not build or run a container image. Treat the files below as a starting point and
> check them yourself. The important safety rules are in the comments.

`Dockerfile`:

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --create-home app && mkdir -p data logs && chown -R app:app /app
USER app
EXPOSE 8501
# Inside a container the app must listen on 0.0.0.0, so it is reachable through the published port.
# The command-line flag overrides `address = "localhost"` in .streamlit/config.toml.
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501"]
```

`.dockerignore` (keeps secrets and personal data out of the image):

```
.env
.venv
data
logs
__pycache__
*.pyc
tests
```

Build and run, publishing the port **to `127.0.0.1` only** so that nobody else on your network can reach it:

```bash
docker build -t smartapply .
docker run --rm -p 127.0.0.1:8501:8501 --env-file .env \
  -v smartapply-data:/app/data -v smartapply-logs:/app/logs smartapply
```

Do **not** publish with `-p 8501:8501` (all interfaces) or put it on a public address: see
[Why not public hosting](#why-not-public-hosting).

## Health and troubleshooting

- Streamlit serves a built-in health check at `/_stcore/health` (not verified against this app).
- Application logs: `logs/smartapply.log`. Browser error details are intentionally hidden (`showErrorDetails = "none"`).
  For local debugging only, set it to `"full"` in `.streamlit/config.toml` and set it back afterwards.
- Common problems and fixes: the [README troubleshooting table](../README.md#troubleshooting).

## What has and has not been verified

| Item | Status |
|---|---|
| Service layer, validation, security and reliability behaviour | Covered by the automated test suite (mocked external services). |
| Running the real Streamlit app, real browser behaviour | **Not verified** (dependencies could not be installed in the authoring environment). |
| Real Groq, real Gmail/Google sign-in, real SMTP | **Not verified** (needs your keys and accounts). |
| Container build and run, reverse-proxy setups | **Not verified.** |
| Windows, macOS | **Not verified** (development and tests ran on Linux). |
