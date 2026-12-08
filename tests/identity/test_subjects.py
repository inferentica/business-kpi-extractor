"""Subject-aware identity (owner ruling 2026-12-05) and the generic causes of the holdout-2 deterministic errors. Every
document is SYNTHETIC (short HTML written here, never a real filing): the shapes are generic issuer phrasing.

- a business moved between sibling lines: the business RECLASSIFIED, both lines REDEFINED, each with its own quotations;
- a change stated of one line only never decides the transition between two differently named lines (the unsupported
  decision's cause), and a one-word line name is not the first word of a longer proper name;
- a sentence that "defines" a side must name it;
- a blanket "certain amounts were reclassified to conform to the current presentation" note states no change of a line;
- restatement notes about balance-sheet balances are not statements about a revenue line;
- merger and split shapes ("reported together as", "replacing the previous X segment") win over other wording;
- the issuer's parenthesized short form is the line's name; "renamed A and B as X and Y, respectively" pairs them."""
from __future__ import annotations

from kpi_extractor.identity.decisions import request_sections
from kpi_extractor.identity.resolver import DECIDED, Question, resolve
from kpi_extractor.identity.statements import Line, kinds_of
from kpi_extractor.identity.subjects import DESTINATION, MOVED, SOURCE, parse_move, sides
from tests.identity.conftest import synthetic

MOVE = ("In the first quarter, we moved our Gadgets business from our Tools segment into our Widgets segment in order to "
        "align our businesses.")


def ask(old: str, new: str, *paragraphs: str, kind: str | None = None) -> Question:
    doc = synthetic("doc", *paragraphs)
    return Question("co_fixture", Line.of(old), Line.of(new), [], {"doc": doc}, ("doc",), ("doc",), subject_kind=kind)


def test_a_move_names_its_subject_source_and_destination():
    move = parse_move(MOVE)
    assert (move.subject, move.source, move.destination) == ("Gadgets business", "Tools segment", "Widgets segment")
    assert move.role(Line.of("Gadgets")) == MOVED and move.role(Line.of("Tools")) == SOURCE
    assert move.role(Line.of("Widgets")) == DESTINATION
    move = parse_move("Effective October 1, the Company's marine businesses previously included in the Alpha Systems and "
                      "Beta Systems reportable segments are now part of the Gamma Systems reportable segment.")
    assert move.subject == "marine businesses" and sides(move) == (["Alpha Systems", "Beta Systems"], ["Gamma Systems"])
    assert parse_move("We are now organized into two segments: Devices (formerly Widgets) and Tools.") is None


def test_a_sibling_transfer_is_one_reclassified_business_and_two_redefined_lines_each_with_its_quotations():
    out = resolve(ask("Widgets", "Widgets", MOVE))
    assert (out.outcome, out.type, out.subject["role"]) == (DECIDED, "REDEFINED", DESTINATION)
    by_subject = {(s.kind, s.subject): s for s in out.subjects}
    moved = by_subject[("entity", "Gadgets business")]
    assert (moved.type, moved.from_lines, moved.to_lines) == ("RECLASSIFIED", ("Tools",), ("Widgets",))
    assert by_subject[("metric", "Tools")].type == "REDEFINED"
    assert all({p for p, _ in s.quotes} >= {"relationship", "old_definition", "new_definition"} for s in out.subjects)
    # the source segment's own question is REDEFINED too; the moved business, asked as a line, is RECLASSIFIED
    assert resolve(ask("Tools", "Tools", MOVE)).type == "REDEFINED"
    assert resolve(ask("Gadgets", "Gadgets", MOVE)).type == "RECLASSIFIED"
    # a metric reported on its own for the moved business is not changed by the move alone
    metric = resolve(ask("Gadgets", "Gadgets", MOVE, kind="metric"))
    assert metric.type == "UNCERTAIN"


def test_the_registry_sections_name_each_subject_and_cite_their_own_quotations():
    out = resolve(ask("Widgets", "Widgets", MOVE))
    refs = {"Widgets": {"entity_id": "ent_w", "series": [("segments", "widgets")]},
            "Tools": {"entity_id": "ent_t", "series": [("segments", "tools")]},
            "Gadgets": {"entity_id": "ent_g"}}
    sections = request_sections(out, "co_fixture", [("segments", "widgets")], [("segments", "widgets")], [],
                                {"doc": "doc_1"}, subject_refs=refs)
    primary, *others = sections["relationships"]
    assert primary["type"] == "REDEFINED" and primary["decision"]["subject"]["role"] == DESTINATION
    entity = next(r for r in others if r["type"] == "RECLASSIFIED")
    assert (entity["from_entities"], entity["to_entities"], entity["from_series"]) == (["ent_t"], ["ent_w"], [])
    assert entity["decision"]["subject"] == {"kind": "entity", "name": "Gadgets business", "entity_id": "ent_g"}
    tools = next(r for r in others if r["type"] == "REDEFINED")
    assert tools["from_series"] == tools["to_series"] == [{"group_key": "segments", "kpi_key": "tools"}]
    quotes = {q["ref"]: q for q in sections["decision_evidence"]}
    for record in sections["relationships"]:
        assert {quotes[t[1:]]["purpose"] for t in record["evidence_ids"]} >= {"relationship", "old_definition",
                                                                                "new_definition"}
    # unmapped subjects are context only: no record names an entity that is not established
    bare = request_sections(out, "co_fixture", [("segments", "widgets")], [("segments", "widgets")], [], {"doc": "doc_1"})
    assert len(bare["relationships"]) == 1 and {s["type"] for s in bare["relationships"][0]["decision"]["subjects"]} == {
        "RECLASSIFIED", "REDEFINED"}


def test_a_change_stated_of_one_line_only_never_decides_between_two_differently_named_lines():
    # the unsupported decision: a third business "became part of" the new line; nothing links the old line to it
    out = resolve(ask("Orbital Systems (OS)", "Vanguard",
                      "Vanguard Defense Works (VDW) (a former business segment which became part of Vanguard as a result "
                      "of the segment realignment) was added to a sanctions list.",
                      "Forward-looking statements may include the anticipated benefits of the segment realignment and "
                      "dispositions of Vanguard's training business."))
    assert out.outcome != DECIDED and out.type == "UNCERTAIN"
    assert Line.of("Vanguard").found_in("sanctions against Vanguard Defense Works") == ()
    assert Line.of("Vanguard").found_in("became part of Vanguard as a result") == ("Vanguard",)
    assert Line.of("Automotive").found_in("the Automotive segment") == ("Automotive",)


def test_a_definition_taken_from_a_change_sentence_must_name_its_side():
    out = resolve(ask("Widgets", "Devices", "The Company renamed Widgets as Devices.",
                      "Additionally, warranty costs, previously reported in the Devices segment, have been realigned to "
                      "Corporate."))
    assert out.type != "REDEFINED"


def test_a_blanket_presentation_note_beside_a_rename_footnote_is_no_change_of_the_line():
    note = ("**Previously referred to as Widgets ***Certain prior year amounts have been reclassified to conform to current "
            "year presentation")
    assert kinds_of(note) == {"rename"}
    out = resolve(ask("Widgets", "Devices", "We are now organized into two segments: Devices (formerly referred to as "
                                            "Widgets) and Tools.",
                      "The Devices segment reflects the same business activities as the prior Widgets segment.", note))
    assert (out.outcome, out.type) == (DECIDED, "RENAMED")


def test_a_restatement_of_balance_sheet_balances_is_no_statement_about_a_revenue_line():
    out = resolve(ask("Service Agreements", "Service Agreements",
                      'The "as previously reported" balances for equipment related to service agreements and the finance '
                      "obligations have been reclassified to conform to current period presentations.",
                      "Revenue from Service Agreements represents monthly payments from customers."))
    assert out.outcome != DECIDED


def test_merger_and_split_shapes_win_over_other_wording():
    merged = resolve(ask("Snack Foods North America (SFNA) / Cereal Foods North America (CFNA)", "Foods North America (FNA)",
                         "In North America, the food businesses, SFNA and CFNA, will be reported together as Foods North "
                         "America.", "Certain reclassifications were made to conform to the current year presentation.",
                         "Snack Foods North America (SFNA) includes our branded snack businesses.",
                         "Foods North America (FNA) includes all of our convenient food businesses."))
    assert merged.type == "MERGED"
    split = resolve(ask("Vehicles", "Blue / Green / Pro",
                        "We now report through the following segments: Blue, Green, and Pro (combined, replacing the "
                        "previous Vehicles segment), and Credit.",
                        "Additionally, pension items, previously reported in the Vehicles segment, have been realigned to "
                        "Corporate Other.", "The Vehicles segment includes all vehicle businesses.",
                        "Blue primarily includes the sale of combustion vehicles."))
    assert split.type == "SPLIT"
    assert any(s.kind == "entity" and s.subject == "pension items" and s.to_lines == ("Corporate Other",)
               for s in split.subjects)


def test_a_respectively_rename_list_links_a_generic_new_name():
    out = resolve(ask("Consumer Tax", "Consumer",
                      "The Gadget offering moved from the Small Business segment into the Consumer Tax segment.",
                      "The company also renamed the Small Business, Consumer Tax, and Pro segments as the Small Business "
                      "& Self-Employed, Consumer, and Partner segments, respectively.",
                      "The Consumer segment includes tax preparation products and the Gadget offering."))
    assert (out.outcome, out.type) == (DECIDED, "REDEFINED")
    assert any(a["type"] == "RENAMED" for a in out.also)
