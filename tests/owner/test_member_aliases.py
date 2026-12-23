"""A member the filer tags under another name in its annual report (XbrlSource.aliases): Agilent's 10-Qs tag two end markets
ChemicalandEnergyMarketMember and PharmaceuticalAndBiotechnologyMarketMember, its 10-Ks under new names, one printed label."""
from datetime import date

import pytest
from pydantic import ValidationError

from kpi_extractor.owner.resolve import MANY, NONE, ONE, Fact, new_members, resolve_xbrl
from kpi_extractor.owner.sources import XbrlSource

REV, AXIS, YEAR = "Revenues", "EndMarketsAxis", (date(2025, 11, 1), date(2026, 10, 31))
OLD, NEW = "ChemicalandEnergyMarketMember", "ChemicalAndAdvancedMaterialsMarketMember"


def _fact(member, value):
    return Fact(REV, *YEAR, frozenset({(AXIS, member)}), value, 1e6, "USD")


def _source(**extra):
    return XbrlSource(concepts=[REV], members={AXIS: OLD}, **extra)


FOOD = XbrlSource(concepts=[REV], members={AXIS: "FoodMarketMember"})


def _read(facts, source):
    return resolve_xbrl(facts, source, YEAR[1], "fy")


def test_the_line_is_read_under_either_name_and_records_the_one_tagged():
    source = _source(aliases={OLD: [NEW]})
    for member in (OLD, NEW):
        found = _read([_fact(member, 1714e6)], source)
        assert (found.status, found.value, found.locator["members"]) == (ONE, 1714e6, {AXIS: member})


def test_without_the_alias_the_renamed_member_is_missing_and_new():
    assert _read([_fact(NEW, 1714e6)], _source()).status == NONE
    assert new_members([_fact(NEW, 1714e6)], [_source(), FOOD], [], YEAR[1], "fy") == [NEW]


def test_an_alias_is_no_new_member_but_another_market_still_is():
    facts = [_fact(NEW, 1714e6), _fact("SpaceMarketMember", 5e6)]
    assert new_members(facts, [_source(aliases={OLD: [NEW]}), FOOD], [], YEAR[1], "fy") == ["SpaceMarketMember"]


def test_a_new_member_beside_a_renamed_shared_one_is_still_found():
    def fact(segment, region):
        return Fact(REV, *YEAR, frozenset({("SegmentAxis", segment), ("RegionAxis", region)}), 5e6, 1e6, "USD")

    lines = [XbrlSource(concepts=[REV], members={"SegmentAxis": "OldMember", "RegionAxis": region},
                        aliases={"OldMember": ["NewMember"]}) for region in ("AmericasMember", "EuropeMember")]
    facts = [fact("NewMember", "AmericasMember"), fact("NewMember", "AfricaMember")]
    assert new_members(facts, lines, [], YEAR[1], "fy") == ["AfricaMember + NewMember"]


def test_two_names_with_different_figures_are_never_chosen_between():
    assert _read([_fact(OLD, 1700e6), _fact(NEW, 1714e6)], _source(aliases={OLD: [NEW]})).status == MANY


def test_a_source_without_aliases_is_stored_as_before():
    assert "aliases" not in _source().model_dump(mode="json")
    assert XbrlSource.model_validate(_source(aliases={OLD: [NEW]}).model_dump(mode="json")).aliases == {OLD: [NEW]}


@pytest.mark.parametrize("aliases", [{"FoodMarketMember": [NEW]}, {OLD: [OLD]}, {OLD: [NEW, NEW]}])
def test_an_alias_names_one_mapped_member_only(aliases):
    with pytest.raises(ValidationError):
        _source(aliases=aliases)
