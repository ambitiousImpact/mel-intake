# MEL intake

A small set of automations that feed **Ambitious Impact (AIM)'s** monitoring, evaluation &
learning (MEL) work from Slack and forwarded newsletters into Airtable, and push a weekly
summary to staff and the AIM community on Slack.

Everything runs on **GitHub Actions** on a schedule (no server, no always-on Mac needed).
Each job is a small self-contained Python script that talks directly to the **Slack Web
API**, the **Anthropic API** (Claude Sonnet 4.6, for summarisation), and the **Airtable Web
API**.

---

## If Aidan is unavailable: what stops, and what to do

**What stops:** all four jobs, once Aidan's Slack or Airtable account is closed. The summaries also stop if the prepaid Anthropic credit runs out. Until then, everything carries on by itself on GitHub.

**How you'd notice:** no Monday newsletter roundup in Slack, and red crosses in the [Actions tab](https://github.com/ambitiousImpact/mel-intake/actions). GitHub only emails Aidan about failed runs.

**What to do:** before his accounts are closed, make new versions of the three keys in [Secrets & config](#secrets--config) on a colleague's accounts, and paste them over the old ones in Settings → Secrets and variables → Actions. Leave the fourth secret there, `PRIVATE_ORGS`, as it is: it isn't tied to his accounts, and the jobs won't run without it. Then, in the Actions tab, run "MEL intake" and "Newsletter intake" to check they work. (The other two post to Slack as soon as you run them.)

**AIM staff:** for everything else he set up, see [what stops without him, and what to do](https://github.com/ambitiousImpact/aim-automations#if-aidan-is-suddenly-unavailable-what-stops-and-what-to-do). It's private, so if the link doesn't open, ask AIM's operations team for access to AIM's GitHub.

## The four jobs

| Job | Script | What it does | Schedule | Output |
|---|---|---|---|---|
| **Thread intake** | `mel_intake.py` | Captures charity-performance **Slack threads** people flag | Daily | 1 row per thread → **MEL Notes** table |
| **Newsletter intake** | `newsletter_intake.py` | Imports charity **newsletters** forwarded into #mel-intake | Daily | 1 row per newsletter → **Newsletter Intake** table |
| **Weekly digest** | `newsletter_digest.py` | Summarises the newsletters that came in since the last roundup, grouped by org | Mondays | One-line message + thread → **#aim-staff** and **#aim-community** (no undercover orgs) |
| **Coverage check** | `charity_newsletter_check.py` | Flags active charities we've had **no** newsletter from | Quarterly | DM → **Morgan Fairless** |

All four share one input channel (**#mel-intake**) and one Airtable base, and use the same
three keys. The first three also need the [private organisations](#private-organisations) list.

---

## How it works

```
                         #mel-intake  (Slack)
                          |                  \
        thread permalinks |                   \ forwarded-email posts (Slackbot)
                          v                    v
                   mel_intake.py         newsletter_intake.py
                   (fetch thread,        (read email body,
                    summarise)            summarise)
                          |                    |
                          v                    v
     Airtable: MEL Notes  <----   base   ---->  Airtable: Newsletter Intake
                                                    |                 |
                        newsletter_digest.py  <-----+                 |
                        (weekly, by org) --> #aim-staff, #aim-community|
                        charity_newsletter_check.py  <----------------+
                        (quarterly) --> DM Morgan (gaps vs Charities table)
```

- **Slack** is accessed directly via the Web API using a **long-lived user OAuth token**
  (`SLACK_USER_TOKEN`, an `xoxp-…` token from the "Mel intake" Slack app). It acts as Aidan,
  so it can read any thread/channel Aidan can see and post as him.
- **Summarisation** is Claude **Sonnet 4.6** via the Anthropic API.
- **Airtable** reads/writes go through the Web API with a personal access token.
- `mel_intake.py` doubles as the **shared library** — the other three scripts
  `import mel_intake` for its Slack, Airtable, and helper functions.

Authorisation is simply "who can post to #mel-intake": any thread link or forwarded
newsletter that lands there is processed, unless it mentions a
[private organisation](#private-organisations). No allowlist, no emoji trigger.

---

## Repo layout

```
mel_intake.py                     # thread intake + shared Slack/Airtable/Anthropic helpers
newsletter_intake.py              # newsletter -> Newsletter Intake table
newsletter_digest.py              # weekly digest -> #aim-staff, #aim-community
charity_newsletter_check.py       # quarterly coverage check -> DM Morgan
private_orgs.py                   # the private organisations check
test_private_orgs.py              # its tests: python3 -m unittest
test_newsletters.py               # tests of charity matching and what a roundup covers
requirements.txt                  # requests, anthropic, pypdf
.env.example                      # secret/config template (for local runs)
com.aidanalexander.melintake.plist# optional macOS launchd job for the thread bot (legacy)
state/state.json                  # thread-intake watermark (committed back by CI)
.github/workflows/
  mel-intake.yml                  # thread intake (daily)
  newsletter-intake.yml           # newsletter intake (daily)
  newsletter-digest.yml           # weekly digest (Mondays)
  charity-newsletter-check.yml    # coverage check (quarterly)
```

---

## Airtable (base `app6tmBJhcfCS7FLs`)

**MEL Notes** (`tblbtQqlp4z9uky47`) — one row per captured thread, deduped on **`Thread Key`**
(`<channel_id>:<parent_thread_ts>`):

| Field | Contents |
|---|---|
| `Thread Key` | dedup / merge key |
| `Thread URL`, `Channel`, `Date`, `Participants` | thread metadata |
| `Summary` | Claude MEL summary |
| `Focus` | short (<10-word) focus line |
| `Raw Messages` | cleaned, name-resolved transcript |
| `Captured By` | who pasted/forwarded the link |
| `Charity` | linked to the Charities table on a confident name match, else blank |

**Newsletter Intake** (`tblr8m5vdnya1PmzD`) — one row per newsletter, deduped on
**`Source Msg TS`** (the Slack message ts):

| Field | Contents |
|---|---|
| `Subject`, `Date`, `From` | email metadata |
| `What's covered` | a few concise bullets (Claude) |
| `Raw email` | full plain-text copy |
| `Email link` | the "view in browser" URL |
| `Slack link` | permalink to the source Slack message |
| `Organization` | linked to the Charities table on a confident match |

The **Charities** table (`tblSsWP0lp1fH9kk6`) is read-only here — used to link records and,
in the coverage check, to enumerate active charities (`Status = Active`).

---

## Secrets & config

Four secrets (names identical whether in a local `.env` or as GitHub Actions repo secrets):

| Secret | What |
|---|---|
| `SLACK_USER_TOKEN` | `xoxp-…` user token from the "Mel intake" Slack app |
| `ANTHROPIC_API_KEY` | for Claude Sonnet 4.6 summaries |
| `AIRTABLE_API_KEY` | Airtable PAT with `data.records:read` + `write` on the base |
| `PRIVATE_ORGS` | names to keep out of everything: see [Private organisations](#private-organisations). Locally, a file instead: `~/.aim-private/private-orgs.txt` |

Everything else (base/table IDs, channel IDs, model, schedules, lookback windows) has
sensible defaults baked into the scripts and can be overridden by env vars — see
`.env.example` for the full list (`SLACK_WORKSPACE`, `MEL_INTAKE_CHANNEL`,
`AIRTABLE_*_TABLE_ID`, `MEL_DIGEST_CHANNEL`, `MEL_MORGAN_USER_ID`,
`MEL_NEWSLETTER_LOOKBACK_DAYS`, `MEL_COVERAGE_LOOKBACK_DAYS`, `MEL_READ_PDFS`, etc.).

The **Slack app** ("Mel intake", api.slack.com/apps) uses **user-token scopes**:
`channels:history`, `groups:history`, `channels:read`, `groups:read`, `users:read`,
`chat:write`, `files:read`, and `files:write` (added Nov 2026 so the digest can attach
PDFs; without it the roundup still posts, the run goes red and the log says
`missing_scope`). The token is long-lived (rotation off).

---

## Deployment — GitHub Actions (primary)

Repo: **github.com/ambitiousImpact/mel-intake** (public; secrets stay hidden), in AIM's GitHub organisation
so colleagues can share ownership. It moved there from Aidan's own account on 2026-12-09.

1. The four secrets are set under **Settings → Secrets and variables → Actions**.
2. Each job has its own workflow (see the repo layout). They run on cron and can also be
   run on demand: **Actions tab → pick the workflow → Run workflow**.
3. Schedules (cron is **UTC**; `TZ=Europe/London` is set so any date logic uses London time):
   - **Thread intake** — `mel-intake.yml`, 09:00 + 13:00 (once-a-day guard + Saturday skip
     in code; second fire is a safety net). Commits `state/state.json` back to the repo so
     the watermark persists across runs.
   - **Newsletter intake** — `newsletter-intake.yml`, 08:00 daily. Stateless: it skips any
     newsletter that already has a summary in Airtable, so each one is summarised once, and
     the 14-day lookback is how long a failed one keeps being retried.
   - **Weekly digest** — `newsletter-digest.yml`, Mondays 08:00. It runs the newsletter
     intake first, because GitHub starts jobs late and in any order.
   - **Coverage check** — `charity-newsletter-check.yml`, 09:00 on the 1st of
     Mar/Jun/Sep/Dec.

**Failure alerts:** a failed run turns red in the Actions tab and GitHub emails you — an
out-of-band signal that doesn't depend on Slack being up. `mel_intake.py` also attempts a
Slack DM on auth failure. Both intakes also fail the run when any thread or newsletter
couldn't be summarised (the item is retried on the next run), so a Claude API problem can't
hide behind green runs. Before this was added, the Anthropic account ran out of credit in
early Oct 2026 and every run stayed green for five weeks while importing nothing.

Caveat: GitHub's scheduled runs are best-effort and can be delayed/rarely skipped under
load — fine here, since the watermark / dedup catch anything missed on the next run, and
each roundup covers everything since the last one, however late it runs.

### Optional: run the thread bot locally via launchd (legacy)

`mel_intake.py` can also run on a Mac via `com.aidanalexander.melintake.plist` (reads
secrets from `~/.mel-intake/.env`, keeps state in `~/.mel-intake/`). This predates the
Actions setup and is **currently unloaded** — don't run both at once or you'll double-post
the "Captured" confirmations (Airtable rows still dedupe). To use it instead:
`cp` the plist into `~/Library/LaunchAgents/` and `launchctl load` it.

---

## Running / testing locally

Install deps once: `pip install -r requirements.txt`. Provide the three keys via a local
`~/.mel-intake/.env` (copy `.env.example`), and the private organisations list as a file. Every script supports `--dry-run` (does the work
but writes nothing / posts nothing) and prints what it *would* do:

```bash
python3 mel_intake.py --dry-run                 # thread intake  (--since-days N, --limit N, --force)
python3 newsletter_intake.py --dry-run          # newsletter intake  (--since-days N)
python3 newsletter_digest.py --dry-run          # weekly digest  (--since-days N: everything imported in the last N days)
python3 charity_newsletter_check.py --dry-run   # coverage check  (--since-days N)
```

Real runs are idempotent: thread intake upserts on its dedup key, so re-running only
updates existing rows, and newsletter intake skips newsletters that already have a summary.
To have one summarised again, clear its `What's covered` cell; the next run redoes it while
the email is inside the lookback window (or use `--since-days N`). `mel_intake.py` posts a threaded
**"🤖 … Captured to the Airtable"**-style reply once per intake message (tracked in state).

---

## Private organisations

Some organisations must not appear in Airtable, Slack or this repo at all. `private_orgs.py`
holds the check and the `PRIVATE_ORGS` secret holds the names, one per line:

- A line is a name, web domain, acronym or Slack user ID. Capitals, accents and punctuation
  don't matter, and only whole words count.
- A line starting `unless` is an exception to the line above it, for an acronym that two
  organisations share. Lines starting `#` are comments.

What it does:

- **Newsletter intake** drops an email whose subject, sender, text or attachments mention a
  name on the list, before Claude reads it. No row is written.
- **Thread intake** passes over a thread that does, with no row and no reply.
- **Weekly digest** leaves out any row, file or section that does, in both channels.
- **With no list, all three stop** with an error, so a missing secret can't let a name through.

Run logs in this repo are **public**, so on GitHub the scripts print `[hidden]` instead of any
organisation name, email subject or file name, and don't say when something was dropped. Run
them locally to see the details. **Never put a real name in the code, a test, a commit
message or an issue here.**

---

## Behaviour notes

- **Charity linking** only fills the `Charity`/`Organization` link on a confident
  name/acronym match — a wrong link is worse than none. Capitals, accents, punctuation, an
  acronym in brackets, and "The", "Health", "Global" or "International" don't have to agree.
  A newsletter that isn't linked stays out of #aim-community. (`MEL_LINK_CHARITIES=false` to disable
  on the thread bot.)
- **Attached PDFs are read** on the thread bot: text is extracted with `pypdf` (per-page, so
  a bad page doesn't sink the whole file), capped (~12k chars), and fed into the summary.
  Other file types are named but not read; charts/figures embedded as images aren't captured.
- **Links inside threads** are kept as readable text and their unfurl previews are included,
  but links are not followed (the linked page isn't fetched).
- **Newsletter emails** arrive as Slack email-integration posts — the `subject`, `from`, and
  `plain_text` body are inline in the message's `files[]`. Google "forwarding confirmation"
  emails are skipped.
- **Where they come from:** research@charityentrepreneurship.com is subscribed to the
  charities' newsletters, and one Gmail filter on it forwards everything to #mel-intake's
  email address (Skip Inbox), except Google account emails, calendar invites and sign-up
  confirmations or welcomes, which stay in research@'s inbox for whoever subscribed to click.
  Since Dec 2026 the filter names no senders, so a new charity's first email comes through
  with no edits. Its query: `deliveredto:research@charityentrepreneurship.com -from:google.com
  -filename:ics -subject:(confirm OR confirmed OR confirmation OR verify OR subscribing OR
  subscribed OR unsubscribed OR welcome OR bienvenue OR bienvenido)`.
- **Not every forwarded email is a newsletter.** The summary call also says whether the email
  was sent to a mailing list. One written to AIM in particular (a question, a pitch, an
  application) or an account email gets a stub row with no copy of the email and "What's
  covered" = "Not a newsletter, so not imported: <what it is>", so it isn't checked again;
  the digest leaves those rows out. When unsure, the model counts it as a newsletter.
- **HTML-only newsletters** (MailerLite, some Mailchimp setups) send only a "can't display
  HTML — view in browser" stub in the plain-text part. When intake sees such a stub it
  downloads the full HTML (Slack keeps it, fetched with the same user token) and converts it
  to text, so the real content still reaches the summary and digest. If recovery ever fails,
  the digest falls back to listing the org with a link to open the email.
- **What a roundup covers:** every newsletter imported since the last roundup in that channel,
  except any already linked or attached in that roundup's thread (so a catch-up posted there,
  by the app or by hand from the same Slack account, isn't repeated). The script finds the last roundup by its title in Slack, so keep the words
  "Charity newsletter roundup for" if you edit one. With none in the last 35 days, it covers
  the last 7 (`MEL_DIGEST_LOOKBACK_DAYS`). Until Dec 2026 it covered newsletters *dated* in the
  last 7 days, and lost some whenever a job ran late.
- **The digest** groups by organisation, links each org to its "view in browser" email, and
  is scoped to each org's **own** news. The test is who an item is for. New evaluation work
  that's part of the org's programme and worth knowing outside its donor audience goes in, such
  as an evaluation, a changed recommendation or a visit to a charity it assesses. Marketing
  meant to get donors to move money stays out, such as appeals, matched giving and the wins of
  charities it recommends or funds. The rule is `DIGEST_SYSTEM` in `newsletter_digest.py`.
  Each org gets its own Claude call, which reads its emails in full.
  Messages are prefixed with 🤖 so staff know they're automated. Each channel gets a one-line
  "Charity newsletter roundup" message with the org sections in its thread (split into
  replies under Slack's ~4,000-character limit).
- **#aim-community** is shared beyond AIM (~530 people), so the digest only posts charities
  whose `AIM affiliation` in MEL is "AIM-promoted". Anything else ("AIM-black", "Unique",
  "TBD", blank, an org not matched to a charity) stays out, as does any section that names an
  "AIM-black" (undercover) charity. **Keep `AIM affiliation` in MEL current**, especially for
  new animal charities. Links
  there go only to public web versions, never Airtable; an org whose email has no web version
  is shown unlinked. Set `MEL_COMMUNITY_CHANNEL=""` to stop posting there.
- **Every email is linked or attached:** an email with a web version is linked (an org's
  other emails go on an "Also:" line). One without is attached in the thread as a PDF of
  the full email, printed with headless Chrome from the HTML Slack keeps, minus AIM's
  unsubscribe and preference links, tracking pixels and AIM addresses. Any report an email
  came with (PDF, Word, PowerPoint, Excel) is attached too. The files go at the end of the
  thread, after all the text, one message per org in the same order as the sections, and
  the org's name in its section is followed by "(see attached PDF below)" (or "report").
  In #aim-community a file goes
  only if its text could be read and names no undercover charity. Intake also reads
  attached PDF reports (first ~12k chars, `MEL_PDF_TEXT_MAXCHARS`) into the summary and
  `Raw email`, because some charities (FEM) send a short cover note with the real update
  attached. To check without posting: Actions → **Newsletter digest** → Run workflow with
  `dry_run` ticked (the public log shows counts, not the text), or locally `MEL_DIGEST_SAVE_DIR=<dir> python3 newsletter_digest.py --dry-run`.
- **Web-version links:** Mailchimp emails without a "view in browser" link get their web
  version from the account and campaign ids in the unsubscribe link, and Mailchimp's
  subscriber id (`e=`) is stripped from links so they open the generic copy, not AIM's own.
  Wix links lose their contact id the same way.
- **Anthropic rate limit:** 5 million input tokens a minute for Sonnet as of Dec 2026, far more
  than these jobs use. The intakes still cap input sizes from when it was 10,000; the SDK backs
  off and retries if a limit is hit.
- **Anthropic credit:** the API account is prepaid. When the balance runs out, every summary
  fails with "Your credit balance is too low" and the intakes go red. Top up at
  console.anthropic.com (Settings → Billing; turning on auto-reload stops it happening again),
  then re-run. Thread links wait behind the watermark and are picked up automatically.
  Newsletters older than the 14-day lookback need a one-off backfill: Actions →
  **Newsletter intake** → **Run workflow** with a bigger `since_days`
  (or locally, `python3 newsletter_intake.py --since-days N`). Newsletters already imported
  are skipped, so a wide window costs nothing extra.

---

## Reliability: Slack auth

The `SLACK_USER_TOKEN` is a long-lived user OAuth token and does **not** expire, so routine
re-authentication isn't needed (this replaced the old browser tokens, which expired ~weekly).
If it ever fails (token revoked, app uninstalled, a scope removed), the run fails loudly
(red in Actions + email; thread bot also DMs). To fix: at api.slack.com/apps → **Mel intake**
→ **OAuth & Permissions**, reinstall / copy a fresh **User OAuth Token**, and update the
`SLACK_USER_TOKEN` secret (and your local `~/.mel-intake/.env`). Nothing is lost — inputs
wait in #mel-intake and are picked up on the next successful run.
