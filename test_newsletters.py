"""Checks on matching newsletters to charities and on what a roundup covers. Every name here is
made up.

Run with: python3 -m unittest
"""

import base64
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import mel_intake as mel
import newsletter_digest as digest

CHARITIES = [
    {"id": "tap", "name": "Tidy Attics Project (TAP)"},
    {"id": "pillow", "name": "Pillow"},
    {"id": "kites", "name": "The Kite & Balloon Institute"},
    {"id": "cafe", "name": "Café Futures Global"},
    {"id": "north", "name": "North Star Health"},
    {"id": "north2", "name": "North Star Global"},
]


class MatchCharity(unittest.TestCase):
    def check(self, expected, *names):
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(mel.match_charity(name, None, CHARITIES), expected)

    def test_name_with_or_without_its_acronym(self):
        self.check("tap", "Tidy Attics Project (TAP)", "Tidy Attics Project", "TAP", "Tidy-Attics Project (TAP)",
                   "Tidy Attics Project (UK)", "Tidy Attics (TAP)")

    def test_words_charities_add_or_leave_off(self):
        self.check("pillow", "Pillow", "Pillow Health")
        self.check("kites", "The Kite & Balloon Institute", "Kite and Balloon Institute")
        self.check("cafe", "Café Futures", "Cafe Futures Global")

    def test_no_match_rather_than_a_guess(self):
        self.check(None, "Pillow Fort", "North Star", "Global Health", "(TAX)", "", None)
        self.check("north", "North Star Health")

    def test_separate_acronym(self):
        self.assertEqual(mel.match_charity("Something else", "TAP", CHARITIES), "tap")
        self.assertIsNone(mel.match_charity(None, None, CHARITIES))
        self.assertIsNone(mel.match_charity("TAP", None, []))


class PublicLink(unittest.TestCase):
    page = "https://pillow.example/so/tr/00000000-0000-4000-8000-000000000000"

    def wix(self, target):
        payload = base64.urlsafe_b64encode(json.dumps({"u": target, "c": "contact"}).encode()).decode().rstrip("=")
        return f"{self.page}/c?w=signature.{payload}"

    def test_wix_link_loses_the_contact(self):
        self.assertEqual(mel.clean_public_link(self.wix(self.page)), self.page)
        self.assertEqual(mel.clean_public_link(self.page), self.page)

    def test_wix_link_to_another_page_is_left_alone(self):
        for url in (self.wix("https://pillow.example/blog"), f"{self.page}/c?w=broken", f"{self.page}/c"):
            self.assertEqual(mel.clean_public_link(url), url)

    def test_mailchimp_link_loses_the_subscriber(self):
        self.assertEqual(mel.clean_public_link("https://mailchi.mp/abc/news?e=123"), "https://mailchi.mp/abc/news")


POSTED = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)


def row(**kw):
    return {"_id": "r", "_created": POSTED + timedelta(minutes=12), "Date": "2026-12-14", "Subject": "Our year",
            "From": "Pillow <hello@pillow.example>", "Organization": ["pillow"], **kw}


class WhatARoundupCovers(unittest.TestCase):
    names = {"pillow": "Pillow"}
    last = {"at": POSTED, "text": "*<https://pillow.example/a?x=1&y=2|Pillow>*\n• News", "files": set()}

    def new(self, r, last=None):
        return digest.is_new(r, POSTED, last, self.names)

    def test_imported_just_after_the_last_roundup(self):
        self.assertTrue(self.new(row()))

    def test_imported_before_the_last_roundup(self):
        self.assertFalse(self.new(row(_created=POSTED - timedelta(minutes=1))))

    def test_old_email_added_late(self):
        self.assertTrue(self.new(row(Date="2026-12-01")))
        self.assertFalse(self.new(row(Date="2026-10-01")))

    def test_already_linked_in_a_catch_up(self):
        self.assertFalse(self.new(row(**{"Email link": "https://pillow.example/a?x=1&y=2"}), self.last))
        self.assertTrue(self.new(row(**{"Email link": "https://pillow.example/a?x=1"}), self.last))

    def test_already_attached_in_a_catch_up(self):
        attached = {**self.last, "files": {digest._file_key("Pillow - Our year!.pdf")}}
        self.assertFalse(self.new(row(Subject="Our year!"), attached))
        self.assertTrue(self.new(row(Subject="Another"), attached))


class LastRoundup(unittest.TestCase):
    def test_finds_the_newest_and_ignores_replies_from_people(self):
        title = f"🤖 *{digest.ROUNDUP_TITLE} 7 Dec–14 Dec*"
        ts = f"{POSTED.timestamp():.6f}"
        history = {"ok": True, "messages": [
            {"ts": "9999999999.000001", "user": "U2", "text": f"Loved the {digest.ROUNDUP_TITLE} last week"},
            {"ts": ts, "user": "U1", "app_id": "A1", "text": title},
            {"ts": "1000000000.000001", "user": "U1", "app_id": "A1", "text": title}]}
        thread = {"ok": True, "messages": [
            {"ts": ts, "user": "U1", "app_id": "A1", "text": title},
            {"ts": "2", "user": "U1", "app_id": "A1", "text": "<https://a.example/?a=1&amp;b=2|A>"},
            {"ts": "3", "user": "U1", "text": "", "files": [{"name": "B - news.pdf"}]},
            {"ts": "4", "user": "U2", "text": "<https://c.example|C>", "files": [{"name": "C.pdf"}]},
            {"ts": "5", "user": "U1", "text": "<https://d.example|D>"}]}
        with mock.patch.object(mel, "_slack_paginate", return_value=history), \
                mock.patch.object(mel, "slack", return_value=thread) as replies:
            last = digest.last_roundup("C1")
        replies.assert_called_once_with("replies", "C1", ts)
        self.assertEqual(last["at"], POSTED)
        self.assertIn("<https://a.example/?a=1&b=2|", last["text"])
        self.assertNotIn("c.example", last["text"])
        self.assertNotIn("d.example", last["text"])  # typed by hand, not posted by the app
        self.assertEqual(last["files"], {"bnewspdf"})

    def test_none_yet(self):
        with mock.patch.object(mel, "_slack_paginate", return_value={"ok": True, "messages": []}):
            self.assertIsNone(digest.last_roundup("C1"))

    def test_unreadable_channel_stops_the_run(self):
        with mock.patch.object(mel, "_slack_paginate", return_value={"ok": False, "error": "not_in_channel"}):
            with self.assertRaises(mel.SlackCallError):
                digest.last_roundup("C1")


if __name__ == "__main__":
    unittest.main()
