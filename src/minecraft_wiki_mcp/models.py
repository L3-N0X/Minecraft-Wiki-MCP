"""Pydantic models for tool input validation."""

from datetime import date
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

_REVISION_DESCRIPTION = (
    "Revision ID of an older version of the page (the 'oldid' in wiki URLs), as "
    "returned by minecraft_wiki_get_history. Omit for the current version."
)


class SearchInput(BaseModel):
    """Input for searching the Minecraft Wiki."""

    model_config = ConfigDict(str_strip_whitespace=True)

    query: str = Field(
        ...,
        min_length=1,
        max_length=300,
        description=(
            "Search term to find on the Minecraft Wiki. Use simple item, block, "
            "entity, or structure names (e.g. 'Creeper', 'Diamond Sword', "
            "'Nether Portal'). Complex queries like 'how to craft X' won't work "
            "— search for the item name, then read its page sections."
        ),
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Maximum number of search results to return.",
    )


class PageInput(BaseModel):
    """Input for retrieving a wiki page."""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(
        ...,
        min_length=1,
        max_length=300,
        description="Exact title of the Minecraft Wiki page (e.g. 'Creeper', 'Diamond Sword').",
    )
    include_all_content: bool = Field(
        default=False,
        description=(
            "If True, return the full page converted to clean Markdown. "
            "If False (default), return only the lead section summary in Markdown and a list "
            "of available sections — this is usually the best starting point."
        ),
    )
    revision: int | None = Field(default=None, ge=1, description=_REVISION_DESCRIPTION)


class SectionInput(BaseModel):
    """Input for retrieving a specific page section."""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(
        ...,
        min_length=1,
        max_length=300,
        description="Exact title of the Minecraft Wiki page.",
    )
    section: int = Field(
        ...,
        ge=0,
        description=(
            "Section index to retrieve. Use 0 for the lead/intro section. "
            "Get the section list first via minecraft_wiki_get_page to find the "
            "correct index. Indices can differ between revisions."
        ),
    )
    revision: int | None = Field(default=None, ge=1, description=_REVISION_DESCRIPTION)


class CategoriesInput(BaseModel):
    """Input for browsing categories or getting a page's categories."""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str | None = Field(
        default=None,
        max_length=300,
        description=(
            "Page title to get categories for. If provided, returns categories "
            "that this page belongs to."
        ),
    )
    prefix: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "Filter prefix for browsing all categories. If provided (and no "
            "title), returns categories matching this prefix."
        ),
    )
    limit: int = Field(
        default=50,
        ge=1,
        le=500,
        description="Maximum number of categories to return (only used when browsing by prefix).",
    )


class CategoryMembersInput(BaseModel):
    """Input for listing pages in a category."""

    model_config = ConfigDict(str_strip_whitespace=True)

    category: str = Field(
        ...,
        min_length=1,
        max_length=300,
        description=(
            "Category name without the 'Category:' prefix "
            "(e.g. 'Hostile mobs', 'Items', 'Blocks')."
        ),
    )
    limit: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Maximum number of pages to return.",
    )


class RedirectInput(BaseModel):
    """Input for resolving a redirect."""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(
        ...,
        min_length=1,
        max_length=300,
        description="Title of the page that may be a redirect.",
    )


class HistoryInput(BaseModel):
    """Input for listing the revisions of a page."""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(
        ...,
        min_length=1,
        max_length=300,
        description="Exact title of the Minecraft Wiki page.",
    )
    minecraft_version: str | None = Field(
        default=None,
        min_length=1,
        max_length=50,
        description=(
            "Java Edition version (e.g. '1.21.5', '25w14a'). Lists the edits made "
            "while it was the latest version and returns the page's last revision "
            "from that period as 'version.revision'. For Bedrock Edition use "
            "'after' and 'before' with the release dates instead."
        ),
    )
    after: date | None = Field(
        default=None,
        description="Only list revisions made on or after this date (YYYY-MM-DD, UTC).",
    )
    before: date | None = Field(
        default=None,
        description="Only list revisions made before this date (YYYY-MM-DD, UTC).",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=500,
        description="Maximum number of revisions to return, newest first.",
    )

    @model_validator(mode="after")
    def _version_or_dates(self) -> Self:
        if self.minecraft_version and (self.after or self.before):
            raise ValueError("Use either minecraft_version or after/before, not both.")
        return self


class CompareInput(BaseModel):
    """Input for comparing two revisions of a page."""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(
        ...,
        min_length=1,
        max_length=300,
        description="Exact title of the Minecraft Wiki page.",
    )
    from_revision: int = Field(
        ...,
        ge=1,
        description="Older revision ID, from minecraft_wiki_get_history.",
    )
    to_revision: int | None = Field(
        default=None,
        ge=1,
        description="Newer revision ID. Omit to compare with the current version.",
    )
    sections: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description=(
            "Only return diffs for these sections, named as in 'changed_sections' "
            "or by heading alone (e.g. 'Spawn Entity'). Naming a parent section "
            "includes its subsections."
        ),
    )
    max_chars: int = Field(
        default=30_000,
        ge=1_000,
        le=200_000,
        description="Maximum total length of the returned diffs.",
    )
