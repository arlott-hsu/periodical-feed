"""Discover EPUB files in current issues and year archives."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from urllib.parse import quote

from .config import Publication
from .github import GitHub

ISSUE_DATE = re.compile(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}")
ARCHIVE_YEAR = re.compile(r"[0-9]{4}")


@dataclass(frozen=True)
class Issue:
    publication: Publication
    date: date
    path: str
    size: int
    repository: str
    commit: str
    blob_sha: str

    @property
    def download_url(self) -> str:
        return f"https://raw.githubusercontent.com/{self.repository}/{self.commit}/{quote(self.path)}"


def _tree_entries(github: GitHub, tree_sha: str, root: str = "") -> Iterable[dict]:
    tree = github.get(f"/git/trees/{tree_sha}?recursive=1")
    if tree["truncated"]:
        # GitHub can truncate large recursive trees. Walk individual trees in that case.
        tree = github.get(f"/git/trees/{tree_sha}")
        if tree["truncated"]:
            raise RuntimeError(f"GitHub returned an incomplete directory listing for {root}.")
        for entry in tree["tree"]:
            path = f"{root}{entry['path']}"
            yield {**entry, "path": path}
            if entry["type"] == "tree":
                yield from _tree_entries(github, entry["sha"], f"{path}/")
        return
    for entry in tree["tree"]:
        yield {**entry, "path": f"{root}{entry['path']}"}


def discover_issues(
    github: GitHub, ref: str, publications: tuple[Publication, ...]
) -> list[Issue]:
    if not publications:
        return []

    revision = github.get(f"/commits/{quote(ref, safe='')}")
    commit = revision["sha"]
    root = github.get(f"/git/trees/{revision['commit']['tree']['sha']}")
    if root["truncated"]:
        raise RuntimeError("GitHub returned an incomplete upstream root directory.")
    directories = {
        entry["path"]: entry["sha"]
        for entry in root["tree"]
        if entry["type"] == "tree"
    }
    issues: dict[tuple[str, date], Issue] = {}
    for publication in publications:
        if publication.id not in directories:
            raise RuntimeError(f"Upstream publication directory is missing: {publication.id}.")
        entries = _tree_entries(github, directories[publication.id])
        for entry in entries:
            path = entry["path"]
            parts = path.split("/")
            if (
                entry["type"] != "blob"
                or entry["mode"] not in ("100644", "100755")
                or not path.lower().endswith(".epub")
                or entry["size"] <= 0
                or len(parts) not in (2, 3)
                or (len(parts) == 3 and not ARCHIVE_YEAR.fullmatch(parts[0]))
            ):
                continue
            issue_dir = parts[-2]
            if not issue_dir.startswith(publication.issue_prefix):
                continue
            issue_date = issue_dir.removeprefix(publication.issue_prefix)
            if not ISSUE_DATE.fullmatch(issue_date):
                continue
            try:
                issue_day = date.fromisoformat(issue_date.replace(".", "-"))
            except ValueError:
                continue
            key = (publication.id, issue_day)
            issue = Issue(
                publication,
                issue_day,
                f"{publication.id}/{path}",
                entry["size"],
                github.repository,
                commit,
                entry["sha"],
            )
            current = issues.get(key)
            # Prefer a current issue directory when both it and its archived copy exist.
            if current is None or (issue.path.count("/"), issue.path) < (
                current.path.count("/"), current.path
            ):
                issues[key] = issue
    return sorted(issues.values(), key=lambda issue: (issue.date, issue.publication.id))
