# Settings page kaise use karein (Hinglish guide)

Is guide mein: Settings page ke har hisse ka matlab, email bhejne ke **do tareeke** (Gmail sign-in ya SMTP), aur step-by-step setup.

> **Yaad rakhein:** Gmail sign-in aur email sending abhi tak sirf mock tests se check hui hai, asli Google/Gmail ke saath nahi.
> Pehli baar hamesha **apne hi doosre email address** par test karein, kisi recruiter ko nahi.

## 1. Sabse pehle: "Not connected" ka matlab kya hai?

Settings page ke **Security & privacy** card mein yeh rows dikhti hain:

| Row | Matlab | Kahan se theek hoga |
|---|---|---|
| **Gmail connection: Not connected** | Abhi koi Gmail account jud nahi hua | Gmail card (Step 3 ya Settings page) → *Connect Gmail* (Tareeka A) |
| **SMTP settings (optional): Not configured** | `.env` file mein SMTP details nahi hain | `.env` file (Tareeka B). **Optional hai**, agar Gmail sign-in use kar rahe ho to zaroori nahi |
| **Groq API key: Missing / Configured** | AI (email likhne wala) ke liye key | `.env` mein `GROQ_API_KEY` |

**Settings page par password ya key type nahi hoti.** Saari secret cheezein sirf `.env` file mein jaati hain (taaki screen par kabhi na dikhein). Page sirf status batata hai aur connect/test/disconnect buttons deta hai.

## 2. Do tareeke: kaunsa chunein?

| | **Tareeka A: Gmail sign-in** | **Tareeka B: SMTP (App Password)** |
|---|---|---|
| Setup time | ~15 min (Google Cloud ek baar) | ~3 min |
| Kya chahiye | Google Cloud project + OAuth client | Gmail par 2-Step Verification + App Password |
| Password | Kabhi nahi dena padta | App Password `.env` mein rakhna padta hai |
| Kiske liye | Dusre log bhi apna Gmail jodein (future) | **Sirf aap apne laptop par** use kar rahe ho to sabse aasan |

Dono ek saath set kar sakte ho. `EMAIL_PROVIDER=auto` (default) ka matlab: **Gmail connected hai to wahi use hoga, nahi to SMTP.**

### `.env` file kahan hai aur kaise banayein
1. Project folder (jahan `app.py` hai) mein PowerShell kholein.
2. `copy .env.example .env`
3. `notepad .env` se kholkar edit karein. File ka naam exactly `.env` hona chahiye (`.env.txt` nahi; Windows extension chhupa deta hai).
4. **Har baar `.env` badalne ke baad Streamlit band karke (Ctrl+C) dobara `streamlit run app.py` chalayein.**
5. `.env` kisi ko mat bhejein, GitHub par mat daalein.

## 3. Tareeka B: SMTP (sabse tez)

1. Google account → **Security** → **2-Step Verification** ON karein.
2. https://myaccount.google.com/apppasswords kholein, naam likhein `SmartApply`, **Create**. 16 akshar ka password milega (ek hi baar dikhta hai).
3. `.env` mein yeh bharein:
   ```text
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USERNAME=aapka-email@gmail.com
   SMTP_PASSWORD=sixteencharapppass
   SMTP_USE_TLS=true
   ```
   (Password mein spaces hata dein. Normal Gmail password **kaam nahi karega**.)
4. Streamlit restart karein. Settings → **SMTP (optional fallback)** card mein badge **"✓ SMTP configured"** dikhna chahiye.
5. **Test email connection** dabayein. Yeh sirf login check karta hai, **koi email nahi bhejta**.

Agar App Passwords option nahi dikhta: 2-Step Verification ON nahi hai, ya aapka account Workspace/school ka hai jahan admin ne band kiya hai, ya Advanced Protection ON hai. Tab Tareeka A use karein.

## 4. Tareeka A: Gmail sign-in

Poora detail: [`GMAIL_OAUTH_SETUP.md`](GMAIL_OAUTH_SETUP.md). Short mein:

1. https://console.cloud.google.com/ → naya project → **Gmail API** enable karein.
2. **OAuth consent screen**: External, app ka naam/email bharein, scope `gmail.send` jodein, **Test users** mein apna Gmail daalein.
3. **Credentials → OAuth client ID → Web application**. **Authorized redirect URI:** `http://localhost:8501/` (aakhri `/` samet, bilkul yahi).
4. `python -m scripts.generate_key` chalayein, jo key mile use `.env` mein `TOKEN_ENCRYPTION_KEY=` ke aage daalein.
5. `.env` mein bharein:
   ```text
   GOOGLE_CLIENT_ID=...apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=...
   GOOGLE_REDIRECT_URI=http://localhost:8501/
   TOKEN_ENCRYPTION_KEY=...
   ```
6. Streamlit restart → **Settings → Gmail card**: **Connect Gmail** → **Continue to Google →** (naye tab mein khulega).
7. Google ka warning aayega *"Google hasn't verified this app"*: **Advanced → Go to ... (unsafe)**. Yeh aapka apna app hai, isliye normal hai.
8. **Send email** wali permission tick rakhein → **Continue**. Wapas SmartApply Settings mein **"Gmail connected as ..."** dikhega.
9. **Test Gmail connection** dabayein (kuch bhejta nahi).

> Testing mode mein Google ka token **7 din** mein expire hota hai. Tab Settings mein "Reconnect needed" dikhega: **Reconnect Gmail** dabayein.

## 5. Settings page ke saare hisse

| Section | Kya karta hai |
|---|---|
| **Gmail (recommended)** | Gmail jodna, status, *Test Gmail connection*, *Disconnect Gmail* (Google se access bhi hata deta hai) |
| **SMTP (optional fallback)** | Sirf dikhata hai ki `.env` ki SMTP settings sahi hain ya nahi; *Test email connection* |
| **AI settings** | Groq model aur key ka status; *Test AI connection* |
| **Security & privacy** | Status rows (upar table) aur "kya kahan store/bheja jata hai" ka explanation |
| **Danger zone** | *Reset profile* (profile + saare resumes + Gmail connection delete) aur *Delete application history*. Dono undo nahi hote |

## 6. Email bhejne ka poora flow (jab setup ho jaye)

1. **My Profile** bharein, **Resumes** mein PDF upload karein.
2. **New Application**: company, recruiter ka email, role, (optional) job description.
3. Application kholein → **Generate Application Email** → padhein/edit karein → **Save Changes**.
4. **Send Application**: confirmation mein dikhega `From: aapka-gmail (Gmail)` aur recruiter ka address. Sab theek ho to **Confirm & Send**.
5. Status tabhi **Sent** hota hai jab Gmail/SMTP server email accept kar le. Fail hua to **Draft** hi rahega.
6. **Pehli baar:** recruiter ki jagah **apna doosra email** daalkar test karein.

Sending tab tak **blocked** rehti hai jab tak Gmail connected ya SMTP configured na ho (button disabled/error message).

## 7. Aam problems

| Dikhta hai | Kya karein |
|---|---|
| Gmail card: **"not configured"** | `.env` mein `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `TOKEN_ENCRYPTION_KEY` missing hain (message mein naam likhe hote hain). Bharke restart karein |
| `redirect_uri_mismatch` (Google page par) | `.env` ka `GOOGLE_REDIRECT_URI` aur Google Cloud mein daala URI **bilkul same** ho (`http`, port `8501`, aakhri `/`) |
| "Access blocked" / `access_denied` | Aapka Gmail **Test users** list mein nahi hai. Consent screen mein add karein |
| "Connecting is blocked / no user login" | Aap `localhost` ke alawa kisi web address par chala rahe ho. Abhi sirf `http://localhost:8501/` support hai |
| "TOKEN_ENCRYPTION_KEY isn't a valid Fernet key" | `python -m scripts.generate_key` ka output (44 akshar) daalein |
| SMTP: "didn't accept your username or password" | Normal password nahi, **App Password** daalein; `SMTP_USERNAME` poora email ho |
| Settings badlav ke baad bhi purana dikhta hai | `.env` badalne ke baad Streamlit **restart** zaroori hai |
| Send par "timed out" | Email chala gaya ho sakta hai. Dobara bhejne se pehle Gmail ka **Sent** folder dekhein |

## 8. Suraksha

- `.env` mein secret hain: kisi ko na dein, GitHub par na daalein.
- `TOKEN_ENCRYPTION_KEY` kho diya to saved Gmail connection padhe nahi jayenge; bas dobara **Connect Gmail** karna padega.
- Public internet par host mat karein: abhi login nahi hai, isliye Gmail connect `localhost` ke bahar roka gaya hai.
