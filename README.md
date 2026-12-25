# Attendance Bot (WhatsApp Cloud API + FastAPI + Google Sheets)

> **Sanitised reference implementation.** This is a public copy of a private client project. Client, product and people names, hosts, keys and all data are replaced with made-up values; no client data, screenshots or source files are included. Git history starts fresh.


Employees message one WhatsApp number → a WhatsApp Flow form opens → they pick **Late arrival / Early leave / Absent / Comp off / Other issue** for **today** and fill in the details → the backend logs it in Google Sheets, works out the employee's day in the month tab (e.g. `Dec 26`), replies with a confirmation, and emails the HODs and HR instantly. Reports go out daily at 9:00 PM, weekly on Saturday at 9:05 PM and monthly on the last day at 9:30 PM (IST).

```
Employee ──WhatsApp──► Meta Cloud API ──webhook──► FastAPI (this repo) ──► Google Sheet (Employees / Log / "Dec 26" month tabs)
                                                                       └► SMTP (Workspace) ─► HOD / HR / employee emails
```

## Files
| File | Purpose |
|---|---|
| `main.py` | Webhook (`GET/POST /webhook`), `/admin/daily`, `/admin/weekly`, `/admin/monthly`, scheduler |
| `attendance.py` | Validation, logging, working out the day, confirmation text, instant alerts, reports |
| `store.py` | Google Sheet access (Employees and Log tabs are created on first start, month tabs on first entry) |
| `mailer.py` | SMTP email |
| `whatsapp_client.py` | Flow (form) message, text replies |
| `flow_builder.py` → `flow/attendance.json` | Flow JSON (all report types), generated from `config.TYPES` |
| `create_flow.py` | Create / update / publish the Flow via the Graph API |
| `demo_reports.py` | Send a report now to chosen HODs only (format check / demo) |
| `intro.py` | Intro WhatsApp message to new employees |
| `daily_brew.py` | 9:00 AM Daily Brew WhatsApp (latest article title) |

---

## 1. Meta configuration (you already have: app, system user, phone number + app assigned, token)

1. **Token permissions:** the system-user token must include `whatsapp_business_messaging` and `whatsapp_business_management`. It should be set to never expire. Business Settings → System users → Generate token.
2. **IDs:** WhatsApp Manager → Phone numbers gives `PHONE_NUMBER_ID`. Business Settings → Accounts → WhatsApp accounts gives `WABA_ID`.
3. **Register the number** (only if its status isn't "Connected"):
   ```bash
   curl -X POST "https://graph.facebook.com/v21.0/$PHONE_NUMBER_ID/register" \
     -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"messaging_product":"whatsapp","pin":"<6-digit 2FA pin>"}'
   ```
4. **Subscribe your app to the WABA.** This is easy to miss. Without it, no webhooks arrive:
   ```bash
   curl -X POST "https://graph.facebook.com/v21.0/$WABA_ID/subscribed_apps" -H "Authorization: Bearer $TOKEN"
   ```
5. **Deploy this service first** (section 3). Meta verifies the webhook URL immediately.
6. **Webhook:** developers.facebook.com → your app → WhatsApp → Configuration:
   - Callback URL: `https://<your-domain>/webhook`
   - Verify token: same value as `WEBHOOK_VERIFY_TOKEN`
   - Webhook fields → **Subscribe to `messages`**
7. **App secret:** App settings → Basic → App secret goes into `APP_SECRET`. The service uses it to verify webhook signatures.
8. **App mode → Live:** in Development mode, only app admins, developers and testers get webhooks. Going Live needs a Privacy Policy URL in App settings → Basic.
9. **Create the Flow:**
   ```bash
   python create_flow.py create             # creates the form, prints FLOW_ID
   ```
   Put `FLOW_ID` in `.env` with `FLOW_MODE=draft` and test. When everything works:
   ```bash
   python create_flow.py check              # validation_errors should be empty
   python create_flow.py publish            # then set FLOW_MODE=published
   ```
   The form has two screens: pick the type, then only that type's fields (a Switch on the chosen type).
   Every report is for today (the date is shown, not picked). Late arrival / Early leave: hour, minute and AM/PM,
   pre-filled with the current time; late arrival must be after 10:00 AM. Absent: full or half day.
   Absent and Other issue require a reason; for Comp off it is optional.
   The bot re-checks the rules after Submit and reopens the form with an explanation if something is wrong.
   A form sent on an earlier day is answered with today's form.
   A published flow can't be edited. To change it, run `python create_flow.py create` and replace `FLOW_ID`.
10. **Display name / business verification:** an unverified business has messaging limits. Start Meta business verification early, as the spec's rollout plan notes.

## 2. Google configuration
1. Google Cloud console → create a **service account** → download its JSON key as `service_account.json`. Enable the **Google Sheets API**.
2. Create the Sheet "Attendance Log" in the company Workspace (owned by HR or IT). **Share it with the service account email as Editor.** Put the sheet ID from the URL in `GOOGLE_SHEET_ID`.
3. Start the service once. It creates the `Employees` and `Log` tabs with headers. HR then fills in **Employees**:
   `Phone | Emp ID | Name | Email | Department | HOD Name | HOD Email | HOD Phone | Active`
   (columns are read by header name, so order doesn't matter). An employee with two HODs gets both, comma-separated
   in the same order in HOD Name / HOD Email / HOD Phone (e.g. `Alex Rivera, Sam Taylor`): both get the emails. A number in **HOD Phone** can send `status`
   on WhatsApp to get today's team status (`Name : Late / Early leave / Comp off / Absent / Other issue - reason`).
   Numbers in `STATUS_ALL_PHONES` (`.env`) get the whole company's status instead (long replies are split into several messages).
   Phones are matched on the last 10 digits. `Active = No` blocks leavers. Changes are picked up within 5 minutes, and immediately for unknown numbers.
4. **Email:** create a Workspace mailbox (e.g. attendance@). Turn on 2-Step Verification, create an **App Password**, and set the `SMTP_*` values. Or use Workspace SMTP relay (`smtp-relay.gmail.com`).

## 3. Deploy
```bash
cp .env.example .env              # fill in values
python flow_builder.py            # optional: regenerate the Flow JSON after editing config.TYPES
docker compose up -d --build
```
- Requires **public HTTPS** (Cloud Run, VM + Nginx/Caddy, Render, etc.). For local testing: `ngrok http 8010`.
- **Run exactly one instance / one worker.** The scheduler runs in-process, so more than one would send duplicate reports. On Cloud Run, set min = max instances = 1 and turn on "CPU always allocated", or set `ENABLE_SCHEDULER=false` and call `/admin/daily`, `/admin/weekly` and `/admin/monthly` from Cloud Scheduler.
- Health check: `GET /health`

## 4. Test
```bash
curl "https://<domain>/webhook?hub.mode=subscribe&hub.verify_token=<VT>&hub.challenge=ok"   # -> ok
# Re-send a report (sends to every HOD and HR, monthly also to employees):
curl -X POST "https://<domain>/admin/daily?key=<API_SECRET>&date=2026-12-01"
curl -X POST "https://<domain>/admin/weekly?key=<API_SECRET>&date=2026-12-05"
curl -X POST "https://<domain>/admin/monthly?key=<API_SECRET>&month=2026-12"
```
Then send "Hi" to the number from a phone listed in the Employees tab.

## How a day is worked out (month tab)
The Log tab keeps every submission. The month tab (`Dec 26`) has one row per employee per day
(`Date | Emp ID | Name | Department | Type | Time | Reason`), rewritten after each submission; Other issue gets its own row.
HR and HODs may edit it; all reports and the HOD `status` reply read from it.

- The latest Late arrival / Early leave / Absent of the day counts.
- Absent (full day) or Comp off: nothing else (except Other issue) can be added that day, and they can't be added
  after Late arrival, Early leave or Absent (half day). The employee is told to contact their HOD or HR.
- Late arrival + Early leave, hours from arrival to leaving: under 4.5 h → Absent; 4.5 to under 6 h → Half day;
  6 to under 8 h → Late arrival, Early leave; 8 h or more → Late arrival.
- Early leave without Late arrival: before 2:00 PM → Absent; 2:00 to 3:30 PM → Half day, Early leave; after → Early leave.
- With Absent (half day): Half day, Late arrival / Half day, Early leave (Absent if the rules above give Absent).
- When a rule marks the day (Absent, Half day, under 8 h) the WhatsApp confirmation and the HOD/HR email say so.

## Intro message to new employees (`intro.py`)
- Every minute the bot reads the Employees tab. An active employee with an empty **Intro sent** cell gets the
  `INTRO_TEMPLATE` WhatsApp template (placeholder = first name) 5 minutes after first appearing.
- The cell then shows `Sent <time> (<phone>)`, or `Failed: <reason> <time> (<phone>)` if sending failed 3 times or
  Meta reported it as not delivered. **Clear the cell to send it again.**
- A changed phone number (different from the one in the cell) gets the intro again. Inactive employees never get it.
- When the column was added, everyone already in the tab was marked `Already introduced (<phone>)`.
- MARKETING templates are sent through the Marketing Messages API, other categories through the normal messages API.
  To switch template, change `INTRO_TEMPLATE` in `.env` and restart.

## Daily Brew (`daily_brew.py`)
- Every day at 9:00 AM the bot reads the latest article from `BREW_URL` and sends the `BREW_TEMPLATE` WhatsApp
  template ({{name}} = first name, {{title}} = article title) to everyone with **Daily Brew = Yes** in the Employees
  tab, also if Active = No (set Daily Brew to No for leavers). New joiners are not added automatically.
- Sent only if the latest article is published and dated today. Each article goes to each person once
  (`./data/daily_brew.json`); a second run only sends to anyone missed.
- `BREW_REPORT_TO` gets an email after every run: how many were sent and who failed, or why nothing was sent.
- Send now: `curl -X POST "https://<domain>/admin/brew?key=<API_SECRET>"` (add `&force=1` to send to everyone again).

## Emails
- Instant, to each HOD and HR: Absent, Late arrival, Early leave, Comp off, Other issue.
- Weekly / monthly summaries count days per type; Days off = Absent + Comp off + 0.5 × Half day.
  Comp off replaced Work from home in Dec 2026; old "Work from home" rows are listed but not counted.
- Daily 9:00 PM: today's rows (HODs: their team, HR: everyone). Weekly Saturday 9:05 PM: Monday to Saturday.
  Monthly, last day 9:30 PM: to HODs, HR and every employee who has entries (their own month).
  Nobody gets an empty report. Reports go to the HODs currently in the Employees tab.
- Employees with no HOD email are logged as `HOD notified = No HOD email`; HR still gets their emails.
