# Demo guide (3–5 minutes)

## Before you start

- Run the app once yourself first: the Streamlit pages have not been exercised in the recovered copy, so rehearse before an audience.
- Use **fake candidate data** and a **test resume PDF** with no real personal details.
- Use a test mailbox you control as the "recruiter" address. **Never send a real application during a demo.**
- Start from a clean state (delete `data/` while the app is stopped) or use a separate copy of the project.
- Confirm **Settings** shows Groq and SMTP as configured. Sending is only needed if you choose to send to your own test address.

## Script

| # | Show | Say | Concept it demonstrates |
|---|---|---|---|
| 1 (15 s) | Dashboard empty state | "Applying by email is repetitive, and generic AI emails can invent experience. This tool keeps facts grounded and a human in control." | Problem framing |
| 2 (20 s) | **My Profile**: saved profile, skills as tags | "I enter my details once; they feed every application." | Structured data, validation, SQLite persistence |
| 3 (30 s) | **Resumes**: two resumes, one Primary, a Parsed badge; open one to show extracted skills/projects | "Each resume is separate, parsed once, and cached by file hash. Re-uploading the same PDF is detected." | Multiple resumes, SHA-256 caching, parsing pipeline |
| 4 (25 s) | **Step 3 (Gmail & Job Details)**: fill company/role/email, paste a short job description, pick a resume (then Step 4 generates the email) | "The resume is stored by id, so changing the primary later never changes this application." | Data integrity, application–resume relationship |
| 5 (35 s) | **Dashboard → Recent applications → Open → Analyze Job Description**; show required/preferred skills and match with "not found in provided profile/resume" | "Extraction is grounded in the job text; matching is deterministic, no LLM, and the score is an estimate." | Grounding, deterministic matching |
| 6 (30 s) | **Generate Application Email** | "One model call with only relevant facts. The greeting, signature and attachment line come from code." | Prompt design, context selection |
| 7 (30 s) | Edit tab → change a sentence → Save; show the warning banner if sentences were removed | "A guard removes claims not in my data. Edits never call the AI." | Hallucination reduction, human in the loop |
| 8 (25 s) | Click **Send Application** → show the confirmation panel → **Cancel** (or send to your own address) | "Two-step confirmation; the saved text is sent exactly; Sent is recorded only after the mail server accepts it." | Safe side effects, atomic status update |
| 9 (25 s) | **Dashboard → View all**: search, filter, status card (change to Interview) | "Statuses are user-managed except Sent; the sent date never changes." | State rules, SQL search/filter |
| 10 (20 s) | **Dashboard** and **Follow-ups** | "Counts come from one aggregation query. Follow-ups are plain date arithmetic: day 7 and 14, max two. AI runs only when I click Generate." | Analytics, no background automation |
| 11 (30 s) | Architecture sketch (README diagram) | "Pages → services → repositories; AI calls isolated in chains; everything verified before it reaches the user." | Layering, trade-offs, limitations |

To show a follow-up without waiting 7 days, explain the timing rules and the "Coming up" group; don't edit the database during a demo.

## What to be ready to say about limits

Local single-user, no login or encryption, Groq receives resume/job text during AI actions, no OCR, the service layer has mocked tests but the UI and real providers are still being verified.
