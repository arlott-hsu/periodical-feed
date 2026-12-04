"""Read repository metadata and publish assets through the GitHub REST API."""

import json
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

EPUB_MIME_TYPE = "application/epub+zip"


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class GitHub:
    def __init__(self, repository: str, token: str = "") -> None:
        self.repository = repository
        self.token = token

    def get(self, path: str) -> dict:
        payload = self.request("GET", path)
        if not isinstance(payload, dict):
            raise GitHubError(f"GitHub GET {path} returned an unexpected response.")
        return payload

    def request(self, method: str, path: str, body: dict | None = None) -> Any:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        data = json.dumps(body).encode() if body is not None else None
        request = Request(
            f"https://api.github.com/repos/{self.repository}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        return self._send(request, path)

    def upload_asset(self, release_id: int, name: str, source: Path) -> dict:
        query = urlencode({"name": name})
        path = f"/releases/{release_id}/assets?{query}"
        with source.open("rb") as file:
            request = Request(
                f"https://uploads.github.com/repos/{self.repository}{path}",
                data=file,
                headers={
                    "Content-Type": EPUB_MIME_TYPE,
                    "Content-Length": str(source.stat().st_size),
                },
                method="POST",
            )
            payload = self._send(request, path)
        if not isinstance(payload, dict):
            raise GitHubError(f"GitHub upload of {name} returned an unexpected response.")
        return payload

    def _send(self, request: Request, path: str) -> Any:
        method = request.get_method()
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("User-Agent", "periodical-feed")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if self.token:
            request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        try:
            with urlopen(request, timeout=60) as response:
                return None if response.status == 204 else json.load(response)
        except HTTPError as error:
            error.close()
            raise GitHubError(f"GitHub {method} {path} returned HTTP {error.code}.", error.code) from error
        except (HTTPException, OSError) as error:
            raise GitHubError(f"GitHub {method} {path} request failed.") from error
        except ValueError as error:
            raise GitHubError(f"GitHub {method} {path} returned invalid JSON.") from error
