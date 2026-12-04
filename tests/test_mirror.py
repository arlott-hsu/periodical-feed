"""Verify the bounded mirror and its reusable release assets."""

import hashlib
import json
import unittest
from dataclasses import replace
from datetime import date
from urllib.error import URLError
from unittest.mock import ANY, Mock, call, patch
from xml.etree import ElementTree as ET

from periodical_feed.__main__ import main
from periodical_feed.config import Config, Publication
from periodical_feed.epub import RepairResult
from periodical_feed.github import GitHub, GitHubError
from periodical_feed.mirror import _asset_identity, _asset_name, _download, mirror_issues
from periodical_feed.upstream import Issue

UPSTREAM = "owner/upstream"
REPOSITORY = "owner/feed"
ECONOMIST = Publication("01_economist", "The Economist", "te_")
WIRED = Publication("05_wired", "Wired", "")


def issue_for(publication: Publication, day: int) -> Issue:
    return Issue(
        publication, date(2026, 11, day), "issue.epub", 100, UPSTREAM, "commit", "a" * 40
    )


def asset_for(issue: Issue, size: int, *, name: str | None = None, asset_id: int = 7) -> dict:
    name = name or _asset_name(issue)
    return {
        "id": asset_id,
        "name": name,
        "state": "uploaded",
        "browser_download_url": f"https://github.com/{REPOSITORY}/releases/download/epub-mirror-2026/{name}",
        "size": size,
    }


def release_body(index: dict[str, str]) -> str:
    metadata = json.dumps(index, sort_keys=True, separators=(",", ":"))
    return f"Existing release notes.\n\n<!-- periodical-feed-assets\n{metadata}\n-->"


class MirrorTest(unittest.TestCase):
    def test_reuses_existing_asset_even_when_upstream_commit_changes(self) -> None:
        issue = issue_for(ECONOMIST, 28)
        github = Mock(spec=GitHub, repository=REPOSITORY)
        earlier = replace(issue, commit="earlier-commit")
        github.get.return_value = {"id": 42, "body": release_body({_asset_name(earlier): _asset_identity(earlier, 7)})}
        github.request.return_value = [asset_for(earlier, 111)]

        with patch("periodical_feed.mirror._download") as download:
            assets = mirror_issues(github, [issue])

        download.assert_not_called()
        github.upload_asset.assert_not_called()
        github.request.assert_called_once_with("GET", "/releases/42/assets?per_page=100&page=1")
        self.assertEqual(assets[issue], (asset_for(issue, 111)["browser_download_url"], 111))

    def test_creates_release_and_uploads_original_and_repaired_issues(self) -> None:
        first, second = issue_for(ECONOMIST, 28), issue_for(WIRED, 2)
        github = Mock(spec=GitHub, repository=REPOSITORY)
        github.get.side_effect = GitHubError("Release not found", 404)
        github.request.side_effect = [{"id": 42}, [], None]
        github.upload_asset.side_effect = [asset_for(first, 5), asset_for(second, 8)]

        def fix(source, destination):
            if source.read_bytes() == b"original":
                destination.write_bytes(b"fixed")
                return RepairResult(linked_headings=1)
            return RepairResult()

        def download(issue, destination):
            destination.write_bytes(b"original" if issue == first else b"raw epub")

        with (
            patch("periodical_feed.mirror._download", side_effect=download),
            patch("periodical_feed.mirror.repair_epub", side_effect=fix),
        ):
            result = mirror_issues(github, [first, second])

        create = github.request.call_args_list[0].args
        self.assertEqual(create[:2], ("POST", "/releases"))
        self.assertEqual(create[2]["tag_name"], "epub-mirror-2026")
        self.assertEqual(create[2]["make_latest"], "false")
        self.assertEqual(github.upload_asset.call_args_list[0].args[1], "economist-2026-11-28.epub")
        self.assertEqual(github.upload_asset.call_args_list[0].args[2].name, "fixed.epub")
        self.assertEqual(github.upload_asset.call_args_list[1].args[2].name, "original.epub")
        self.assertEqual([item[1] for item in result.values()], [5, 8])

    def test_replaces_only_the_fixed_filename(self) -> None:
        original = issue_for(ECONOMIST, 28)
        updated = replace(original, blob_sha="b" * 40)
        github = Mock(spec=GitHub, repository=REPOSITORY)
        current = asset_for(original, 111)
        versioned = asset_for(original, 112, name="economist-2026-11-28-v2.epub", asset_id=8)
        old_index = {
            current["name"]: _asset_identity(original, current["id"]),
            versioned["name"]: f"{original.blob_sha}:r2",
        }
        github.get.return_value = {"id": 42, "body": release_body(old_index)}
        github.request.side_effect = [[current, versioned], None, None]
        replacement = asset_for(updated, 4, asset_id=12)
        github.upload_asset.return_value = replacement

        with (
            patch("periodical_feed.mirror._download", side_effect=lambda _, path: path.write_bytes(b"epub")),
            patch("periodical_feed.mirror.repair_epub", return_value=RepairResult()),
        ):
            result = mirror_issues(github, [updated])

        new_index = {
            current["name"]: _asset_identity(updated, replacement["id"]),
            versioned["name"]: old_index[versioned["name"]],
        }
        self.assertEqual(result[updated], (current["browser_download_url"], 4))
        self.assertEqual(
            github.mock_calls[2:],
            [
                call.request("DELETE", "/releases/assets/7"),
                call.upload_asset(42, "economist-2026-11-28.epub", ANY),
                call.request("PATCH", "/releases/42", {"body": release_body(new_index)}),
            ],
        )

    def test_deletes_an_incomplete_asset_before_retrying(self) -> None:
        issue = issue_for(ECONOMIST, 28)
        github = Mock(spec=GitHub, repository=REPOSITORY)
        name = _asset_name(issue)
        github.get.return_value = {"id": 42, "body": release_body({name: _asset_identity(issue, 7)})}
        github.request.side_effect = [[{"name": name, "id": 7, "state": "starter"}], None, None]
        github.upload_asset.return_value = asset_for(issue, 4, asset_id=8)

        with (
            patch("periodical_feed.mirror._download", side_effect=lambda _, path: path.write_bytes(b"epub")),
            patch("periodical_feed.mirror.repair_epub", return_value=RepairResult()),
        ):
            mirror_issues(github, [issue])

        self.assertEqual(
            github.mock_calls[2:],
            [
                call.request("DELETE", "/releases/assets/7"),
                call.upload_asset(42, name, ANY),
                call.request("PATCH", "/releases/42", {"body": release_body({name: _asset_identity(issue, 8)})}),
            ],
        )

    def test_reuses_an_identical_asset_after_a_repair_revision_changes(self) -> None:
        issue = issue_for(ECONOMIST, 28)
        github = Mock(spec=GitHub, repository=REPOSITORY)
        name = _asset_name(issue)
        github.get.return_value = {"id": 42, "body": release_body({name: f"{issue.blob_sha}:r2"})}
        data = b"fixed"
        asset = {**asset_for(issue, len(data)), "digest": f"sha256:{hashlib.sha256(data).hexdigest()}"}
        github.request.side_effect = [[asset], None]

        def repair(_, destination):
            destination.write_bytes(data)
            return RepairResult(removed_pages=1)

        with (
            patch("periodical_feed.mirror._download", side_effect=lambda _, path: path.write_bytes(b"original")),
            patch("periodical_feed.mirror.repair_epub", side_effect=repair),
        ):
            result = mirror_issues(github, [issue])

        github.upload_asset.assert_not_called()
        github.request.assert_called_with(
            "PATCH", "/releases/42", {"body": release_body({name: _asset_identity(issue, asset["id"])})}
        )
        self.assertEqual(result[issue], (asset["browser_download_url"], len(data)))

    def test_verifies_an_asset_that_does_not_match_the_cached_id(self) -> None:
        issue = issue_for(ECONOMIST, 28)
        github = Mock(spec=GitHub, repository=REPOSITORY)
        name = _asset_name(issue)
        github.get.return_value = {"id": 42, "body": release_body({name: _asset_identity(issue, 7)})}
        github.request.side_effect = [[asset_for(issue, 8, asset_id=8)], None, None]
        replacement = asset_for(issue, 5, asset_id=9)
        github.upload_asset.return_value = replacement

        def repair(_, destination):
            destination.write_bytes(b"fixed")
            return RepairResult(removed_pages=1, cover_made_linear=True)

        with (
            patch("periodical_feed.mirror._download", side_effect=lambda _, path: path.write_bytes(b"original")),
            patch("periodical_feed.mirror.repair_epub", side_effect=repair),
        ):
            result = mirror_issues(github, [issue])

        github.upload_asset.assert_called_once_with(42, name, ANY)
        self.assertEqual(result[issue], (replacement["browser_download_url"], 5))

    def test_failed_replacement_does_not_record_a_new_asset(self) -> None:
        issue = issue_for(ECONOMIST, 28)
        github = Mock(spec=GitHub, repository=REPOSITORY)
        name = _asset_name(issue)
        github.get.return_value = {"id": 42, "body": release_body({name: f"{issue.blob_sha}:r2"})}
        github.request.side_effect = [[asset_for(issue, 8)], None]
        github.upload_asset.side_effect = GitHubError("Upload failed")

        with (
            patch("periodical_feed.mirror._download", side_effect=lambda _, path: path.write_bytes(b"epub")),
            patch("periodical_feed.mirror.repair_epub", return_value=RepairResult()),
            self.assertRaisesRegex(RuntimeError, "Upload failed"),
        ):
            mirror_issues(github, [issue])

        self.assertEqual(
            github.mock_calls[2:],
            [call.request("DELETE", "/releases/assets/7"), call.upload_asset(42, name, ANY)],
        )

    def test_rejects_a_filename_collision_before_updating_any_release(self) -> None:
        issue = issue_for(ECONOMIST, 28)
        collision = replace(issue, publication=replace(ECONOMIST, id="09_economist"))
        github = Mock(spec=GitHub, repository=REPOSITORY)
        with self.assertRaisesRegex(ValueError, "More than one issue"):
            mirror_issues(github, [issue, collision])
        self.assertEqual(github.mock_calls, [])

    def test_retries_a_transient_upstream_download_failure(self) -> None:
        source = Mock()
        with (
            patch("periodical_feed.mirror._download_once", side_effect=[URLError("Connection lost"), None]) as download,
            patch("periodical_feed.mirror.sleep"),
            self.assertLogs("periodical_feed.mirror", level="WARNING"),
        ):
            _download(issue_for(ECONOMIST, 28), source)
        self.assertEqual(download.call_count, 2)


class PublishTest(unittest.TestCase):
    def test_only_the_current_rss_window_is_mirrored(self) -> None:
        config = Config(UPSTREAM, "master", "Periodicals", 1, (ECONOMIST, WIRED))
        older = issue_for(ECONOMIST, 14)
        latest = issue_for(ECONOMIST, 28)
        wired = issue_for(WIRED, 2)
        downloads = {
            issue: (asset_for(issue, 210)["browser_download_url"], 210) for issue in (latest, wired)
        }

        with (
            patch("sys.argv", ["periodical_feed", "--mirror"]),
            patch.dict("os.environ", {"GITHUB_REPOSITORY": REPOSITORY, "GH_TOKEN": "example"}),
            patch("periodical_feed.__main__.Config.load", return_value=config),
            patch("periodical_feed.__main__.discover_issues", return_value=[older, wired, latest]),
            patch("periodical_feed.__main__.mirror_issues", return_value=downloads) as mirror,
            patch("periodical_feed.__main__._write_feed") as write_feed,
        ):
            self.assertEqual(main(), 0)

        self.assertEqual(mirror.call_args.args[1], [latest, wired])
        entries = ET.fromstring(write_feed.call_args.args[1]).findall("channel/item")
        self.assertEqual(len(entries), 2)
        for entry, issue in zip(entries, [latest, wired], strict=True):
            url, size = downloads[issue]
            self.assertEqual(entry.findtext("link"), url)
            self.assertEqual(entry.find("enclosure").get("url"), url)
            self.assertEqual(entry.find("enclosure").get("length"), str(size))

    def test_a_failed_mirror_leaves_the_existing_feed_untouched(self) -> None:
        config = Config(UPSTREAM, "master", "Periodicals", 1, (ECONOMIST,))
        with (
            patch("sys.argv", ["periodical_feed", "--mirror"]),
            patch.dict("os.environ", {"GITHUB_REPOSITORY": REPOSITORY, "GH_TOKEN": "example"}),
            patch("periodical_feed.__main__.Config.load", return_value=config),
            patch("periodical_feed.__main__.discover_issues", return_value=[issue_for(ECONOMIST, 28)]),
            patch("periodical_feed.__main__.mirror_issues", side_effect=GitHubError("Upload failed")),
            patch("periodical_feed.__main__._write_feed") as write_feed,
            self.assertLogs("periodical_feed.__main__", level="ERROR"),
        ):
            self.assertEqual(main(), 1)
        write_feed.assert_not_called()
