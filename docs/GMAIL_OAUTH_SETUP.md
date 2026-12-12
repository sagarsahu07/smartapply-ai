# Gmail sign-in setup (Google OAuth)

With Gmail sign-in, **each user connects their own Gmail account in Settings**. Nobody creates an App Password or enters
SMTP details. SmartApply sends as that user's Gmail address to the recruiter address entered for each application,
and only after the user clicks **Confirm & Send**.

> **Status.** The OAuth code is covered by tests that mock Google completely (state, PKCE, token exchange, refresh, revoke,
> Gmail send success/failure). It has **not** been run against real Google. Expect to debug first contact, and read
> [What is and isn't ready](#what-is-and-isnt-ready) before deploying anywhere public.

## What SmartApply asks Google for

| Scope | Why | Sensitivity |
|---|---|---|
| `https://www.googleapis.com/auth/gmail.send` | Send email as the user. **No permission to read the mailbox.** | Sensitive (see verification below) |
| `openid`, `email` | Learn the verified Gmail address so Settings can show it and sending can be checked against it. | Basic profile scopes |

SmartApply never sees the Google password. Google's page handles sign-in; SmartApply receives a one-time code and exchanges it
(with a PKCE proof and the client secret, server-side) for tokens.

## Facts checked against Google's documentation

Checked in this session against Google's own pages:
- `gmail.send` is listed as a **sensitive** scope on Google's Gmail API scopes page (not "restricted").
- While the OAuth consent screen's publishing status is **Testing**, refresh tokens **expire after 7 days** (stated in Google's developer docs).

Reported by third-party sources and from general knowledge. **Confirm each in the Google Cloud Console before relying on it:**
- Testing mode is limited to about 100 test users, and unverified apps show a "Google hasn't verified this app" warning.
- Redirect URIs must match exactly (scheme, host, port, path, trailing slash), must be `https` except for `localhost`, and can't use wildcards.
- A refresh token can also stop working if the user revokes access, changes their Google password (for Gmail scopes), or doesn't use it for about 6 months.
- Gmail has daily sending limits (a few hundred per day for ordinary accounts). Check Google's current Gmail sending-limit page.

Google renames console pages from time to time (for example "OAuth consent screen" now appears under "Google Auth Platform":
Branding / Audience / Data Access / Clients). Use the names below as a guide.

## 1. Create a Google Cloud project

1. Open https://console.cloud.google.com/ and sign in with the Google account that will own the app.
2. Project picker → **New project** → name it (for example `smartapply`) → **Create**. Select it.

## 2. Enable the Gmail API

**APIs & Services → Library → Gmail API → Enable.** (If sending later fails with "Gmail API isn't enabled", this step is missing.)

## 3. Configure the OAuth consent screen

1. **APIs & Services → OAuth consent screen** (or **Google Auth Platform → Branding / Audience**).
2. User type / audience: **External** (anyone with a Google account) or **Internal** (only if you have a Google Workspace organization).
3. Fill in the app name, user support email and developer contact email.
4. **Data access / Scopes → Add or remove scopes:** add `.../auth/gmail.send` (and `openid`, `.../auth/userinfo.email`).
   Add nothing else; SmartApply doesn't need more.
5. **Test users:** while the app is in **Testing**, add every Gmail address that will connect (including your own test account).
   Only listed addresses can sign in.

## 4. Create a Web application OAuth client

1. **APIs & Services → Credentials → Create credentials → OAuth client ID.**
2. Application type: **Web application** (not "Desktop app").
3. **Authorized redirect URIs → Add URI** and enter the app's own address exactly:
   - Local: `http://localhost:8501/`  (note the trailing slash)
   - Production later: `https://your-domain.example/`
4. **Create**, then copy the **Client ID** and **Client secret**. Never commit them or paste them into chats.

Why the app's own address? Streamlit has no custom routes, so Google sends the browser back to SmartApply's root page with
`?code=...&state=...`. `app.py` handles that on load, finishes the connection, removes the parameters from the URL and opens Settings.
The unfinished sign-in is looked up in the database by a hashed state (the browser session is gone by then), so the link works
once and expires after 10 minutes.

## 5. Configure `.env`

```powershell
copy .env.example .env
python -m scripts.generate_key
```

Put the printed key into `.env` and fill in the rest:

```text
GOOGLE_CLIENT_ID=<your client id>
GOOGLE_CLIENT_SECRET=<your client secret>
GOOGLE_REDIRECT_URI=http://localhost:8501/
TOKEN_ENCRYPTION_KEY=<output of scripts.generate_key>
EMAIL_PROVIDER=auto
```

- `GOOGLE_REDIRECT_URI` must be **identical** to a redirect URI you registered. A mismatch gives Google's `redirect_uri_mismatch` error.
- `TOKEN_ENCRYPTION_KEY` encrypts the saved Gmail tokens (Fernet). If you lose it, saved connections can't be read and users must reconnect.
  To rotate, put the new key first and keep the old one after a comma: `NEWKEY,OLDKEY`.
- `EMAIL_PROVIDER`: `auto` (connected Gmail if there is one, else SMTP if configured), `gmail_oauth`, or `smtp`.
- Restart Streamlit after changing `.env`. Never commit `.env`.

## 6. Run and test locally with a test Gmail account

```powershell
pip install -r requirements.txt
python -m unittest discover -s tests -v      # mocked; sends nothing
streamlit run app.py
```

1. Open **Settings → Gmail**. It should say "Not connected" with a **Connect Gmail** button (if it says "not configured", the
   message lists which variables are missing).
2. **Connect Gmail → Continue to Google.** Sign in with a **test user** account. In Testing mode Google shows
   "Google hasn't verified this app": choose **Advanced → Go to (app) (unsafe)**; that is expected for your own app.
3. Approve the send-email permission (keep it ticked). You land back in Settings with "Gmail connected as ...".
4. **Test Gmail connection** (refreshes the token, sends nothing).
5. Create an application addressed to **your own second email address**, generate or write the email, then **Send Application →
   Confirm & Send**. The confirmation shows `From: <your Gmail> (Gmail)`.
6. **Disconnect Gmail** revokes access at Google and deletes the saved tokens. You can also remove SmartApply at
   https://myaccount.google.com/permissions.

## 7. Production deployment (not ready yet; see below)

When the multi-user requirements below are met:
1. Serve the app over **HTTPS** on your domain (reverse proxy such as nginx/Caddy; Streamlit itself doesn't terminate TLS here).
2. Add `https://your-domain.example/` as an authorized redirect URI and set `GOOGLE_REDIRECT_URI` to exactly that.
3. Provide secrets (client secret, encryption key) through your host's secret store or environment, not files in the repository.
4. Remove the `address = "localhost"` restriction in `.streamlit/config.toml` only as part of that deployment.
5. Move the database/storage to something suited to several users and back it up (SQLite on one machine is single-writer).

## 8. Google's verification and its limits

- In **Testing**, only your listed test users can connect, and refresh tokens expire after **7 days**, so users must reconnect weekly
  (SmartApply shows "Reconnect needed" when Google rejects the saved token).
- To let any Google user connect without a warning, you must **publish** the app and complete **OAuth app verification** because
  `gmail.send` is a sensitive scope. Google typically asks for: a verified domain, a public homepage and privacy policy, a clear
  explanation of why each scope is needed, and a demo of the sign-in flow. Review Google's current checklist in the console before applying.
- Publishing without verification leaves the "unverified app" warning and a low user cap.
- Because SmartApply stores users' Gmail tokens, your privacy policy must say so, and you become responsible for protecting them.

## What is and isn't ready

**Implemented and tested with mocks (single user, local):** authorization URL with state + PKCE (S256); state stored hashed and
single-use with a 10-minute expiry; code exchange; ID-token claim checks; send-permission check; Fernet-encrypted token storage
bound to the owning user; automatic refresh; revoked/expired handling with a clear reconnect message; disconnect with revoke;
profile reset also revokes and deletes; Gmail API sending with error mapping; failed sends stay Draft; sender and recipient checks;
SMTP kept as an optional provider; log redaction of Google credentials.

**Not ready: a public, multi-user deployment.** SmartApply still has **no login**, and every page and service defaults to one local
user. The OAuth code itself is per-user (tokens, state and sending all take a user id and never mix users, and tests check this), but a
public site would let every visitor act as that one user, including sending from the connected Gmail account. So the app **refuses to
start a Gmail connection on any non-localhost address** until real authentication exists. To make it multi-user, someone must:
1. authenticate visitors (for example Streamlit `st.login` / OIDC or a reverse-proxy auth layer);
2. return that user's id from `core/identity.py: current_user_id()`;
3. pass that id to every service call instead of the `LOCAL_USER_ID` default (profile, resumes, applications, drafts, follow-ups, dashboard);
4. then return `True` from `multi_user_ready()`;
5. move to a multi-user database and storage, and re-test isolation.

**Not verified:** anything against real Google; the Streamlit pages in a real browser (the callback handler is tested against a fake
`streamlit` module only); Windows; Google's verification process.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `redirect_uri_mismatch` on Google's page | `GOOGLE_REDIRECT_URI` differs from the registered URI (check `http` vs `https`, port, trailing slash). Fix one of them; restart the app. |
| "Access blocked: ... has not completed the Google verification process" / "Error 403: access_denied" | Your Google account isn't a **test user**. Add it under the consent screen's test users. |
| Settings says "Gmail sign-in not configured" | Variables listed in the message are missing from `.env`. Restart after editing. |
| "TOKEN_ENCRYPTION_KEY isn't a valid Fernet key" | Generate one with `python -m scripts.generate_key` (44 characters). |
| "Google didn't return a refresh token" | Remove SmartApply at https://myaccount.google.com/permissions and connect again. |
| "Reconnect needed" after about a week | Testing mode expires refresh tokens after 7 days. Reconnect, or publish and verify the app. |
| "Gmail was not connected because the permission to send email wasn't granted" | The send checkbox was unticked on Google's consent page. Connect again and leave it ticked. |
| Send fails with "Gmail API isn't enabled" | Enable the Gmail API for the project (step 2). |
| "Connecting is blocked" / mentions "no user login" | The redirect address isn't localhost. See "Not ready" above. |
| Request timed out when sending | The email may or may not have been sent. Check your Gmail **Sent** folder before retrying. |
