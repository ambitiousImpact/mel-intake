"""
Organisations AIM keeps private.

Nothing that mentions one of them is imported, posted or logged. This repo is public, so the
list itself never goes in the code, a commit or a run log: it's the PRIVATE_ORGS secret on
GitHub, and a file on the Mac for local runs (~/.aim-private/private-orgs.txt, or wherever
PRIVATE_ORGS_FILE points).

One term per line: a name, an acronym, a web domain, a person, a Slack user ID. Matching
ignores case, accents and punctuation, and only whole words count. A line starting "unless"
is an exception to the line above it, for an acronym two organisations share. Lines starting
"#" are comments.

If the list is missing or empty the job stops, rather than run without it.
"""

import os
import re
import unicodedata
from pathlib import Path

DEFAULT_FILE = Path.home() / ".aim-private" / "private-orgs.txt"


def _norm(s: str) -> str:
    """Lower case, no accents, and every run of anything but letters and digits as one space."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    return f" {re.sub(r'[^a-z0-9]+', ' ', s).strip()} "


class Names:
    """A list of terms that text can be checked against."""

    def __init__(self, lines) -> None:
        self.terms: list[tuple[str, list[str]]] = []  # (term, exceptions), all normalised
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().startswith("unless ") and self.terms:
                self.terms[-1][1].append(_norm(line[len("unless "):]))
            elif _norm(line).strip():
                self.terms.append((_norm(line), []))

    def mentioned_in(self, *texts) -> bool:
        """True if any of the texts mentions a term. The texts are read together, so an
        exception in one covers a term in another."""
        text = " ".join(_norm(t) for t in texts if t)
        return any(term in text and not any(u in text for u in unless) for term, unless in self.terms)


def load() -> Names:
    """The private list. Stops the job if there isn't one."""
    text = os.environ.get("PRIVATE_ORGS") or ""
    if not text.strip():
        path = Path(os.environ.get("PRIVATE_ORGS_FILE") or DEFAULT_FILE)
        text = path.read_text(encoding="utf-8") if path.exists() else ""
    names = Names(text.splitlines())
    if not names.terms:
        raise SystemExit("No private organisations list, so nothing was run. Set the PRIVATE_ORGS secret on "
                         "GitHub, or PRIVATE_ORGS_FILE on this computer (see README, 'Private organisations').")
    return names


def strings(x):
    """Every piece of text in a Slack message (or list of them): what was typed, who by, file names,
    links. Leaves out Slack's random block ids, which could spell an acronym by chance."""
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for k, v in x.items():
            if k not in ("block_id", "client_msg_id"):
                yield from strings(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from strings(v)


def hidden(value):
    """For log lines: the value on your own computer, "[hidden]" on GitHub, where anyone can read the log."""
    return "[hidden]" if on_github() else value


def on_github() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"
