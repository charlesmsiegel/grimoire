"""Standalone V1 rosters through the same catalog review and approved apply as the Import page."""
import pytest

from grimoire.core.identity import SourceRef
from grimoire.import_v1 import read_receipts
from grimoire.store.jsonfmt import thaw
from review_fixtures import Desk, secured
from v1_fixture import card, frontmatter, write


def root_roster(path):
    metadata = frontmatter([("name", "Finch"), ("default_version", "summer")])
    write(path, "characters/finch/character.md", metadata)
    write(path, "characters/finch/summer.json", card("Finch", {"grimoire_label": "Summer"}))
    write(path, "characters/finch/winter.json", card("Finch", {"grimoire_label": "Winter"}))
    write(path, "characters/finch/broken.json", "not a card")
    write(path, "pcs/finch/pc.md", frontmatter([("name", "Finch"), ("default_version", "state")]))
    write(path, "pcs/finch/summer.md", frontmatter([("name", "Finch")], "A navigator."))
    write(path, "pcs/finch/state.md", frontmatter([("name", "Finch")], "A winter persona."))
    write(path, "pcs/finch/history/old.md", "Earlier draft")


def test_root_only_versions_apply_through_import_review(tmp_path):
    home, v1 = tmp_path / "home", tmp_path / "v1"
    home.mkdir()
    root_roster(v1)
    with Desk(secured(tmp_path / "v2"), home=home) as desk:
        found = desk("v1.catalog_refresh", source=str(v1), archive_id="fixture")
        options = dict(archive_id="fixture", generation=found["generation"], selection={"whole_library": True})
        proposal = desk("v1.catalog_preview", **options)
        assert proposal["proposal"]
        desk("proposal.apply", proposal=proposal["proposal"], digest=proposal["digest"])
        receipt = read_receipts(desk.store, "fixture")
        assert not receipt.mapping["campaigns"] and not receipt.mapping["actors"]
        versions = {row["legacy_id"].split(":", 2)[2]: SourceRef.parse(row["ref"])
                    for row in receipt.mapping["definitions"]}
        assert set(versions) == {"characters/finch/summer.json", "characters/finch/winter.json",
                                 "pcs/finch/summer.md", "pcs/finch/state.md"}
        for path, ref in versions.items():
            data = thaw(desk.store.read(ref).envelope.payload)["v1"]
            assert data["text"] == (v1 / path).read_bytes().decode()
            assert data["default_version"] == ("state" if path.startswith("pcs/") else "summer")
        summer, winter = (versions[f"characters/finch/{season}.json"] for season in ("summer", "winter"))
        assert any({str(summer), str(winter)} == {link.subject, link.object}
                   for link in desk.store.check_source(summer.source).manifest.links)
        assert any(row["legacy_id"].endswith("broken.json") for row in receipt.report["unresolved"])
        assert desk("v1.catalog_preview", **options)["state"] == "unchanged"


def test_selecting_a_world_keeps_independent_standalone_portrayals_out(tmp_path):
    home, v1 = tmp_path / "home", tmp_path / "v1"
    home.mkdir()
    root_roster(v1)
    write(v1, "worlds/realm/world.md", frontmatter([("name", "Realm")]))
    with Desk(secured(tmp_path / "v2"), home=home) as desk:
        found = desk("v1.catalog_refresh", source=str(v1), archive_id="fixture")
        proposal = desk("v1.catalog_preview", archive_id="fixture", generation=found["generation"],
                        selection={"worlds": ["realm"]}, verification="full")
        desk("proposal.apply", proposal=proposal["proposal"], digest=proposal["digest"])
        assert read_receipts(desk.store, "fixture").mapping["definitions"] == []


@pytest.mark.parametrize(("base", "header", "suffix"), [("pcs", "pc.md", "md"),
                                                       ("characters", "character.md", "json")])
@pytest.mark.parametrize("configured", [None, "retired"])
def test_v1_fallback_for_missing_name_and_default(tmp_path, base, header, suffix, configured):
    home, v1 = tmp_path / "home", tmp_path / "v1"
    home.mkdir()
    fields = [("tags", "crew")]
    if configured:
        fields.append(("default_version", configured))
    write(v1, f"{base}/pilot/{header}", frontmatter(fields))
    for vid in ("summer", "autumn"):
        write(v1, f"{base}/pilot/{vid}.{suffix}", card("Pilot") if base == "characters" else vid)
    with Desk(secured(tmp_path / "v2"), home=home) as desk:
        found = desk("v1.catalog_refresh", source=str(v1), archive_id="fixture")
        proposal = desk("v1.catalog_preview", archive_id="fixture", generation=found["generation"],
                        selection={"whole_library": True})
        desk("proposal.apply", proposal=proposal["proposal"], digest=proposal["digest"])
        rows = read_receipts(desk.store, "fixture").mapping["definitions"]
        data = [desk.store.read(SourceRef.parse(row["ref"])).envelope.payload["v1"] for row in rows]
        assert {v["version"] for v in data} == {"summer", "autumn"}
        assert all(v["default_version"] == "autumn" and v["configured_default_version"] == configured
                   for v in data)
