import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from minecraft_wiki_mcp import server
from minecraft_wiki_mcp.models import CompareInput, HistoryInput, PageInput
from minecraft_wiki_mcp.revision_diff import (
    diff_sections,
    matches_section,
    split_sections,
)
from minecraft_wiki_mcp.wiki_client import VERSION_MANIFEST_URL, WikiClient

OLD = """Intro
== Play ==
=== Spawn ===
| X
| Double
=== Gone ===
old
"""
NEW = """Intro
== Play ==
=== Spawn ===
| X
| Float
=== Fresh ===
new
"""
REVISIONS = {
    10: ("Packets", "2025-04-01T00:00:00Z", OLD),
    20: ("Packets", "2025-08-01T00:00:00Z", NEW),
    99: ("Creeper", "2025-08-01T00:00:00Z", "boo"),
}
MANIFEST = {
    "versions": [
        {"id": "1.3", "type": "release", "releaseTime": "2025-09-01T00:00:00+00:00"},
        {"id": "1.2", "type": "release", "releaseTime": "2025-07-01T00:00:00+00:00"},
        {"id": "25w1a", "type": "snapshot", "releaseTime": "2025-06-01T00:00:00+00:00"},
        {"id": "1.1", "type": "release", "releaseTime": "2025-05-01T00:00:00+00:00"},
    ]
}


def wiki_api(request: httpx.Request) -> httpx.Response:
    if str(request.url) == VERSION_MANIFEST_URL:
        return httpx.Response(200, json=MANIFEST)
    p = request.url.params
    if p["action"] == "parse":
        title = REVISIONS[int(p["oldid"])][0] if "oldid" in p else "Packets"
        sections = [
            {"index": "1", "line": "Play", "level": "2"},
            {"index": "", "line": "Transcluded", "level": "3"},
            {"index": "T-1", "line": "Transcluded", "level": "3"},
        ]
        return httpx.Response(
            200, json={"parse": {"title": title, "wikitext": "", "sections": sections}}
        )
    if "revids" in p:
        wanted = [int(r) for r in p["revids"].split("|")]
        pages = [
            {
                "title": REVISIONS[r][0],
                "revisions": [
                    {
                        "revid": r,
                        "timestamp": REVISIONS[r][1],
                        "slots": {"main": {"content": REVISIONS[r][2]}},
                    }
                ],
            }
            for r in wanted
            if r in REVISIONS
        ]
        return httpx.Response(200, json={"query": {"pages": pages}})
    revisions = [
        {"revid": r, "timestamp": ts}
        for r, (title, ts, _) in sorted(REVISIONS.items(), reverse=True)
        if title == p["titles"]
        and ts <= p.get("rvstart", "9")
        and ts >= p.get("rvend", "0")
    ]
    page = {"title": p["titles"], "revisions": revisions[: int(p.get("rvlimit", 1))]}
    return httpx.Response(200, json={"query": {"pages": [page]}})


def call(tool, params):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(wiki_api)) as client:
            app = server.AppContext(wiki=WikiClient("https://wiki.test/api.php", client))
            ctx = SimpleNamespace(request_context=SimpleNamespace(lifespan_context=app))
            return await tool(params, ctx)

    result = asyncio.run(run())
    return result if result.startswith("Error") else json.loads(result)


def test_split_sections_ignores_literal_headings_and_numbers_duplicates():
    text = (
        "a\n== One ==\n<pre>\n== not a heading ==\n</pre>\n=== Sub ===\nx\n"
        "<!--\n== hidden ==\n-->\n=== Sub ===\ny\n== Two == <!-- note -->\nz"
    )
    assert list(split_sections(text)) == [
        "(lead)", "One", "One > Sub", "One > Sub (2)", "Two",
    ]  # fmt: skip


def test_diff_sections_reports_only_the_section_that_changed():
    changes = {c.section: c for c in diff_sections(OLD, NEW)}
    assert {s: c.status for s, c in changes.items()} == {
        "Play > Spawn": "changed",
        "Play > Fresh": "added",
        "Play > Gone": "removed",
    }
    spawn = changes["Play > Spawn"]
    assert (spawn.added_lines, spawn.removed_lines) == (1, 1)
    assert "-| Double\n+| Float" in spawn.diff
    assert diff_sections(OLD, OLD) == []


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        ("Spawn Entity", True),
        ("play > clientbound", True),
        ("Play>Clientbound>Spawn Entity", True),
        ("Spawn", False),
        ("Play > Spawn Entity", False),
    ],
)
def test_matches_section(wanted, expected):
    assert matches_section("Play > Clientbound > Spawn Entity", wanted) is expected


def test_history_by_dates():
    result = call(server.get_history, HistoryInput(title="Packets", before="2025-08-01"))
    assert [r["revision"] for r in result["revisions"]] == [10]


def test_release_lasts_until_next_release():
    result = call(server.get_history, HistoryInput(title="Packets", minecraft_version="1.2"))
    assert result["version"]["superseded_by"] == "1.3"
    assert result["version"]["revision"] == 20
    assert "note" not in result["version"]


def test_version_without_edits_falls_back_to_earlier_revision():
    result = call(server.get_history, HistoryInput(title="Packets", minecraft_version="1.1"))
    assert result["version"]["superseded_by"] == "1.2"
    assert result["version"]["revision"] == 10
    assert "older version" in result["version"]["note"]
    assert result["revisions"] == []


def test_unknown_version():
    result = call(server.get_history, HistoryInput(title="Packets", minecraft_version="9"))
    assert "Unknown Java Edition version '9'" in result


def test_version_and_dates_are_exclusive():
    with pytest.raises(ValueError, match="not both"):
        HistoryInput(title="Packets", minecraft_version="1.2", after="2025-01-01")


def test_compare_defaults_to_current_revision():
    result = call(server.compare_revisions, CompareInput(title="Packets", from_revision=10))
    assert result["to"]["revision"] == 20
    assert len(result["changed_sections"]) == len(result["diffs"]) == 3


def test_compare_only_requested_sections():
    params = CompareInput(title="Packets", from_revision=10, sections=["Spawn", "Nope"])
    result = call(server.compare_revisions, params)
    assert list(result["diffs"]) == ["Play > Spawn"]
    assert result["unchanged_or_unknown_sections"] == ["Nope"]


def test_compare_leaves_out_diffs_that_are_too_long(monkeypatch):
    long_text = OLD.replace("Double", "Double" * 500)
    monkeypatch.setitem(REVISIONS, 10, ("Packets", "2025-04-01T00:00:00Z", long_text))
    overview = call(server.compare_revisions, CompareInput(title="Packets", from_revision=10, max_chars=1000))
    assert len(overview["changed_sections"]) == 3
    assert "diffs" not in overview

    params = CompareInput(title="Packets", from_revision=10, sections=["Play"], max_chars=1000)
    detail = call(server.compare_revisions, params)
    assert set(detail["diffs"]) == {"Play > Fresh", "Play > Gone"}
    assert [o["section"] for o in detail["omitted_diffs"]] == ["Play > Spawn"]


def test_revision_of_another_page_is_rejected():
    expected = "Error: Revision 99 belongs to 'Creeper', not 'Packets'"
    compare = CompareInput(title="Packets", from_revision=10, to_revision=99)
    assert call(server.compare_revisions, compare) == expected
    assert call(server.get_page, PageInput(title="Packets", revision=99)) == expected


def test_missing_revision():
    params = CompareInput(title="Packets", from_revision=10, to_revision=12345)
    assert "Revision 12345 does not exist" in call(server.compare_revisions, params)


def test_transcluded_sections_are_skipped():
    result = call(server.get_page, PageInput(title="Packets"))
    assert result["sections"] == [{"index": 1, "title": "Play", "level": 2}]
