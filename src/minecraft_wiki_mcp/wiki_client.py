"""MediaWiki API client for the Minecraft Wiki.

This module wraps all interaction with the MediaWiki API, providing typed
return values and automatic redirect resolution.  It is designed so that a
future content-processing layer (e.g. a wikitext → Markdown converter) can
be plugged in with minimal changes.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DEFAULT_API_URL = "https://minecraft.wiki/api.php"

# Official list of all Java Edition versions with their release times.
VERSION_MANIFEST_URL = (
    "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
)
VERSION_MANIFEST_TTL = 3600.0

# ---------------------------------------------------------------------------
# Data classes for typed return values
# ---------------------------------------------------------------------------


@dataclass
class SearchResult:
    """A single search hit from the wiki."""

    title: str
    snippet: str


@dataclass
class SectionInfo:
    """Metadata for a single page section."""

    index: int
    title: str
    level: int


@dataclass
class PageSummary:
    """Lead-section wikitext plus section table-of-contents for a page."""

    title: str
    lead_wikitext: str
    sections: list[SectionInfo] = field(default_factory=list)


@dataclass
class PageContent:
    """Full page wikitext content."""

    title: str
    wikitext: str
    sections: list[SectionInfo] = field(default_factory=list)


@dataclass
class SectionContent:
    """Wikitext content of a single section."""

    title: str
    section_index: int
    wikitext: str


@dataclass
class RedirectResult:
    """Result of a redirect resolution."""

    original_title: str
    resolved_title: str
    is_redirect: bool


@dataclass
class Revision:
    """Metadata of one page revision."""

    revid: int
    timestamp: str
    comment: str
    size: int


@dataclass
class PageHistory:
    """Revisions of a page, newest first."""

    title: str
    revisions: list[Revision]
    has_more: bool


@dataclass
class RevisionContent:
    """Raw wikitext of one page revision."""

    revid: int
    timestamp: str
    wikitext: str


@dataclass
class VersionPeriod:
    """The time during which a Java Edition version was the latest one."""

    version: str
    released: datetime
    superseded_by: str | None
    superseded: datetime | None


# ---------------------------------------------------------------------------
# Wiki client
# ---------------------------------------------------------------------------


class WikiClientError(Exception):
    """Raised when a wiki API request fails."""


class WikiClient:
    """Async client for the MediaWiki API.

    Parameters
    ----------
    api_url:
        Full URL to the MediaWiki ``api.php`` endpoint.
    client:
        An ``httpx.AsyncClient`` instance to use for requests.  Passed in
        from the server lifespan so connections are pooled across requests.
    """

    def __init__(self, api_url: str, client: httpx.AsyncClient) -> None:
        self.api_url = api_url
        self._client = client
        self._versions: list[dict[str, Any]] = []
        self._versions_loaded_at = 0.0

    # -- helpers -------------------------------------------------------------

    async def _request(
        self, params: dict[str, Any], method: str = "GET"
    ) -> dict[str, Any]:
        """Execute a MediaWiki API request and return the JSON body."""
        params = {**params, "format": "json", "formatversion": "2"}
        try:
            if method.upper() == "POST":
                resp = await self._client.post(self.api_url, data=params)
            else:
                resp = await self._client.get(self.api_url, params=params)
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        except httpx.HTTPStatusError as exc:
            raise WikiClientError(
                f"Wiki API returned HTTP {exc.response.status_code}"
            ) from exc
        except httpx.RequestError as exc:
            raise WikiClientError(
                f"Wiki API request failed: {exc}"
            ) from exc

        if "error" in data:
            info = data["error"].get("info", "Unknown error")
            raise WikiClientError(f"Wiki API error: {info}")

        return data

    async def expand_templates(self, text: str, title: str) -> str:
        """Expand templates, parser functions, and variables in wikitext.

        Uses ``action=expandtemplates``.
        """
        data = await self._request(
            {
                "action": "expandtemplates",
                "title": title,
                "text": text,
                "prop": "wikitext",
            },
            method="POST",
        )
        return data.get("expandtemplates", {}).get("wikitext", "")

    async def _parse(
        self, title: str, prop: str, revision: int | None = None, **params: Any
    ) -> dict[str, Any]:
        """Run ``action=parse`` on a page, or on one of its old revisions."""
        if revision is None:
            target: dict[str, Any] = {"page": title, "redirects": 1}
        else:
            target = {"oldid": revision}
        data = await self._request(
            {"action": "parse", "prop": prop, **target, **params}
        )
        parse: dict[str, Any] = data.get("parse", {})
        if revision is not None:
            await self._check_revision_page(title, parse.get("title", ""), revision)
        return parse

    async def _check_revision_page(
        self, title: str, revision_title: str, revision: int
    ) -> None:
        """Fail if a revision is from a different page than the requested one.

        MediaWiki looks revisions up by ID alone, so a wrong ID would otherwise
        silently return the content of an unrelated page.
        """
        if title == revision_title:
            return
        resolved = (await self.resolve_redirect(title)).resolved_title
        if resolved != revision_title:
            raise WikiClientError(
                f"Revision {revision} belongs to '{revision_title}', not '{resolved}'"
            )

    # -- public API ----------------------------------------------------------

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        """Search the wiki and return a list of matching pages.

        Uses ``action=query&list=search``.
        """
        data = await self._request(
            {"action": "query", "list": "search", "srsearch": query, "srlimit": limit}
        )
        results = data.get("query", {}).get("search", [])
        return [
            SearchResult(
                title=r["title"],
                snippet=_strip_html_tags(r.get("snippet", "")),
            )
            for r in results
        ]

    async def get_page_summary(
        self, title: str, revision: int | None = None
    ) -> PageSummary:
        """Get the lead section wikitext and section list for a page.

        Automatically resolves redirects.
        """
        parse = await self._parse(title, "wikitext", revision, section=0)
        resolved_title = parse.get("title", title)

        # Parsing section 0 only yields the lead's own metadata, so all
        # sections need a separate call.
        sections = await self.get_sections_list(resolved_title, revision)

        return PageSummary(
            title=resolved_title,
            lead_wikitext=parse.get("wikitext", ""),
            sections=sections,
        )

    async def get_page_content(
        self, title: str, revision: int | None = None
    ) -> PageContent:
        """Get the full wikitext content of a page.

        Automatically resolves redirects.
        """
        parse = await self._parse(title, "wikitext|sections", revision)
        return PageContent(
            title=parse.get("title", title),
            wikitext=parse.get("wikitext", ""),
            sections=_parse_sections(parse.get("sections", [])),
        )

    async def get_section(
        self, title: str, section_index: int, revision: int | None = None
    ) -> SectionContent:
        """Get the wikitext content of a specific section.

        Parameters
        ----------
        title:
            Page title.
        section_index:
            Section index (0 = lead, 1 = first section, …).  Use
            :meth:`get_sections_list` to discover available indices.
        revision:
            Revision ID to read instead of the current version.
        """
        parse = await self._parse(title, "wikitext", revision, section=section_index)
        return SectionContent(
            title=parse.get("title", title),
            section_index=section_index,
            wikitext=parse.get("wikitext", ""),
        )

    async def get_sections_list(
        self, title: str, revision: int | None = None
    ) -> list[SectionInfo]:
        """Get the table-of-contents section list for a page."""
        parse = await self._parse(title, "sections", revision)
        return _parse_sections(parse.get("sections", []))

    async def get_history(
        self,
        title: str,
        limit: int = 20,
        after: datetime | None = None,
        before: datetime | None = None,
    ) -> PageHistory:
        """List a page's revisions, newest first.

        Parameters
        ----------
        after:
            Only include revisions made at or after this time.
        before:
            Only include revisions made strictly before this time.
        """
        params: dict[str, Any] = {
            "action": "query",
            "prop": "revisions",
            "titles": title,
            "rvprop": "ids|timestamp|comment|size",
            "rvlimit": limit,
            "redirects": 1,
        }
        # Revisions are listed backwards in time, so rvstart is the newer bound.
        if before:
            params["rvstart"] = _api_timestamp(before - timedelta(seconds=1))
        if after:
            params["rvend"] = _api_timestamp(after)
        data = await self._request(params)

        pages = data.get("query", {}).get("pages", [])
        if not pages or pages[0].get("missing", False):
            raise WikiClientError(f"Page '{title}' not found")

        return PageHistory(
            title=pages[0]["title"],
            revisions=[
                Revision(
                    revid=r["revid"],
                    timestamp=r["timestamp"],
                    comment=r.get("comment", ""),
                    size=r.get("size", 0),
                )
                for r in pages[0].get("revisions", [])
            ],
            has_more="continue" in data,
        )

    async def get_revisions(
        self, title: str, revids: list[int]
    ) -> tuple[str, list[RevisionContent]]:
        """Get the page title and the wikitext of the given revisions of it."""
        data = await self._request(
            {
                "action": "query",
                "prop": "revisions",
                "revids": "|".join(str(r) for r in revids),
                "rvprop": "ids|timestamp|content",
                "rvslots": "main",
            }
        )
        found: dict[int, tuple[str, RevisionContent]] = {}
        for page in data.get("query", {}).get("pages", []):
            for r in page.get("revisions", []):
                content = r.get("slots", {}).get("main", {}).get("content")
                if content is not None:
                    found[r["revid"]] = (
                        page["title"],
                        RevisionContent(r["revid"], r["timestamp"], content),
                    )

        for revid in revids:
            if revid not in found:
                raise WikiClientError(
                    f"Revision {revid} does not exist or its content is hidden"
                )
            await self._check_revision_page(title, found[revid][0], revid)
        return found[revids[0]][0], [found[r][1] for r in revids]

    async def get_version_period(self, version: str) -> VersionPeriod:
        """Look up when a Java Edition version was released and superseded.

        A release is superseded by the next release, a snapshot by whichever
        version came next.
        """
        versions = await self._get_versions()
        index = next((i for i, v in enumerate(versions) if v["id"] == version), None)
        if index is None:
            raise WikiClientError(
                f"Unknown Java Edition version '{version}'. "
                "Use the after/before dates instead."
            )
        is_release = versions[index]["type"] == "release"
        successor = next(
            (
                v
                for v in versions[index + 1 :]
                if not is_release or v["type"] == "release"
            ),
            None,
        )
        return VersionPeriod(
            version=version,
            released=versions[index]["released"],
            superseded_by=successor["id"] if successor else None,
            superseded=successor["released"] if successor else None,
        )

    async def _get_versions(self) -> list[dict[str, Any]]:
        """Get all Java Edition versions, oldest first (cached)."""
        age = time.monotonic() - self._versions_loaded_at
        if not self._versions or age > VERSION_MANIFEST_TTL:
            try:
                resp = await self._client.get(VERSION_MANIFEST_URL)
                resp.raise_for_status()
                versions = [
                    {
                        "id": v["id"],
                        "type": v["type"],
                        "released": datetime.fromisoformat(v["releaseTime"]),
                    }
                    for v in resp.json()["versions"]
                ]
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                raise WikiClientError(
                    "Could not load the Minecraft version list. "
                    "Use the after/before dates instead."
                ) from exc
            self._versions = sorted(versions, key=lambda v: v["released"])
            self._versions_loaded_at = time.monotonic()
        return self._versions

    async def get_categories_for_page(self, title: str) -> list[str]:
        """Get the categories a page belongs to."""
        data = await self._request(
            {
                "action": "query",
                "titles": title,
                "prop": "categories",
                "cllimit": "max",
                "redirects": 1,
            }
        )

        pages = data.get("query", {}).get("pages", [])
        if not pages:
            raise WikiClientError(f"Page '{title}' not found")

        page = pages[0]
        if page.get("missing", False):
            raise WikiClientError(f"Page '{title}' not found")

        return [cat["title"] for cat in page.get("categories", [])]

    async def list_categories(
        self, prefix: str | None = None, limit: int = 50
    ) -> list[str]:
        """List categories on the wiki, optionally filtered by prefix."""
        params: dict[str, Any] = {
            "action": "query",
            "list": "allcategories",
            "aclimit": limit,
        }
        if prefix:
            params["acprefix"] = prefix

        data = await self._request(params)

        categories = data.get("query", {}).get("allcategories", [])
        return [cat["category"] for cat in categories]

    async def list_category_members(
        self, category: str, limit: int = 100
    ) -> list[str]:
        """List pages belonging to a category.

        Parameters
        ----------
        category:
            Category name *without* the ``Category:`` prefix.
        """
        data = await self._request(
            {
                "action": "query",
                "list": "categorymembers",
                "cmtitle": f"Category:{category}",
                "cmlimit": limit,
            }
        )

        members = data.get("query", {}).get("categorymembers", [])
        return [m["title"] for m in members]

    async def resolve_redirect(self, title: str) -> RedirectResult:
        """Resolve a page title, following any redirects."""
        data = await self._request(
            {
                "action": "query",
                "titles": title,
                "redirects": 1,
            }
        )

        query = data.get("query", {})
        redirects = query.get("redirects", [])
        pages = query.get("pages", [])

        if not pages:
            raise WikiClientError(f"Page '{title}' not found")

        page = pages[0]
        if page.get("missing", False):
            raise WikiClientError(f"Page '{title}' not found")

        resolved_title = page["title"]
        is_redirect = len(redirects) > 0

        return RedirectResult(
            original_title=title,
            resolved_title=resolved_title,
            is_redirect=is_redirect,
        )


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

import re

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html_tags(text: str) -> str:
    """Strip HTML tags from a string.

    Used only for search snippet cleanup — the MediaWiki search API returns
    snippets with ``<span class="searchmatch">`` highlighting tags.
    """
    return _HTML_TAG_RE.sub("", text)


def _parse_sections(raw: list[dict[str, Any]]) -> list[SectionInfo]:
    """Convert the API's section list.

    Sections that come from a transcluded template have an empty or ``T-``
    prefixed index.  They cannot be read through this page, so they are skipped.
    """
    return [
        SectionInfo(
            index=int(s["index"]),
            title=s.get("line", ""),
            level=int(s.get("level", 2)),
        )
        for s in raw
        if str(s.get("index", "")).isdecimal()
    ]


def _api_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
