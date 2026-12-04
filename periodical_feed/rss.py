"""Serialize recent EPUB issues as RSS 2.0."""

from collections import Counter
from collections.abc import Mapping
from xml.etree import ElementTree as ET

from .config import Config
from .upstream import Issue


def select_recent_issues(config: Config, issues: list[Issue]) -> list[Issue]:
    counts: Counter[str] = Counter()
    recent = []
    for issue in sorted(issues, key=lambda issue: (-issue.date.toordinal(), issue.publication.id)):
        publication_id = issue.publication.id
        if counts[publication_id] < config.issues_per_publication:
            recent.append(issue)
            counts[publication_id] += 1
    return recent


def build_feed(
    config: Config, issues: list[Issue], downloads: Mapping[Issue, tuple[str, int]] | None = None
) -> bytes:
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = config.title
    ET.SubElement(channel, "link").text = f"https://github.com/{config.repository}"
    ET.SubElement(channel, "description").text = "Recent EPUB issues from the upstream archive."

    for issue in select_recent_issues(config, issues):
        publication_id = issue.publication.id
        item = ET.SubElement(channel, "item")
        issue_date = issue.date.isoformat()
        download_url, size = (
            (issue.download_url, issue.size) if downloads is None else downloads[issue]
        )
        # Use the same title across refreshes so clients can turn it into a local filename.
        ET.SubElement(item, "title").text = f"{issue.publication.title} - {issue_date}"
        ET.SubElement(item, "link").text = download_url
        ET.SubElement(item, "guid", isPermaLink="false").text = f"{publication_id}/{issue_date}"
        ET.SubElement(item, "category").text = publication_id
        ET.SubElement(
            item,
            "enclosure",
            url=download_url,
            length=str(size),
            type="application/epub+zip",
        )

    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
