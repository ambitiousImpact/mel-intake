"""Checks on the private organisations list. Every name here is made up.

Run with: python3 -m unittest
"""

import os
import tempfile
import unittest
from unittest import mock

import private_orgs

LIST = """
# a comment
Institute for Example Studies
examplestudies.org
IES
unless International Egg Society
Zoë Fictional
U0EXAMPLE1
"""


class Mentions(unittest.TestCase):
    def setUp(self):
        self.names = private_orgs.Names(LIST.splitlines())

    def test_finds_every_kind_of_term(self):
        for text in ("News from the Institute  for\nExample Studies", "INSTITUTE-FOR-EXAMPLE-STUDIES.pdf",
                     "hello@examplestudies.org", "https://www.examplestudies.org/news", "How is IES's trial going?",
                     "zoe fictional says hi", "Zoë Fictional", "<@U0EXAMPLE1> posted"):
            self.assertTrue(self.names.mentioned_in(text), text)

    def test_only_whole_words_count(self):
        for text in ("", None, "Example studies are useful", "charities and movies", "the series"):
            self.assertFalse(self.names.mentioned_in(text), text)

    def test_exception_covers_the_acronym_only(self):
        self.assertFalse(self.names.mentioned_in("The International Egg Society (IES) met"))
        self.assertFalse(self.names.mentioned_in("IES update", "from the International Egg Society"))
        self.assertTrue(self.names.mentioned_in("International Egg Society (IES) and examplestudies.org"))

    def test_slack_messages(self):
        self.assertTrue(self.names.mentioned_in(*private_orgs.strings([{"user": "U0EXAMPLE1", "text": "hi"}])))
        self.assertTrue(self.names.mentioned_in(*private_orgs.strings({"files": [{"name": "IES report.pdf"}]})))
        self.assertFalse(self.names.mentioned_in(*private_orgs.strings({"blocks": [{"block_id": "iEs"}]})))


class Loading(unittest.TestCase):
    def test_stops_without_a_list(self):
        with tempfile.TemporaryDirectory() as d:
            for value in ("", "  \n", "# only a comment\n"):
                env = {"PRIVATE_ORGS": value, "PRIVATE_ORGS_FILE": f"{d}/missing.txt"}
                with mock.patch.dict(os.environ, env), self.assertRaises(SystemExit):
                    private_orgs.load()

    def test_secret_wins_over_the_file(self):
        with mock.patch.dict(os.environ, {"PRIVATE_ORGS": "Made Up Org"}):
            self.assertTrue(private_orgs.load().mentioned_in("made up org"))

    def test_names_are_hidden_on_github(self):
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            self.assertEqual(private_orgs.hidden("Made Up Org"), "[hidden]")
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}):
            self.assertEqual(private_orgs.hidden("Made Up Org"), "Made Up Org")


if __name__ == "__main__":
    unittest.main()
