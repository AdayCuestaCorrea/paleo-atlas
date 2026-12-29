"""Body sizes for the comparator: the rule that reads lengths from verified facts."""

import json

import pytest

from paleo import sizes


def cand(statement: str, taxon: str = "Tyrannosaurus", key: str = "x", fid: str = "F001"):
    return sizes.classify(sizes.Candidate(key, fid, statement, "", f"{key}:enwiki:2"), taxon)


def spans(text: str) -> list[tuple[float, float]]:
    return [(r.min_m, r.max_m) for r in sizes.readings(text)]


def test_readings_ranges_units_and_words():
    assert spans("between 11.1 and 13 meters long") == [(11.1, 13.0)]
    assert spans("measured 22 to 24 feet long") == [(6.706, 7.315)]
    assert spans("about 60 centimeters long") == [(0.6, 0.6)]
    assert spans("up to six meters in length") == [(6.0, 6.0)]
    assert spans("de 4,5 m") == [(4.5, 4.5)]  # decimal comma
    # A conversion in brackets is the same reading, not a second length.
    assert spans("reached around 12 meters (39.7 feet) in length") == [(12.0, 12.0)]
    assert spans("reaching 153 mm or 6 inches in length") == [(0.153, 0.153)]


def test_qualifiers():
    assert [r.qualifier for r in sizes.readings("could reach up to 13 meters")] == ["up_to"]
    assert [r.qualifier for r in sizes.readings("a total length of over 12 meters")] == ["at_least"]
    assert [r.qualifier for r in sizes.readings("4 to 5 meters long")] == ["range"]


@pytest.mark.parametrize(
    ("taxon", "statement"),
    [
        ("Saurornitholestes", "Saurornitholestes measured approximately 1.8 meters in length."),
        ("Tyrannosaurus", "Adult T. rex reached between 11.1 and 13 meters in length."),
        # The height is another dimension, not a second length.
        (
            "Gallimimus",
            "Gallimimus was approximately 6 meters long and 1.9 meters tall at the hip.",
        ),
    ],
)
def test_accepted_by_the_rule(taxon, statement):
    c = cand(statement, taxon)
    assert c.status == "accepted" and len(c.readings) == 1


@pytest.mark.parametrize(
    "statement",
    [
        "The largest known Tyrannosaurus skulls measure up to 1.52 meters in length.",
        "The enlarged pedal claw on the second digit was 7.5 mm long.",
        "Estimates suggest a maximum running speed of 12.57 to 13.82 m/s.",
        "The fossilized cypress trees were estimated to be 15.3 meters tall.",
    ],
)
def test_rejected_by_the_rule(statement):
    assert cand(statement).status == "rejected"


@pytest.mark.parametrize(
    "statement",
    [
        "The known specimen of Haolong is a nearly complete juvenile measuring about 2.45 meters.",
        "Despite being known only from fragmentary remains, it was 30 to 35 meters long.",
        "It is debated whether lengths of 5 meters or more for D. terrelli are accurate.",
        # The animal is not the subject: a part of it is (only the model can tell).
        "The humeri of Eurotrochilus measure between 6.0 and 6.5 millimeters.",
        "Tyrannosaurus possessed gill rakers that were 3 to 12 centimeters long.",
        "Specimens of T. rex measured between 11.1 and 13 meters long.",
        # A part and the body in one sentence: the model decides which number is which.
        "Acrocanthosaurus had an estimated skull length of 1.23 to 1.29 meters and a body "
        "length of 11 to 12 meters.",
    ],
)
def test_doubtful_goes_to_the_model(statement):
    assert cand(statement).status == "doubtful"


def test_model_numbers_must_be_in_the_sentence():
    s = "Acrocanthosaurus had a skull 1.23 to 1.29 meters long and a body length of 11 to 12 m."
    ok = sizes.apply_label(cand(s), {"adult_body_length": True, "min_m": 11.0, "max_m": 12.0})
    assert ok.status == "accepted" and (ok.readings[0].min_m, ok.readings[0].max_m) == (11, 12)
    made_up = sizes.apply_label(cand(s), {"adult_body_length": True, "min_m": 11.5, "max_m": 12.0})
    assert made_up.status == "rejected"
    no = sizes.apply_label(cand(s), {"adult_body_length": False, "min_m": None, "max_m": None})
    assert no.status == "rejected"


def test_main_estimate_is_the_one_closest_to_the_median(tmp_path):
    facts = {"taxon": "Dunkleosteus", "taxon_key": "dunk", "citations": {
        "dunk:enwiki:2": {"title": "Dunkleosteus", "url": "https://en.wikipedia.org/wiki/D?oldid=1",
                          "license": "CC BY-SA 4.0"}}}  # fmt: skip
    (tmp_path / "dunk.json").write_text(json.dumps(facts))
    cs = [
        cand("Dunkleosteus was about 3.4 meters long.", "Dunkleosteus", "dunk", "F1"),
        cand("Dunkleosteus measured 3 to 4 meters long.", "Dunkleosteus", "dunk", "F2"),
        cand("D. terrelli was estimated at 10 meters long.", "Dunkleosteus", "dunk", "F3"),
    ]
    (row,) = sizes.taxon_sizes(cs, tmp_path)
    assert row["main_fact_id"] == "F2"  # middle 3.5 is closest to the median (3.5)
    assert (row["span_min_m"], row["span_max_m"]) == (3.0, 10.0)
    assert [e["fact_id"] for e in row["estimates"]][-1] == "F3"
    assert row["estimates"][0]["source_url"].endswith("oldid=1")


def test_a_figure_the_sentence_questions_is_not_published(tmp_path):
    facts = {"taxon": "Liopleurodon", "taxon_key": "lio", "citations": {}}
    (tmp_path / "lio.json").write_text(json.dumps(facts))
    cs = [
        cand("Liopleurodon was about 6 meters long.", "Liopleurodon", "lio", "F1"),
        cand("Liopleurodon was 25 meters long, an exaggerated size.", "Liopleurodon", "lio", "F2"),
    ]
    cs[1].status = "accepted"  # as if the model had said yes
    (row,) = sizes.taxon_sizes(cs, tmp_path)
    assert [e["fact_id"] for e in row["estimates"]] == ["F1"]


def test_old_estimates_are_listed_but_never_the_main_one(tmp_path):
    facts = {"taxon": "Patagotitan", "taxon_key": "pat", "citations": {}}
    (tmp_path / "pat.json").write_text(json.dumps(facts))
    cs = [
        cand("Patagotitan was 31 meters long.", "Patagotitan", "pat", "F1"),
        cand("Patagotitan was initially estimated at 37 meters long.", "Patagotitan", "pat", "F2"),
        cand("Patagotitan measured 40 meters long.", "Patagotitan", "pat", "F3"),
    ]
    for c in cs:
        c.status = "accepted"
    (row,) = sizes.taxon_sizes(cs, tmp_path)
    # Two current figures (31, 40): the tie goes to the one nearer all of them (37).
    assert row["main_fact_id"] == "F3" and row["estimates"][-1]["fact_id"] == "F2"
    assert not row["only_old_estimates"]


def test_none_quote_does_not_fail(tmp_path):
    facts = {
        "taxon": "Tyrannosaurus",
        "taxon_key": "trex",
        "citations": {},
        "facts": [
            {
                "fact_id": "F1",
                "statement": "Tyrannosaurus was about 12 meters long.",
                "quote": None,
                "chunk_id": "trex:enwiki:1",
            }
        ],
    }
    (tmp_path / "trex.json").write_text(json.dumps(facts))
    cs = sizes.candidates(facts)
    assert len(cs) == 1 and cs[0].quote == ""
    (row,) = sizes.taxon_sizes(cs, tmp_path)
    assert row["main_fact_id"] == "F1" and row["estimates"][0]["partial_remains"] is False
    # Direct callers passing quote=None must also succeed.
    direct = sizes.classify(
        sizes.Candidate("trex", "F2", "Tyrannosaurus was about 12 meters long.", None, "c"),
        "Tyrannosaurus",
    )
    (direct_row,) = sizes.taxon_sizes([direct], tmp_path)
    assert (
        direct_row["main_fact_id"] == "F2"
        and direct_row["estimates"][0]["partial_remains"] is False
    )


def test_svg_cleaning_keeps_the_drawing_only():
    raw = (
        b'<?xml version="1.0"?>\n<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 20010904//EN"\n'
        b' "http://www.w3.org/TR/2001/REC-SVG-20010904/DTD/svg10.dtd">\n'
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10pt" height="5pt" viewBox="0 0 10 5">'
        b'<metadata>potrace</metadata><g transform="scale(1)" onclick="x()">'
        b'<path d="M0 0h10v5z"/></g></svg>'
    )
    out = sizes.clean_svg(raw).decode()
    assert "viewBox" in out and "<path" in out and "d=" in out
    assert "metadata" not in out and "onclick" not in out and "10pt" not in out
    assert sizes.clean_svg(raw.replace(b"<path", b"<script>x()</script><path")) is None
    assert sizes.clean_svg(b'<!DOCTYPE x [<!ENTITY a "b">]><svg viewBox="0 0 1 1"/>') is None
    assert sizes.clean_svg(b"<svg><foreignObject/></svg>") is None
