"""Load the upstream, publication, and feed configuration."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPOSITORY_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class Publication:
    id: str
    title: str
    issue_prefix: str


@dataclass(frozen=True)
class Config:
    repository: str
    ref: str
    title: str
    issues_per_publication: int
    publications: tuple[Publication, ...]

    @classmethod
    def load(cls, path: Path) -> "Config":
        with path.open("rb") as config_file:
            data = tomllib.load(config_file)
        try:
            upstream = data["upstream"]
            feed = data["feed"]
            publications = data["publications"]
            repository = upstream["repository"]
            ref = upstream["ref"]
            feed_title = feed["title"]
            limit = feed["issues_per_publication"]
            if not isinstance(repository, str) or not REPOSITORY_NAME.fullmatch(repository):
                raise ValueError("upstream.repository must use the owner/repository format.")
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError("upstream.ref must be a nonempty branch, tag, or commit.")
            if not isinstance(feed_title, str) or not feed_title.strip() or not feed_title.isprintable():
                raise ValueError("feed.title must be a nonempty single line.")
            if type(limit) is not int or limit < 1:
                raise ValueError("feed.issues_per_publication must be a positive integer.")

            enabled = []
            for publication_id, entry in publications.items():
                if not re.fullmatch(r"[A-Za-z0-9_-]+", publication_id):
                    raise ValueError(f"Invalid publication ID: {publication_id!r}.")
                title = entry["title"]
                prefix = entry.get("issue_prefix", "")
                if not isinstance(title, str) or not title.strip() or not title.isprintable():
                    raise ValueError(f"{publication_id}: title must be a nonempty single line.")
                if not isinstance(prefix, str) or "/" in prefix:
                    raise ValueError(f"{publication_id}: issue_prefix must be a path segment prefix.")
                if type(entry["enabled"]) is not bool:
                    raise ValueError(f"{publication_id}: enabled must be true or false.")
                if entry["enabled"]:
                    enabled.append(Publication(publication_id, title, prefix))
        except (AttributeError, KeyError, TypeError) as error:
            raise ValueError("Invalid config.toml structure. See config.toml and README.md.") from error
        return cls(repository, ref, feed_title, limit, tuple(enabled))
