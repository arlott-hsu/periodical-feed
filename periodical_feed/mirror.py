"""Publish the selected issues under stable GitHub Release asset names."""

import hashlib
import json
import logging
import re
import ssl
from collections import defaultdict
from http.client import HTTPException
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .epub import repair_epub
from .github import GitHub, GitHubError
from .upstream import Issue

LOGGER = logging.getLogger(__name__)
_REPAIR_REVISION = 3
_INDEX_HEADING = "<!-- periodical-feed-assets"
_INDEX = re.compile(r"^<!-- periodical-feed-assets\n([^\n]+)\n-->$", re.MULTILINE)


def _asset_name(issue: Issue) -> str:
    slug = re.sub(r"^[0-9]+_", "", issue.publication.id).replace("_", "-").lower()
    return f"{slug}-{issue.date}.epub"


def _asset_identity(issue: Issue, asset_id: int) -> str:
    return f"{issue.blob_sha}:r{_REPAIR_REVISION}:{asset_id}"


def _get_release(github: GitHub, year: int) -> dict:
    tag = f"epub-mirror-{year}"
    try:
        release = github.get(f"/releases/tags/{tag}")
    except GitHubError as error:
        if error.status != 404:
            raise
        release = github.request(
            "POST",
            "/releases",
            {
                "tag_name": tag,
                "name": f"EPUB Mirror {year}",
                "body": "EPUB downloads for issues in the periodical RSS feed.",
                "make_latest": "false",
            },
        )
    if release.get("draft"):
        raise ValueError(f"Release {tag} is a draft and cannot provide public download URLs.")
    return release


def _release_assets(github: GitHub, release_id: int) -> dict[str, dict]:
    assets = {}
    for page in count(1):
        batch = github.request("GET", f"/releases/{release_id}/assets?per_page=100&page={page}")
        if not isinstance(batch, list):
            raise ValueError(f"Unexpected asset list for release {release_id}.")
        for asset in batch:
            assets[asset["name"]] = asset
        if len(batch) < 100:
            return assets


def _load_asset_index(release: dict) -> dict[str, str]:
    body = release.get("body") or ""
    match = _INDEX.search(body)
    if _INDEX_HEADING in body and match is None:
        raise ValueError("The release asset index is malformed.")
    index = json.loads(match[1]) if match else {}
    if not isinstance(index, dict):
        raise ValueError("The release asset index is invalid.")
    return index


def _save_asset_index(github: GitHub, release: dict, index: dict[str, str]) -> None:
    body = release.get("body") or ""
    match = _INDEX.search(body)
    encoded = json.dumps(index, sort_keys=True, separators=(",", ":"))
    metadata = f"{_INDEX_HEADING}\n{encoded}\n-->"
    if match:
        body = body[:match.start()] + metadata + body[match.end():]
    else:
        body = f"{body}\n\n{metadata}" if body else metadata
    github.request("PATCH", f"/releases/{release['id']}", {"body": body})
    release["body"] = body


def _download(issue: Issue, destination: Path) -> None:
    request = Request(
        issue.download_url,
        headers={"User-Agent": "periodical-feed", "Accept-Encoding": "identity"},
    )
    last_error: Exception
    for attempt in range(3):
        try:
            _download_once(issue, request, destination)
        except HTTPError as error:
            error.close()
            if error.code != 429 and error.code < 500:
                raise
            last_error = error
        except (HTTPException, URLError, TimeoutError, ConnectionError, ssl.SSLError) as error:
            last_error = error
        else:
            return
        if attempt < 2:
            LOGGER.warning("Retrying upstream EPUB download for %s %s.", issue.publication.title, issue.date)
            sleep(2**attempt)
    raise RuntimeError("The upstream EPUB download failed after three attempts.") from last_error


def _download_once(issue: Issue, request: Request, destination: Path) -> None:
    checksum = hashlib.sha1(f"blob {issue.size}\0".encode(), usedforsecurity=False)
    size = 0
    with urlopen(request, timeout=60) as response, destination.open("wb") as file:
        while chunk := response.read(256 * 1024):
            size += len(chunk)
            if size > issue.size:
                raise ValueError("The EPUB download exceeds the upstream size.")
            checksum.update(chunk)
            file.write(chunk)
    if size != issue.size or checksum.hexdigest() != issue.blob_sha:
        raise ValueError("The EPUB download does not match the upstream Git blob.")


def _download_info(github: GitHub, asset: dict, name: str) -> tuple[str, int]:
    url = asset.get("browser_download_url", "")
    size = asset.get("size")
    parts = urlsplit(url)
    if (
        asset.get("name") != name
        or asset.get("state") != "uploaded"
        or type(asset.get("id")) is not int
        or type(size) is not int
        or size <= 0
        or parts.scheme != "https"
        or parts.netloc != "github.com"
        or not parts.path.lower().startswith(f"/{github.repository.lower()}/releases/download/")
        or not parts.path.endswith(f"/{name}")
    ):
        raise ValueError(f"Invalid download information for release asset {name}.")
    return url, size


def _mirror_issue(
    github: GitHub,
    release_id: int,
    issue: Issue,
    name: str,
    asset: dict | None,
    cached_identity: str | None,
) -> dict:
    uploaded = asset is not None and asset.get("state") == "uploaded"
    if uploaded and cached_identity == _asset_identity(issue, asset["id"]):
        LOGGER.info("Reusing %s.", name)
        return asset

    with TemporaryDirectory(prefix="periodical-mirror-") as directory:
        original = Path(directory) / "original.epub"
        fixed = Path(directory) / "fixed.epub"
        _download(issue, original)
        repaired = repair_epub(original, fixed)
        upload = fixed if repaired else original
        size = upload.stat().st_size
        with upload.open("rb") as file:
            digest = f"sha256:{hashlib.file_digest(file, 'sha256').hexdigest()}"
        if uploaded and asset.get("size") == size and asset.get("digest") == digest:
            LOGGER.info("Reusing byte-identical asset %s.", name)
            return asset

        # GitHub requires the old attachment to be deleted before the name can be reused.
        if asset is not None:
            github.request("DELETE", f"/releases/assets/{asset['id']}")
        replacement = github.upload_asset(release_id, name, upload)
        if replacement.get("size") != size or replacement.get("digest") not in (None, digest):
            raise ValueError(f"GitHub reported unexpected content for {name}.")
    LOGGER.info(
        "%s %s (%d bytes, %d headings linked, %d promo pages removed, cover restored: %s).",
        "Replaced" if uploaded else "Uploaded",
        name, size, repaired.linked_headings, repaired.removed_pages, repaired.cover_made_linear,
    )
    return replacement


def mirror_issues(github: GitHub, issues: list[Issue]) -> dict[Issue, tuple[str, int]]:
    downloads = {}
    years: dict[int, dict[str, Issue]] = defaultdict(dict)
    for issue in issues:
        name = _asset_name(issue)
        year_issues = years[issue.date.year]
        if name in year_issues and year_issues[name] != issue:
            raise ValueError(f"More than one issue maps to the release asset {name}.")
        year_issues[name] = issue

    for year, year_issues in years.items():
        release = _get_release(github, year)
        release_id = release["id"]
        assets = _release_assets(github, release_id)
        index = _load_asset_index(release)
        previous_index = index.copy()
        for name, issue in year_issues.items():
            try:
                asset = _mirror_issue(github, release_id, issue, name, assets.get(name), index.get(name))
                downloads[issue] = _download_info(github, asset, name)
                # Bind the fingerprint to the uploaded asset so a failed run cannot validate a stale index.
                index[name] = _asset_identity(issue, asset["id"])
            except (HTTPException, OSError, RuntimeError, ValueError) as error:
                raise RuntimeError(
                    f"Could not mirror {issue.publication.title} {issue.date}: {error}"
                ) from error
        if index != previous_index:
            _save_asset_index(github, release, index)
    return downloads
