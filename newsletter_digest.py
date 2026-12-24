#!/usr/bin/env python3
"""
Weekly newsletter digest -> #aim-staff and #aim-community.

Reads the rows added to the Airtable "Newsletter Intake" table since the last roundup, groups
them BY ORGANISATION, and has Claude Sonnet 4.6 write a few concise bullets of noteworthy updates per
org (hiring, progress, new evidence/evaluations, funding, and anything else notable). Each
channel gets a one-line "Charity newsletter roundup" message with the org sections in its
thread, each org headed by a link to its "view in browser" page so people can read it.

#aim-staff gets every org, falling back to the org's Airtable row when an email has no web
version. #aim-community is shared beyond AIM, so it only gets charities whose "AIM affiliation"
in MEL is "AIM-promoted", links only to public pages, and drops any section that names an
undercover ("AIM-black") charity. Neither channel gets anything that mentions an organisation
AIM keeps private (private_orgs.py).

"Since the last roundup" is worked out per channel from Slack: the time of the last roundup
there, skipping any newsletter already in its thread (a catch-up someone approved, say). Until
Dec 2026 it was "dated in the last 7 days", which lost newsletters when GitHub started the job
late or before that day's import. The workflow now runs newsletter_intake.py first.

Every email is either linked or attached (Aidan, Nov 2026): one with a web version is
linked; one without is attached to the thread as a PDF of the full email (rendered with
headless Chrome, cleaned of AIM's unsubscribe links and address); and any report an email
came with is attached too. Uploading needs the Slack app's files:write scope. In
#aim-community a file is attached only if its text could be read and names no undercover
charity. Run `python3 newsletter_digest.py --help`.
"""

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from html import escape, unescape
from pathlib import Path

import requests
import mel_intake as mel  # shared Slack send, Airtable helpers, charity list, env loading
import private_orgs
from private_orgs import hidden

log = logging.getLogger("newsletter_digest")

MAX_EMAIL_CHARS = 14000  # of each email's text, links removed (the longest so far is ~13,000)
ROUNDUP_TITLE = "Charity newsletter roundup for"  # also how the last roundup is found in Slack
ROUNDUP_SEARCH_DAYS = 35  # how far back to look for it
MAX_AGE_DAYS = 30      # a row added now for an email older than this isn't news
SLACK_REPLY_MAX = 3800  # Slack shows up to ~4,000 characters a message, so long threads split
REPORT_EXTS = (".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls")  # attachments passed on

DIGEST_SYSTEM = (
    "You are writing one organisation's section of a weekly digest that Ambitious Impact (AIM) "
    "shares with its staff and community, from the newsletter(s) the organisation sent this week. "
    "Write up to 5 short bullet points covering the noteworthy updates: e.g. new hires/roles or "
    "departures; progress (geographic expansion, new partnerships, new product/programme "
    "features, milestones); new evidence or evaluations; funding received; and any other "
    "genuinely notable news. One bullet is enough if there is one piece of news; never pad. Keep "
    "bullets short and scannable, keep key numbers, omit fluff/events/minor news, and do not "
    "invent anything. If the email gives a month without a year, leave the year out.\n\n"
    "The section must be about THE ORGANISATION ITSELF: hires/departures, strategy, "
    "products/programmes it runs, partnerships it forms, research/evaluations IT publishes, "
    "funding IT receives, and reports or tools IT produces.\n\n"
    "Leave out marketing: anything written for the organisation's donors to get them to give or "
    "move money, such as appeals, matched-giving offers, new ways to donate, donor stories, donor "
    "surveys, how its staff donate, and advice on giving. A funding gap or funding received is "
    "still news; the ask to donate isn't.\n\n"
    "Take most care with organisations that evaluate, recommend, fund or regrant to other "
    "charities, whose newsletters mix the two. For each item, ask whether it is worth knowing for "
    "people who will never donate through the organisation:\n"
    "- INCLUDE new evaluation work that is part of its own programme: a new evaluation or "
    "research finding, a changed recommendation, or a visit to or review of a charity it "
    "assesses. Give each piece of work ONE bullet saying what the organisation did and concluded, "
    "without describing how the charity's programme works or its past results. For example: "
    "'Visited X's programme in Kenya, which it has evaluated and estimates averts a death for "
    "about $4,000.'\n"
    "- EXCLUDE what shows off the charities it supports, even in content the organisation made "
    "itself: their achievements, legislative wins, launches or results, and interviews, profiles "
    "or blog series that showcase them. Example to omit: a climate regranter reporting that a "
    "recommended charity helped pass a law, or that a grantee launched a consortium.\n\n"
    "Return ONLY a JSON array of bullet strings (plain text, no leading bullet character), or an "
    "empty array if nothing notable is left (the section is then dropped)."
)


def last_roundup(channel: str) -> dict | None:
    """The last roundup posted in a channel: {"at": when, "text": its thread's text, "files":
    the files in its thread}, or None if there hasn't been one lately.

    The thread counts whatever the roundup's own account posted, through the app or by hand
    (Aidan rearranged a catch-up himself in Dec 2026), but not other people's replies.
    """
    oldest = (datetime.now(timezone.utc) - timedelta(days=ROUNDUP_SEARCH_DAYS)).timestamp()
    j = mel._slack_paginate("conversations.history", {"channel": channel, "oldest": f"{oldest:.6f}",
                                                      "limit": "200"}, "messages")
    if not j.get("ok"):
        raise mel.SlackCallError(f"couldn't read {channel} to find the last roundup: {j.get('error')}")
    posts = [m for m in j["messages"] if m.get("app_id") and ROUNDUP_TITLE in (m.get("text") or "")]
    if not posts:
        return None
    post = max(posts, key=lambda m: float(m["ts"]))
    j = mel.slack("replies", channel, post["ts"])
    if not j.get("ok"):
        raise mel.SlackCallError(f"couldn't read the last roundup's thread in {channel}: {j.get('error')}")
    ours = [m for m in j["messages"] if m.get("user") == post.get("user")]
    return {"at": datetime.fromtimestamp(float(post["ts"]), timezone.utc),
            "text": unescape("\n".join(m.get("text") or "" for m in ours)),
            "files": {_file_key(f.get("name") or "") for m in ours for f in m.get("files") or []}}


def _file_key(name: str) -> str:
    """Slack can change punctuation in a file's name, so compare letters and digits only."""
    return re.sub(r"[\W_]+", "", name).lower()


def is_new(row: dict, since: datetime, last: dict | None, charities_by_id: dict) -> bool:
    """Whether a row was added after `since` and isn't already in the last roundup's thread."""
    if row["_created"] <= since or row["Date"] < (since - timedelta(days=MAX_AGE_DAYS)).date().isoformat():
        return False
    if not last:
        return True
    link = mel.clean_public_link(row.get("Email link") or "")
    if link:
        return f"<{link}|" not in last["text"] and f"<{link}>" not in last["text"]
    return _file_key(file_name(org_label(row, charities_by_id), row.get("Subject") or "email")) not in last["files"]


def fetch_newsletters(token: str, base_id: str, table: str, since: datetime) -> list[dict]:
    """Fetch the Newsletter Intake rows added after `since`."""
    out, offset = [], None
    url = f"{mel.AIRTABLE_API}/{base_id}/{table}"
    while True:
        params = {"pageSize": 100, "fields[]": ["Subject", "From", "Date", "Raw email",
                                                 "Organization", "Email link", "Source Msg TS",
                                                 "What's covered"]}
        if offset:
            params["offset"] = offset
        r = requests.get(url, headers=mel.airtable_headers(token), params=params, timeout=30)
        r.raise_for_status()
        body = r.json()
        for rec in body.get("records", []):
            f = rec.get("fields", {})
            # Stub rows newsletter intake keeps for emails that aren't newsletters.
            if (f.get("What's covered") or "").startswith(mel.NOT_NEWSLETTER_PREFIX):
                continue
            f["_id"] = rec["id"]
            f["_created"] = datetime.fromisoformat(rec["createdTime"].replace("Z", "+00:00"))
            if f.get("Date") and f["_created"] > since:
                # Fallback link target when the email has no public "view in browser" URL:
                # the Airtable row itself (holds the recovered full copy + "What's covered").
                f["_airtable_url"] = f"https://airtable.com/{base_id}/{table}/{rec['id']}"
                out.append(f)
        offset = body.get("offset")
        if not offset:
            break
    return out


def charity_affiliations(token: str, base_id: str, table: str) -> tuple[dict, set, private_orgs.Names]:
    """Return ({MEL Charities record id: name}, {ids of charities AIM promotes}, names of undercover ones).

    From MEL's "AIM affiliation": only "AIM-promoted" charities may go in #aim-community, so one
    marked "Unique" or "TBD", or not marked at all, stays out. "AIM-black" means undercover: its
    name mustn't appear there even in another charity's news.
    """
    url = f"{mel.AIRTABLE_API}/{base_id}/{table}"
    names, promoted, undercover, offset = {}, set(), [], None
    while True:
        params = {"pageSize": 100, "fields[]": ["Name", "AIM affiliation"]}
        if offset:
            params["offset"] = offset
        r = requests.get(url, headers=mel.airtable_headers(token), params=params, timeout=30)
        r.raise_for_status()
        body = r.json()
        for rec in body.get("records", []):
            f = rec.get("fields") or {}
            if f.get("Name"):
                names[rec["id"]] = f["Name"]
            affiliation = (f.get("AIM affiliation") or "").strip().lower()
            if affiliation == "aim-promoted":
                promoted.add(rec["id"])
            elif affiliation == "aim-black" and f.get("Name"):
                # "The Example Institute (TEI)" -> "Example Institute", which is how others would write it
                undercover.append(re.sub(r"^the\s+|\s*\([^)]*\)\s*$", "", f["Name"].strip(), flags=re.I))
        offset = body.get("offset")
        if not offset:
            break
    return names, promoted, private_orgs.Names(undercover)


def linked_ids(row: dict) -> list[str]:
    """MEL Charities record ids in a row's Organization link."""
    return [o if isinstance(o, str) else (o or {}).get("id") for o in (row.get("Organization") or [])]


def org_label(row: dict, charities_by_id: dict) -> str:
    """Org name from the linked Charities record, falling back to the From display name."""
    org = row.get("Organization") or []
    if org:
        rid = org[0] if isinstance(org[0], str) else (org[0] or {}).get("id")
        if rid and charities_by_id.get(rid):
            return charities_by_id[rid]
    name = (row.get("From") or "").split("<")[0].strip()
    if "|" in name:
        name = name.split("|")[-1].strip()
    return name or "Unknown"


def group_by_org(rows: list[dict], charities_by_id: dict) -> dict:
    """Group rows by org name, keeping each org's charity ids, latest date and newest links."""
    groups: dict[str, dict] = {}
    for row in sorted(rows, key=lambda r: r.get("Date", "")):  # oldest first, so newest wins
        name = org_label(row, charities_by_id)
        g = groups.setdefault(name, {"rows": [], "date": "", "ids": set(),
                                     "public_link": "", "airtable_link": ""})
        g["rows"].append(row)
        g["ids"].update(i for i in linked_ids(row) if i)
        g["date"] = row.get("Date") or g["date"]
        # The email's public "view in browser" page opens for anyone; the Airtable row (which
        # holds the full copy) opens only for staff.
        g["public_link"] = mel.clean_public_link(row.get("Email link") or "") or g["public_link"]
        g["airtable_link"] = row.get("_airtable_url") or g["airtable_link"]
    return groups


def org_bullets(name: str, g: dict, api_key: str, model: str) -> list[str]:
    """One org's bullets. Each org gets its own Claude call, so that its emails are read in full.

    Until Dec 2026 one call covered every org and each got an equal share of 32,000 characters,
    so in a roundup of eight only the first ~3,900 characters of each email were read.
    """
    if not any(email_text(r).strip() for r in g["rows"]):
        return []
    import anthropic
    client = anthropic.Anthropic(api_key=api_key, max_retries=6)
    emails = "\n\n=====\n\n".join(
        f"Subject: {r.get('Subject') or ''}\nDate: {r.get('Date') or ''}\n\n{email_text(r)}" for r in g["rows"])
    message = f"Organisation: {name}\n\n{emails}\n\nReturn the JSON array now."

    def ask() -> list[str]:
        resp = client.messages.create(model=model, max_tokens=1500, system=DIGEST_SYSTEM,
                                      messages=[{"role": "user", "content": message}])
        return parse_bullets("".join(b.text for b in resp.content if b.type == "text"))

    try:
        return ask()
    except ValueError:  # a garbled reply
        if mel.is_contentless("\n\n".join(r.get("Raw email") or "" for r in g["rows"])):
            return []  # an HTML-only stub with nothing to list: section() links to the email instead
        return ask()  # once more; a second garbled reply stops the run


def email_text(row: dict) -> str:
    """An email's text without its links, which can take up over half of it."""
    return re.sub(r"<?https?://\S+", "", row.get("Raw email") or "")[:MAX_EMAIL_CHARS]


def parse_bullets(text: str) -> list[str]:
    """The bullets in Claude's reply. Raises ValueError if there's no list in it, so a garbled
    reply never quietly drops the organisation."""
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        raise ValueError(f"no list of bullets in the reply ({len(text)} characters)")
    return [b.strip() for b in json.loads(m.group(0)) if isinstance(b, str) and b.strip()]


def link_text(s: str) -> str:
    return re.sub(r"[<>|]", " ", s or "").strip()


def other_links(g: dict, heading_link: str) -> list[tuple[str, str]]:
    """(subject, web version) of the org's other emails, so every email that has one is linked."""
    seen, out = {heading_link}, []
    for row in sorted(g["rows"], key=lambda r: r.get("Date", ""), reverse=True):
        url = mel.clean_public_link(row.get("Email link") or "")
        if url and url not in seen:
            seen.add(url)
            out.append((row.get("Subject") or "another email", url))
    return out


def section(name: str, g: dict, bullets: list, link: str, others: list = (), note: str = "") -> str:
    """One org's block for the thread: its name (linked when there's a link, followed by `note`
    when its files are attached at the end of the thread) and its bullets."""
    head = f"*<{link}|{name}>*" if link else f"*{name}*"
    if note:
        head += f" {note}"
    if len(g["rows"]) > 1:
        head += f"  _({len(g['rows'])} emails)_"
    if bullets:
        text = head + "\n" + "\n".join(f"• {b}" for b in bullets)
        if others:
            text += "\n_Also:_ " + ", ".join(f"<{u}|{link_text(s)}>" for s, u in others)
        return text
    # No bullets. If it's a content-less HTML-only stub (not a regranter with only excluded
    # grantee news), point to the email instead of dropping it silently.
    raw_all = "\n\n".join((r.get("Raw email") or "") for r in g["rows"])
    if mel.is_contentless(raw_all) and (link or note):
        subj = max(g["rows"], key=lambda r: r.get("Date", "")).get("Subject", "").strip()
        return head + "\n" + (f"• _{subj}_ — HTML-only email, open to read." if subj
                              else "• _HTML-only email — open to read._")
    return ""


def replies(sections: list[tuple[str, str]], limit: int = SLACK_REPLY_MAX) -> list[tuple[str, list[str]]]:
    """Pack (org, text) sections into as few thread replies as fit under `limit` characters.
    Returns (reply text, orgs in it) pairs."""
    out, cur, names = [], "", []
    for name, s in sections:
        if cur and len(cur) + 2 + len(s) > limit:
            out.append((cur, names))
            cur, names = "", []
        cur = f"{cur}\n\n{s}" if cur else s
        names.append(name)
    if cur:
        out.append((cur, names))
    return out


# --- Full emails and the reports they came with ----------------------------------------------

SUBSCRIBER_LINK = re.compile(
    r"unsubscribe|opt.?out|preferences|update (your )?(profile|details)|manage (your )?subscription|"
    r"forward (this|to a friend)|why did i get|abmelden|disiscriviti|cancella|cancelar|"
    r"darse de baja|desuscrib|suscripci[oó]n|d[ée]sinscri|d[ée]sabonn", re.I)
AIM_ADDRESS = re.compile(r"[\w.+-]+@(charityentrepreneurship\.com|ambitiousimpact\.com|[\w-]+\.slack\.com)",
                         re.I)


def sanitise_email(html: str) -> str:
    """Strip what's tied to AIM's own subscription before an email is shared: unsubscribe,
    preference and forward links, open-tracking pixels, and AIM or Slack addresses."""
    html = re.sub(r"<a\b[^>]*>.*?</a>",
                  lambda m: "" if SUBSCRIBER_LINK.search(m.group(0)) else m.group(0), html, flags=re.I | re.S)
    tiny = re.compile(r'\b(width|height)\s*=\s*["\']?[0-2](px)?["\'\s/>]|(width|height)\s*:\s*[0-2]px', re.I)
    html = re.sub(r"<img\b[^>]*>", lambda m: "" if tiny.search(m.group(0)) else m.group(0), html, flags=re.I)
    return AIM_ADDRESS.sub("", html)


def visible_text(html: str) -> str:
    return unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(style|script)\b.*?</\1>", " ", html)))


def chrome_binary() -> str | None:
    for c in (os.environ.get("CHROME_BIN"), shutil.which("google-chrome"), shutil.which("google-chrome-stable"),
              shutil.which("chromium"), shutil.which("chromium-browser"),
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if c and os.path.exists(c):
            return c
    return None


def html_to_pdf(html: str) -> bytes:
    """Print HTML to PDF with headless Chrome (preinstalled on GitHub's Ubuntu runners)."""
    chrome = chrome_binary()
    if not chrome:
        raise RuntimeError("Chrome not found (set CHROME_BIN)")
    with tempfile.TemporaryDirectory() as tmp:
        src, pdf = Path(tmp) / "email.html", Path(tmp) / "email.pdf"
        src.write_text(html, encoding="utf-8")
        subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-pdf-header-footer",
                        f"--user-data-dir={Path(tmp) / 'profile'}", "--virtual-time-budget=10000",
                        f"--print-to-pdf={pdf}", src.as_uri()], check=True, capture_output=True, timeout=180)
        return pdf.read_bytes()


def slack_email(channel: str, ts: str) -> dict | None:
    """The forwarded email's Slack file (its HTML and attachments) for a Newsletter Intake row."""
    j = mel._slack_post("conversations.history", {"channel": channel, "oldest": ts, "latest": ts,
                                                  "inclusive": "true", "limit": "1"})
    for m in j.get("messages") or []:
        if m.get("ts") == ts:
            return next((f for f in m.get("files") or [] if f.get("filetype") == "email"), None)
    return None


def email_pdf(email: dict, row: dict) -> tuple[bytes, str]:
    """A cleaned PDF of a forwarded email with a one-line header. Returns (pdf, visible text)."""
    raw = mel.download_slack_file(email.get("url_private_download") or email.get("url_private"),
                                  max_bytes=10_000_000, allow_html=True)
    if not raw:
        raise RuntimeError("couldn't download the email from Slack")
    html = sanitise_email(raw.decode("utf-8", "replace"))
    sender = (row.get("From") or "").split("<")[0].strip() or "the sender"
    try:
        when = datetime.strptime(row.get("Date", ""), "%Y-%m-%d").strftime("%-d %B %Y")
    except ValueError:
        when = row.get("Date", "")
    banner = ('<div style="font:13px/1.4 -apple-system,Helvetica,Arial,sans-serif;color:#555;'
              'border-bottom:1px solid #ddd;padding:6px 0 8px;margin:0 0 12px">'
              f'Newsletter from <b>{escape(sender)}</b>, received {escape(when)}: '
              f'<i>{escape(row.get("Subject") or "")}</i></div>')
    style = "<style>@page{margin:12mm}</style>"
    html = (re.sub(r"<body\b[^>]*>", lambda m: m.group(0) + banner, html, count=1, flags=re.I)
            if re.search(r"<body\b", html, re.I) else banner + html)
    html = (re.sub(r"<head\b[^>]*>", lambda m: m.group(0) + style, html, count=1, flags=re.I)
            if re.search(r"<head\b", html, re.I) else style + html)
    return html_to_pdf(html), visible_text(html)


def file_name(org: str, subject: str) -> str:
    """The subject, prefixed with the org's name unless the subject already contains it."""
    short = re.sub(r"\s*\(.*\)$", "", org).lower()  # "Lead Exposure ... (LEEP)" -> "lead exposure ..."
    title = subject if short and short in subject.lower() else f"{org} - {subject}"
    base = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|]+', " ", title)).strip()
    return base[:90].rstrip(" .-") + ".pdf"


def org_files(name: str, g: dict, intake_channel: str, problems: list, private: private_orgs.Names) -> list[dict]:
    """Files to put under an org: a PDF of each email that has no web version, and every report
    the emails came with, leaving out any that mentions a private organisation. Each is {name,
    data, text (None if unreadable), kind}."""
    out = []
    for row in g["rows"]:
        needs_pdf = not mel.clean_public_link(row.get("Email link") or "")
        ts = row.get("Source Msg TS") or ""
        email = slack_email(intake_channel, ts) if ts else None
        if not email:
            if needs_pdf:
                problems.append(f"couldn't find email {ts or '(no Source Msg TS)'} ({hidden(name)}) in #mel-intake")
            continue
        if needs_pdf:
            try:
                data, text = email_pdf(email, row)
                out.append({"name": file_name(name, row.get("Subject") or "email"), "data": data,
                            "text": text, "kind": "email"})
            except Exception as e:
                problems.append(f"couldn't make a PDF of email {ts} ({hidden(name)}): {hidden(e)}")
        for a in email.get("attachments") or []:
            fn = a.get("filename") or ""
            if not fn.lower().endswith(REPORT_EXTS) or not a.get("url"):
                continue
            data = mel.download_slack_file(a["url"], max_bytes=50_000_000)
            if not data:
                problems.append(f"couldn't download a file attached to email {ts} ({hidden(name)})")
                continue
            text = mel.pdf_to_text(data, 500_000) if fn.lower().endswith(".pdf") else ""
            out.append({"name": fn, "data": data, "text": text or None, "kind": "report"})
    return [f for f in out if not private.mentioned_in(f["name"], f["text"])]


def attachment_note(files: list[dict]) -> str:
    """What goes after an org's name when its files are attached at the end of the thread."""
    if not files:
        return ""
    many = len(files) > 1
    if any(f["kind"] == "email" for f in files):
        return "(see attached PDFs below)" if many else "(see attached PDF below)"
    return "(see attached reports below)" if many else "(see attached report below)"


AIRTABLE_LINK = re.compile(r"<https?://(?:www\.)?airtable\.com/[^|>]*\|([^>]*)>")


def files_comment(name: str, files: list[dict]) -> str:
    emails = sum(f["kind"] == "email" for f in files)
    reports = len(files) - emails
    bits = []
    if emails:
        bits.append("full email" + ("s" if emails > 1 else "") + " (no web version)")
    if reports:
        bits.append(("its " if emails else "") + "attached report" + ("s" if reports > 1 else ""))
    return f"📎 *{name}*: " + " and ".join(bits)


def community_safe(files: list[dict], undercover: private_orgs.Names) -> list[dict]:
    """Only files whose text could be read and names no undercover charity."""
    return [f for f in files if f["text"] and not undercover.mentioned_in(f["name"], f["text"])]


def send(channel: str, text: str, thread_ts: str = "", workspace: str | None = None) -> str:
    """Post one message and return its ts. (mel.slack returns Slack's errors rather than raising.)"""
    j = mel.slack("send", channel, text, thread_ts, workspace=workspace)
    if not j.get("ok"):
        raise mel.SlackCallError(f"chat.postMessage to {channel} failed: {j.get('error')}")
    return j["ts"]


def post_roundup(channel: str, header: str, sections: list[tuple[str, str]], files_for,
                 workspace: str) -> list[str]:
    """One short line in the channel; the org sections go in its thread, then all the files at
    the end, one message per org in the same order as the sections (Aidan, Nov 2026).
    Returns problems with files (a failed text post raises)."""
    problems = []
    parent = send(channel, header, workspace=workspace)
    for text, _ in replies(sections):
        time.sleep(1)  # Slack allows about one message a second per channel
        send(channel, text, parent, workspace=workspace)
    for name, _ in sections:
        files = files_for(name)
        if not files:
            continue
        time.sleep(1)
        try:
            mel.slack_upload(channel, [(f["name"], f["data"]) for f in files], thread_ts=parent,
                             comment=files_comment(name, files))
        except mel.SlackCallError as e:
            problems.append(f"files for {hidden(name)} in {channel}: {e}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="Weekly newsletter digest (by org) -> #aim-staff.")
    ap.add_argument("--dry-run", action="store_true", help="Build and print the digest, but don't post.")
    ap.add_argument("--since-days", type=int, default=None,
                    help="Cover everything imported in the last N days, instead of since the last roundup.")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stderr)])
    mel.load_env_file(mel.ENV_PATH)
    private = private_orgs.load()

    workspace = os.environ.get("SLACK_WORKSPACE", "ceincubationprogram")
    base_id = os.environ.get("AIRTABLE_BASE_ID", "app6tmBJhcfCS7FLs")
    table_id = os.environ.get("AIRTABLE_NEWSLETTERS_TABLE_ID", "tblr8m5vdnya1PmzD")
    charities_table = os.environ.get("AIRTABLE_CHARITIES_TABLE_ID", "tblSsWP0lp1fH9kk6")
    channel = os.environ.get("MEL_DIGEST_CHANNEL", "CMS6V5XEJ")  # #aim-staff
    # #aim-community: shared with ~530 people beyond AIM. Set to "" to stop posting there.
    community_channel = os.environ.get("MEL_COMMUNITY_CHANNEL", "C01CB2X08Q5")
    model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")
    # How far back to go in a channel with no earlier roundup.
    first_days = int(os.environ.get("MEL_DIGEST_LOOKBACK_DAYS", "7"))

    mel.require_env("SLACK_USER_TOKEN")
    anthropic_key = mel.require_env("ANTHROPIC_API_KEY")
    airtable_token = mel.require_env("AIRTABLE_API_KEY")

    try:
        mel.slack("auth", workspace=workspace)
    except (mel.SlackAuthError, mel.SlackCallError) as e:
        log.error("ALERT: Slack auth failed (%s). Check/refresh SLACK_USER_TOKEN.", e)
        return 1

    now = datetime.now(timezone.utc)
    channels = [channel] + ([community_channel] if community_channel else [])
    last, since = {}, {}
    try:
        for ch in channels:
            last[ch] = last_roundup(ch) if args.since_days is None else None
            days = first_days if args.since_days is None else args.since_days
            since[ch] = last[ch]["at"] if last[ch] else now - timedelta(days=days)
    except (mel.SlackAuthError, mel.SlackCallError) as e:
        log.error("ALERT: %s", e)
        return 1

    rows = fetch_newsletters(airtable_token, base_id, table_id, min(since.values()))
    charities_by_id, promoted_ids, undercover = charity_affiliations(airtable_token, base_id, charities_table)
    # Intake no longer imports anything that mentions a private organisation; this catches rows
    # that were already there, or that someone added by hand.
    rows = [r for r in rows if not private.mentioned_in(
        r.get("Subject"), r.get("From"), r.get("Raw email"), r.get("What's covered"), r.get("Email link"),
        *(charities_by_id.get(i) for i in linked_ids(r)))]
    # The channels usually cover the same newsletters, but not after a catch-up in one of them.
    channel_rows = {ch: [r for r in rows if is_new(r, since[ch], last[ch], charities_by_id)] for ch in channels}
    for ch in channels:
        log.info("%d newsletter(s) for %s, added since %s.", len(channel_rows[ch]), ch,
                 since[ch].strftime("%-d %b %H:%M UTC"))
    if not any(channel_rows.values()):
        log.info("No new newsletters; nothing to post.")
        return 0

    # Files (PDFs of emails with no web version, attached reports) are built once per org and
    # shared by both channels; #aim-community only gets the ones whose text could be read and
    # names no undercover charity. They go at the end of the thread, and each section says so.
    intake_channel = os.environ.get("MEL_INTAKE_CHANNEL", "C0B9WG6UY4W")
    file_problems, cache = [], {}

    def files_of(name: str, g: dict) -> list[dict]:
        key = (name, *(r["_id"] for r in g["rows"]))
        if key not in cache:
            cache[key] = org_files(name, g, intake_channel, file_problems, private)
        return cache[key]

    def org_updates(ch_rows: list[dict]) -> list[tuple[str, dict, list]]:
        """(org, its rows and links, bullets), newest first, for one channel's newsletters. Both
        channels get the same bullets for the same emails."""
        out = []
        for name, g in sorted(group_by_org(ch_rows, charities_by_id).items(),
                              key=lambda kv: kv[1]["date"], reverse=True):
            key = ("bullets", name, *(r["_id"] for r in g["rows"]))
            if key not in cache:
                cache[key] = org_bullets(name, g, anthropic_key, model)
            out.append((name, g, cache[key]))
        return out

    targets, kept_out = [], []
    for ch in channels:
        public, secs, files = ch == community_channel, [], {}
        for name, g, bl in org_updates(channel_rows[ch]):
            raw_all = "\n\n".join((r.get("Raw email") or "") for r in g["rows"])
            if not bl and not mel.is_contentless(raw_all):
                log.info("No updates of its own from %s; left out of the roundup.", hidden(name))
                continue
            # #aim-community reaches people outside AIM: only charities AIM promotes, linked only
            # to public pages, and never naming an undercover one.
            if public and not (g["ids"] and g["ids"] <= promoted_ids):
                kept_out.append(name)
                continue
            files[name] = community_safe(files_of(name, g), undercover) if public else files_of(name, g)
            s = section(name, g, bl, g["public_link"] or ("" if public else g["airtable_link"]),
                        other_links(g, g["public_link"]), attachment_note(files[name]))
            if public:
                s = AIRTABLE_LINK.sub(r"\1", s)  # never an Airtable link here: members can't open it
                if not s or undercover.mentioned_in(s):
                    kept_out.append(name)
                    continue
            if s and not private.mentioned_in(s):
                secs.append((name, s))
        header = f"🤖 *{ROUNDUP_TITLE} {since[ch].strftime('%-d %b')}–{now.strftime('%-d %b')}*"
        if secs:
            targets.append((ch, header, secs, lambda name, files=files: files[name]))
        else:
            log.info("Nothing to post in %s.", ch)
    if kept_out:
        log.info("Kept %s out of #aim-community (not AIM-promoted, not matched to a charity, or no "
                 "public link for an HTML-only email).", hidden(", ".join(kept_out)))

    if args.dry_run:
        save = os.environ.get("MEL_DIGEST_SAVE_DIR")  # optional: keep the files to look at
        for ch, header, secs, files_for in targets:
            log.info("[dry-run] would post to %s, with %d org(s) in its thread:\n%s\n\n[in its thread]\n%s", ch,
                     len(secs), header, hidden("\n\n[next reply]\n".join(t for t, _ in replies(secs))))
            for name, _ in secs:
                files = files_for(name)
                if files:
                    log.info("[dry-run] then attach %d file(s) in %s: %s", len(files), ch, hidden(
                        files_comment(name, files) + " | "
                        + ", ".join(f"{f['name']} ({len(f['data']) // 1024} KB)" for f in files)))
                for f in files:
                    if save:
                        Path(save, f["name"]).write_bytes(f["data"])
        for p in dict.fromkeys(file_problems):
            log.error("ALERT: file not shared: %s", p)
        return 1 if file_problems else 0

    failed = False
    for ch, header, secs, files_for in targets:
        try:
            file_problems += post_roundup(ch, header, secs, files_for, workspace)
            log.info("Posted the roundup to %s with %d org(s) in its thread.", ch, len(secs))
        except (mel.SlackAuthError, mel.SlackCallError) as e:
            log.error("ALERT: failed to post the roundup to %s (%s).", ch, e)
            failed = True
    for p in dict.fromkeys(file_problems):
        log.error("ALERT: file not shared: %s", p)
    if any("missing_scope" in p for p in file_problems):
        log.error("ALERT: the Mel intake Slack app needs the files:write user scope to attach "
                  "files (README, 'Slack app').")
    return 1 if failed or file_problems else 0


if __name__ == "__main__":
    sys.exit(main())
