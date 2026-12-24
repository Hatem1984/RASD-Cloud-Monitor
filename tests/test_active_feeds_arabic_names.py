"""Every active feed needs an Arabic display name.

The coverage sentence in the email names the source that could not be read. A
feed id missing from FEED_NAME_AR falls back to its internal English name, and
the 24 Dec 13:00 report showed "Asharq Al-Awsat Arabic native RSS" to an Arabic
reader. This guard keeps that from recurring for any feed added later.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARABIC = re.compile(r"[\u0600-\u06FF]")


def _config():
    return json.loads(
        (ROOT / "sources_newsroom_active.json").read_text(encoding="utf-8"))


def _feed_names():
    source = (ROOT / "scheduled_rasd.py").read_text(encoding="utf-8")
    block = re.search(r"FEED_NAME_AR = \{(.*?)\n\}", source, re.S)
    assert block is not None, "FEED_NAME_AR block not found"
    return dict(re.findall(r'"([a-z0-9_]+)":\s*"([^"]+)"', block.group(1)))


def test_every_active_feed_has_an_arabic_display_name():
    names = _feed_names()
    missing = [feed["id"] for feed in _config()["feeds"]
               if feed["id"] not in names]
    assert not missing, "feeds without FEED_NAME_AR entry: %r" % missing
    not_arabic = [feed["id"] for feed in _config()["feeds"]
                  if not ARABIC.search(names[feed["id"]])]
    assert not not_arabic, "display names not in Arabic: %r" % not_arabic
