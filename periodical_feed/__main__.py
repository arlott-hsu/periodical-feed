"""Build the static RSS feed from the configured upstream repository."""

import argparse
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .config import REPOSITORY_NAME, Config
from .github import GitHub
from .mirror import mirror_issues
from .rss import build_feed, select_recent_issues
from .upstream import discover_issues

LOGGER = logging.getLogger(__name__)


def _write_feed(output: Path, feed: bytes) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=output.parent, prefix=".feed-", delete=False) as handle:
            temp_path = Path(handle.name)
            handle.write(feed)
        temp_path.chmod(0o644)
        temp_path.replace(output)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Build an RSS feed of recent EPUB issues.")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--output", type=Path, default=Path("site/feed.xml"))
    parser.add_argument("--mirror", action="store_true", help="Publish current issues to GitHub Releases")
    args = parser.parse_args()
    try:
        config = Config.load(args.config)
        issues = discover_issues(GitHub(config.repository), config.ref, config.publications)
        recent = select_recent_issues(config, issues)
        downloads = None
        if args.mirror:
            repository = os.environ.get("GITHUB_REPOSITORY", "")
            token = os.environ.get("GH_TOKEN", "")
            if not REPOSITORY_NAME.fullmatch(repository) or not token:
                raise ValueError("--mirror requires GITHUB_REPOSITORY and GH_TOKEN.")
            downloads = mirror_issues(GitHub(repository, token), recent)
        _write_feed(args.output, build_feed(config, recent, downloads))
    except (KeyError, TypeError) as error:
        LOGGER.error("Unexpected GitHub response (%s).", type(error).__name__)
        return 1
    except (OSError, RuntimeError, ValueError) as error:
        LOGGER.error("%s", error)
        return 1
    LOGGER.info("Wrote %s with %d issues.", args.output, len(recent))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
