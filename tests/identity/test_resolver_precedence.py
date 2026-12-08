"""Relationship precedence, name variants and multiple simultaneous changes (Phase 3 finalization, error taxonomy §12.2).
Every document here is SYNTHETIC: short HTML written for the test, never a real filing."""
from __future__ import annotations

from kpi_extractor.identity.decisions import request_sections
from kpi_extractor.identity.resolver import CONFLICTING, DECIDED, PROPOSED, UNRESOLVED, resolve
from kpi_extractor.identity.statements import Line, core, find_statements, kinds_of
from tests.identity.conftest import synthetic
from tests.identity.test_resolver import question


def test_and_and_ampersand_spell_one_name_and_a_parenthetical_qualifier_is_not_part_of_it():
    line = Line.of("Widgets & Gadgets / Gizmos (reportable segment)")
    assert line.found_in("The Widgets and Gadgets segment grew.") == ("Widgets & Gadgets",)
    assert "Gizmos" in line.names and line.found_in("Gizmos was no longer a reportable segment.") == ("Gizmos",)
    assert core("Widgets & Gadgets revenues") == core("widgets and gadgets")


def test_one_line_with_and_without_its_measure_word_is_never_two_lines():
    doc = synthetic("new", "Widgets revenues, formerly reported with other items, are shown in the Widgets row.")
    statement = find_statements(doc, Line.of("Widgets revenues"), Line.of("Widgets"))[0]
    assert not statement.names_both
    out = resolve(question("Widgets revenues", "Widgets", synthetic("old", "x is here."), doc))
    assert out.type != "RENAMED"


def test_several_named_lines_combined_into_one_is_merged_with_the_sentence_as_both_definitions():
    old = synthetic("old", "Our Widgets & Gadgets segment sells widgets.")
    new = synthetic("new", "During the quarter, the Widgets and Gadgets and Gizmos operating segments were combined into "
                           "a new segment called Devices. This change has been reflected in all historical periods.")
    out = resolve(question("Widgets & Gadgets / Gizmos", "Devices", old, new))
    assert (out.outcome, out.type) == (DECIDED, "MERGED")
    assert {p for p, _ in out.quotes} >= {"relationship", "old_definition", "new_definition"}


def test_a_line_broken_out_into_named_lines_is_split_over_the_reclassification_wording():
    new = synthetic("new", "Certain prior period amounts were reclassified within revenue for Other revenue.",
                    "The Other revenue line item from prior periods has been broken out into Interest income and "
                    "Fee income.")
    out = resolve(question("Other revenue", "Interest income / Fee income", synthetic("old", "nothing."), new))
    assert (out.outcome, out.type) == (DECIDED, "SPLIT")
    assert [a["type"] for a in out.also] == ["RECLASSIFIED"]


def test_a_new_line_set_apart_from_its_predecessor_is_split():
    old = synthetic("old", "The Platforms segment includes Widgets and Gadgets offerings.")
    new = synthetic("new", "Effective this year, we began managing Gadgets as a separate operating segment from Platforms.",
                    "The Gadgets segment includes our gadget offerings.", "The Platforms segment includes Widgets offerings.")
    out = resolve(question("Platforms (including Gadgets)", "Platforms / Gadgets", old, new))
    assert (out.outcome, out.type) == (DECIDED, "SPLIT")


def test_a_move_between_lines_stays_redefined_and_a_stated_rename_is_recorded_beside_it():
    old = synthetic("old", "The Widgets segment includes our widget hardware.")
    new = synthetic("new", "We renamed the Widgets segment to Devices to reflect the addition of Gadgets, which moved "
                           "from our Services segment into Devices.",
                    "The Devices segment includes widget hardware and gadgets.")
    out = resolve(question("Widgets", "Devices", old, new))
    assert (out.outcome, out.type) == (DECIDED, "REDEFINED")
    assert [a["type"] for a in out.also] == ["RENAMED"]
    sections = request_sections(out, "co_fixture", [("seg", "widgets")], [("seg", "devices")], [], {})
    assert sections["relationships"][0]["decision"]["also_stated"][0]["type"] == "RENAMED"


def test_a_next_sentence_with_its_own_subject_is_not_read_as_the_lines_statement():
    new = synthetic("new", "The Widgets business results are aggregated with Other. Additionally, a product line moved "
                           "from the Gadgets segment to the Gizmos segment.")
    assert find_statements(new, Line.of("Widgets"), Line.of("Widgets")) == []
    joined = synthetic("joined", "Nest revenues are reported in Widgets revenues. Prior period segment information has "
                                 "been recast to conform to the current presentation.")
    statement = find_statements(joined, Line.of("Widgets"), Line.of("Widgets"))[0]
    assert "recast" in statement.passage.text and statement.passage.reopened


def test_a_line_no_longer_reportable_but_still_shown_is_reclassified():
    doc = synthetic("new", "Starting in the fourth quarter, the Widgets business was no longer considered a reportable "
                           "segment.", "Widgets products include widget pumps and consumables.")
    assert {"membership", "ended"} <= kinds_of(doc.document.blocks[next(iter(doc.document.blocks))].text)
    out = resolve(question("Widgets (reportable segment)", "Widgets (outside reportable segments)", doc, doc))
    assert (out.outcome, out.type) == (DECIDED, "RECLASSIFIED")


def test_a_line_moved_to_discontinued_operations_with_no_successor_is_discontinued_with_its_definition():
    old = synthetic("old", "The Apps segment includes our mobile games.")
    new = synthetic("new", "The results of the Apps business are reported as discontinued operations for all periods.")
    out = resolve(question("Apps", "", old, new))
    assert (out.outcome, out.type) == (DECIDED, "DISCONTINUED")
    assert {p for p, _ in out.quotes} == {"relationship", "old_definition"}
    bare = resolve(question("Apps", "", synthetic("old", "nothing."), new, old_sources=()))
    assert (bare.outcome, bare.proposed) == (PROPOSED, "DISCONTINUED")


def test_a_formerly_footnote_in_a_document_that_prints_the_new_line_renames_even_outside_the_comparison():
    old = synthetic("old", "The Widgets segment includes widget hardware.", rows=(("Widgets", "10"),))
    release = synthetic("release", "(1) Formerly “Widgets.”", rows=(("Devices (1)", "12"),))
    new = synthetic("new", "Devices revenue grew.", "The Devices segment includes widget hardware.", rows=(("Devices", "12"),))
    out = resolve(question("Widgets", "Devices", old, release, new, new_sources=("new",)))
    assert (out.outcome, out.type) == (DECIDED, "RENAMED")
    still = synthetic("release", "(1) Formerly “Widgets.”", rows=(("Devices", "12"), ("Widgets", "3")))
    out = resolve(question("Widgets", "Devices", old, still, new, new_sources=("new",)))
    assert out.outcome == UNRESOLVED       # the old name is still a row of its own: no rename


def test_a_change_and_an_unchanged_statement_about_the_line_still_conflict():
    new = synthetic("new", "The Widgets and Gadgets segments were combined into a new segment called Devices.",
                    "The Widgets segment is otherwise unchanged.")
    out = resolve(question("Widgets / Gadgets", "Devices", synthetic("old", "x."), new))
    assert (out.outcome, out.type, out.proposed) == (CONFLICTING, "UNCERTAIN", "MERGED")


def test_an_accounting_change_the_issuer_says_did_not_affect_the_line_is_no_change_of_it():
    new = synthetic("new", "The change in allocation methodology had no impact on revenues or Widgets segment results.")
    out = resolve(question("Widgets", "Widgets", synthetic("old", "x."), new))
    assert out.outcome == UNRESOLVED and out.proposed is None


def test_unchanged_said_of_the_lines_margins_is_no_continuity_statement():
    new = synthetic("new", "As prices fluctuate, our Widgets segment revenues fluctuate; however, dollar margins remain "
                           "unchanged.")
    assert find_statements(new, Line.of("Widgets"), Line.of("Widgets")) == []
