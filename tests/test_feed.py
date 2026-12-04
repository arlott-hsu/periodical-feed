"""Verify upstream issue discovery and the RSS contract used by devices."""

import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree as ET

from periodical_feed.config import Config, Publication
from periodical_feed.github import GitHub
from periodical_feed.rss import build_feed
from periodical_feed.upstream import Issue, discover_issues

ECONOMIST = Publication("01_economist", "The Economist", "te_")
WIRED = Publication("05_wired", "Wired", "")
REPOSITORY = "owner/periodicals"


def tree_entry(path: str, *, entry_type: str = "blob", mode: str = "100644") -> dict:
    return {"path": path, "type": entry_type, "sha": path, "size": 15, "mode": mode}


class DiscoveryTest(unittest.TestCase):
    def test_scans_archive_and_current_dates_and_waits_for_epub(self) -> None:
        github = Mock(spec=GitHub, repository=REPOSITORY)
        responses = {
            "/commits/master": {"sha": "revision", "commit": {"tree": {"sha": "root"}}},
            "/git/trees/root": {
                "truncated": False,
                "tree": [tree_entry(ECONOMIST.id, entry_type="tree")],
            },
            f"/git/trees/{ECONOMIST.id}?recursive=1": {
                "truncated": False,
                "tree": [
                    tree_entry("2026/te_2026.11.08/archived.epub"),
                    tree_entry("te_2026.11.08/current #1.epub"),
                    tree_entry("2026/te_2026.11.01/only-archived.epub"),
                    tree_entry("te_2026.11.15/issue.pdf"),
                    tree_entry("te_2026.11.22/symlink.epub", mode="120000"),
                    tree_entry("te_2026.11.31/bad-date.epub"),
                ],
            },
        }
        github.get.side_effect = responses.__getitem__

        first, second = discover_issues(github, "master", (ECONOMIST,))

        self.assertEqual(first.date, date(2026, 11, 1))
        self.assertEqual(second.date, date(2026, 11, 8))
        self.assertIn("/revision/01_economist/te_2026.11.08/current%20%231.epub", second.download_url)


class RSSTest(unittest.TestCase):
    def setUp(self) -> None:
        self.config = Config(REPOSITORY, "master", "English & World Periodicals", 1, (ECONOMIST, WIRED))

    def test_limits_issues_per_publication_and_exposes_download_urls(self) -> None:
        older = Issue(ECONOMIST, date(2026, 11, 1), "older.epub", 100, REPOSITORY, "revision", "a")
        latest = Issue(ECONOMIST, date(2026, 11, 8), "latest.epub", 200, REPOSITORY, "revision", "b")
        wired = Issue(WIRED, date(2026, 11, 2), "wired.epub", 300, REPOSITORY, "revision", "c")

        root = ET.fromstring(build_feed(self.config, [older, wired, latest]))
        self.assertEqual(root.get("version"), "2.0")
        self.assertEqual(root.findtext("channel/title"), self.config.title)
        first_item, second_item = root.findall("channel/item")
        self.assertEqual(first_item.findtext("title"), "The Economist - 2026-11-08")
        self.assertEqual(second_item.findtext("title"), "Wired - 2026-11-02")
        self.assertEqual(first_item.findtext("link"), latest.download_url)
        self.assertEqual(first_item.find("enclosure").attrib, {
            "url": latest.download_url, "length": "200", "type": "application/epub+zip"
        })

    def test_keeps_same_identity_after_upstream_rename(self) -> None:
        before = Issue(ECONOMIST, date(2026, 11, 8), "current.epub", 200, REPOSITORY, "original", "blob")
        after = replace(before, path="2026/archive.epub", commit="updated")
        original = ET.fromstring(build_feed(self.config, [before])).find("channel/item")
        updated = ET.fromstring(build_feed(self.config, [after])).find("channel/item")

        self.assertEqual(original.findtext("guid"), "01_economist/2026-11-08")
        self.assertEqual(original.find("guid").get("isPermaLink"), "false")
        self.assertEqual(original.findtext("guid"), updated.findtext("guid"))
        self.assertEqual(original.findtext("title"), updated.findtext("title"))
        self.assertNotEqual(original.findtext("link"), updated.findtext("link"))

    def test_default_configuration_enables_all_publications(self) -> None:
        config = Config.load(Path("config.toml"))
        self.assertEqual(len(config.publications), 4)
        self.assertEqual(config.issues_per_publication, 8)
