"""Checks on the committed data files. No database needed."""

import copy
import json
import re
from typing import Any

import pytest

from app.db.seed import (
    DEFAULT_DATA_DIR,
    TEMPLATE_NAME,
    SeedError,
    _validator,
    read_seed_files,
    schema_problems,
    scheme_file_problems,
)
from app.pipeline.source import read_source

SCHEMA_PATH = DEFAULT_DATA_DIR / "scheme.schema.json"
# Member and household attributes a rule may use. Changing this list is a deliberate act: update
# data/scheme.schema.json (and backend/app/rules/fields.py once it exists) in the same change.
ATTRIBUTE_FIELDS = {
    "age",
    "gender",
    "marital_status",
    "occupation",
    "education",
    "is_student",
    "current_study_level",
    "disability",
    "state",
    "district",
    "area_type",
    "income_band_max",
    "category",
    "house_type",
    "is_bpl",
    "owns_cultivable_land",
    "paid_income_tax_last_year",
    "govt_employee",
    "pension_band",
    "is_registered_professional",
    "holds_constitutional_post",
    "is_remarried",
}


def load(name: str) -> dict[str, Any]:
    return json.loads((DEFAULT_DATA_DIR / name).read_text(encoding="utf-8"))


def rule_problems(*nodes: dict[str, Any], fixable: list[str] | None = None) -> list[str]:
    scheme = copy.deepcopy(load("schemes_seed/pm-kisan.json"))
    scheme["version"]["rules"] = {"all": list(nodes)}
    if fixable is not None:
        scheme["version"]["rules"]["fixable"] = fixable
    return schema_problems(_validator(SCHEMA_PATH), scheme)


def test_committed_files_are_valid() -> None:
    data = read_seed_files()

    assert len(data.documents) >= 15
    # "At least", not "exactly": approved schemes are added to this folder by pull request.
    assert {"pm-kisan", "ignwps"} <= {s["slug"] for s in data.schemes}


def test_template_is_valid_and_never_loaded() -> None:
    template = load(f"schemes_seed/{TEMPLATE_NAME}")
    known = {d["code"] for d in load("documents.json")["documents"]}

    assert schema_problems(_validator(SCHEMA_PATH), template) == []
    # file_stem=None: the template's slug is a placeholder, not a file name.
    assert scheme_file_problems(template, known, None) == []
    assert "replace-with-scheme-slug" not in {s["slug"] for s in read_seed_files().schemes}


def test_template_in_the_seed_folder_is_skipped_by_name(tmp_path: Any) -> None:
    """A valid-looking TEMPLATE.json next to a real scheme must not become a scheme: it would show
    up on /schemes and in the landing page's category counts with a placeholder category."""
    for name in ("documents.json", "documents.schema.json", "scheme.schema.json"):
        (tmp_path / name).write_text((DEFAULT_DATA_DIR / name).read_text(encoding="utf-8"))
    seeds = tmp_path / "schemes_seed"
    seeds.mkdir()
    for name in ("pm-kisan.json", TEMPLATE_NAME):
        source = DEFAULT_DATA_DIR / "schemes_seed" / name
        (seeds / name).write_text(source.read_text(encoding="utf-8"))

    schemes = read_seed_files(tmp_path).schemes

    assert [s["slug"] for s in schemes] == ["pm-kisan"]


def test_committed_schemes_have_real_categories() -> None:
    categories = {s["category"] for s in read_seed_files().schemes}

    assert "replace_with_category" not in categories
    assert {"farmer", "widow_pension"} <= categories <= set(CATEGORIES)


CATEGORIES = [
    "education",
    "health",
    "housing",
    "family_welfare",
    "farmer",
    "widow_pension",
    "pension",
]


def test_schema_allows_exactly_the_agreed_categories() -> None:
    """The landing cards and the Schemes page are written against this list
    (frontend/lib/categories.ts, checked by a frontend unit test). Changing it is a decision, so it
    is pinned here."""
    allowed = load("scheme.schema.json")["properties"]["category"]["enum"]

    assert allowed == CATEGORIES


@pytest.mark.parametrize("category", CATEGORIES)
def test_every_listed_category_is_accepted(category: str) -> None:
    scheme = load("schemes_seed/pm-kisan.json") | {"category": category}

    assert schema_problems(_validator(SCHEMA_PATH), scheme) == []


@pytest.mark.parametrize("category", ["student", "helth", "replace_with_category", "Farmer", ""])
def test_a_category_outside_the_list_is_rejected(category: str) -> None:
    scheme = load("schemes_seed/pm-kisan.json") | {"category": category}

    assert schema_problems(_validator(SCHEMA_PATH), scheme) != []


def test_benefit_quotes_noted_in_a_seed_file_are_word_for_word_in_its_source_text() -> None:
    """A seed file has no field for source quotes (they live in the review item and the pull
    request), so an approved scheme records the ones behind benefit_text_en in labeller_notes as
    'Source quote (benefit_text_en): <words>'. This keeps them honest: each must appear word for
    word (whitespace aside) in data/scheme_sources/<slug>.txt, as the extractor requires."""
    prefix = "Source quote (benefit_text_en): "
    checked = 0
    for scheme in read_seed_files().schemes:
        quotes = (
            [
                n.removeprefix(prefix)
                for n in scheme["labeller_notes"]["notes"]
                if n.startswith(prefix)
            ]
            if "labeller_notes" in scheme
            else []
        )
        if not quotes:
            continue
        source = " ".join(read_source(scheme["slug"]).text.split())
        for quote in quotes:
            assert (
                " ".join(quote.split()) in source
            ), f"{scheme['slug']}: {quote!r} is not in the source"
            checked += 1
    assert checked >= 1  # ignoaps records its benefit quotes


def test_the_hand_labelled_examples_are_marked_unverified() -> None:
    """The ground-truth copies (data/ground_truth/) are the hand-labelled examples: not checked
    against the source page by anyone, so they must say so."""
    for slug in ("pm-kisan", "ignwps"):
        scheme = load(f"ground_truth/{slug}.json")
        assert scheme["labeller_notes"]["example"] is True
        assert scheme["labeller_notes"]["source_reached"] is False
        assert scheme["version"]["verified_at"] is None


def test_a_seed_file_still_marked_as_an_example_is_unverified() -> None:
    """A seed file may be replaced by a reviewed proposal (bump_version), which is no example. One
    that still says it is an example must also say nobody has checked it."""
    for scheme in read_seed_files().schemes:
        notes = scheme.get("labeller_notes", {})
        if notes.get("example") is True:
            assert scheme["version"]["verified_at"] is None, scheme["slug"]


def test_field_list_matches_attributes_and_document_catalogue() -> None:
    """A document added to documents.json needs its has_<code> field in the schema, and back."""
    allowed = set(json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["$defs"]["field"]["enum"])
    document_fields = {f"has_{d['code']}" for d in load("documents.json")["documents"]}

    assert allowed == ATTRIBUTE_FIELDS | document_fields


def test_valid_rules_are_accepted() -> None:
    assert (
        rule_problems(
            {"field": "age", "op": "between", "value": [18, 60]},
            {"field": "category", "op": "in", "value": ["SC", "ST"]},
            {"not": {"field": "is_student", "op": "is_true"}},
            {
                "any": [
                    {"field": "state", "op": "eq", "value": "UP"},
                    {"field": "area_type", "op": "neq", "value": "urban"},
                ]
            },
            fixable=["has_land_record"],
        )
        == []
    )


@pytest.mark.parametrize(
    ("node", "fragment"),
    [
        ({"field": "incme_band_max", "op": "lte", "value": 1}, "not one of"),
        ({"field": "age", "op": "greater", "value": 1}, "not one of"),
        ({"field": "age", "op": "between", "value": [1, 2, 3]}, "too long"),
        ({"field": "age", "op": "between", "value": [1]}, "too short"),
        ({"field": "age", "op": "gte", "value": "18"}, "not of type 'number'"),
        ({"field": "age", "op": "gte"}, "'value' is a required property"),
        ({"field": "category", "op": "in", "value": "SC"}, "is not of type 'array'"),
        ({"field": "is_student", "op": "is_true", "value": True}, "does not allow"),
        ({"any": [{"field": "age", "op": "gte"}]}, "'value' is a required property"),
        ({"all": []}, "should be non-empty"),
        ({"field": "age", "op": "gte", "value": 1, "all": []}, "Additional properties"),
    ],
)
def test_bad_rules_are_rejected_with_a_useful_message(node: dict[str, Any], fragment: str) -> None:
    problems = rule_problems(node)

    assert problems, "expected the schema to reject this rule"
    assert any(fragment in p for p in problems), problems


def test_fixable_must_name_a_known_field() -> None:
    assert rule_problems({"field": "age", "op": "gte", "value": 1}, fixable=["has_bank"])


def test_scheme_level_and_state_must_agree() -> None:
    validator = _validator(SCHEMA_PATH)
    scheme = load("schemes_seed/pm-kisan.json")

    central_with_state = {**scheme, "state": "UP"}
    state_without_state = {**scheme, "level": "state", "state": None}
    state_ok = {**scheme, "level": "state", "state": "UP"}

    assert schema_problems(validator, central_with_state)
    assert schema_problems(validator, state_without_state)
    assert schema_problems(validator, state_ok) == []


def test_typo_in_a_scheme_key_is_rejected() -> None:
    scheme = {**load("schemes_seed/pm-kisan.json"), "catgory": "farmer"}

    assert any("catgory" in p for p in schema_problems(_validator(SCHEMA_PATH), scheme))


def test_cross_file_checks() -> None:
    scheme = copy.deepcopy(load("schemes_seed/pm-kisan.json"))
    known = {d["code"] for d in load("documents.json")["documents"]}
    scheme["version"]["documents"].append({"code": "made_up_document"})
    # Repeat a paper the file already lists, whichever it is (the committed file may be replaced).
    repeated = scheme["version"]["documents"][0]["code"]
    scheme["version"]["documents"].append({"code": repeated})
    scheme["version"]["deadline_start"] = "2027-05-01"
    scheme["version"]["deadline_end"] = "2027-04-01"

    problems = scheme_file_problems(scheme, known, "other-name")

    assert any("must equal the file name" in p for p in problems)
    assert any("'made_up_document' is not in documents.json" in p for p in problems)
    assert any(f"'{repeated}' is listed twice" in p for p in problems)
    assert any("deadline_end is before deadline_start" in p for p in problems)


def test_not_checked_lines_must_line_up_in_both_languages_and_be_real_text() -> None:
    scheme = copy.deepcopy(load("schemes_seed/ignoaps.json"))
    known = {d["code"] for d in load("documents.json")["documents"]}
    assert scheme_file_problems(scheme, known, "ignoaps") == []

    scheme["version"]["not_checked_hi"] = scheme["version"]["not_checked_hi"][:1]
    problems = scheme_file_problems(scheme, known, "ignoaps")
    assert any("one line for each line of not_checked_en" in p for p in problems)

    scheme["version"]["not_checked_hi"] = None  # not written yet: allowed
    assert scheme_file_problems(scheme, known, "ignoaps") == []
    for bad in ("one long string", [""], [3]):
        scheme["version"]["not_checked_en"] = bad
        assert schema_problems(_validator(SCHEMA_PATH), scheme), bad


def test_every_scheme_with_technical_notes_also_has_lines_a_family_can_read() -> None:
    """A scheme whose labeller listed conditions the app cannot check must tell families too."""
    schemes = read_seed_files().schemes
    with_notes = [s for s in schemes if s["labeller_notes"].get("not_encoded")]
    # ignoaps and ayushman-vay-vandana. pm-kisan and ignwps used to have such a list; their
    # replacements (bump_version) write what is not encoded as lines in labeller_notes.notes
    # instead, so the check below keeps its teeth for the files that do use the list.
    assert len(with_notes) >= 2
    for scheme in with_notes:
        lines = scheme["version"].get("not_checked_en", [])
        assert lines, f"{scheme['slug']}: not_encoded has notes but not_checked_en is empty"
        # Plain words: no field names (is_bpl, applicant_family) and no quoted code.
        for line in lines + (scheme["version"].get("not_checked_hi") or []):
            assert not re.search(r"\b[a-z]+_[a-z_]+\b", line), f"{scheme['slug']}: {line!r}"


def test_up_obc_papers_alternatives_are_optional_and_the_institute_papers_are_required() -> None:
    """The residence proof is 'any one of' five papers, so none is required; the student ID and the
    fee receipt or admission letter are separate papers the page asks for."""
    papers = {
        d["code"]: d["required"]
        for d in load("schemes_seed/up-obc-post-matric.json")["version"]["documents"]
    }

    for alternative in ("ration_card", "aadhaar_card", "voter_id", "driving_licence", "pan_card"):
        assert papers[alternative] is False, alternative
    for needed in (
        "student_id_card",
        "fee_receipt_or_admission_letter",
        "bank_account_aadhaar_linked",
        "caste_certificate",
        "income_certificate",
        "marksheet",
    ):
        assert papers[needed] is True, needed


def test_pmay_g_keeps_its_three_rules_and_leaves_out_the_two_traps() -> None:
    """The workflow wrote the income-tax rule without any_member (so it only looked at the person
    being checked), and the owner decided against a government-employee rule (our answer also
    counts people who used to work in a government job). No deadline is set: the page's date is
    stale."""
    scheme = load("schemes_seed/pmay-g.json")
    rules = scheme["version"]["rules"]["all"]

    assert rules[0] == {"field": "area_type", "op": "eq", "value": "rural"}
    assert rules[1] == {"field": "house_type", "op": "in", "value": ["no_house", "kutcha"]}
    assert rules[2] == {
        "not": {"any_member": {"field": "paid_income_tax_last_year", "op": "is_true"}}
    }
    assert len(rules) == 3
    assert "govt_employee" not in json.dumps(rules)
    assert scheme["version"]["deadline_start"] is None and scheme["version"]["deadline_end"] is None
    english = scheme["version"]["not_checked_en"]
    assert "If anyone in your family works in a government job now, you cannot apply." in english
    assert english[-1] == "Ask the office whether applications are open now."
    papers = {d["code"]: d["required"] for d in scheme["version"]["documents"]}
    assert papers == {
        "aadhaar_card": True,
        "mgnrega_job_card": True,
        "bank_account_aadhaar_linked": True,
    }


def test_ignoaps_says_what_it_does_not_check_in_plain_words() -> None:
    version = load("schemes_seed/ignoaps.json")["version"]
    english = " ".join(version["not_checked_en"])

    assert "citizen of India" in english and "affidavit" in english
    assert len(version["not_checked_hi"]) == len(version["not_checked_en"]) == 2
    assert "_" not in english  # no field names such as is_bpl


def test_loader_reports_every_problem_at_once(tmp_path: Any) -> None:
    for name in ("documents.json", "documents.schema.json", "scheme.schema.json"):
        (tmp_path / name).write_text((DEFAULT_DATA_DIR / name).read_text(encoding="utf-8"))
    seeds = tmp_path / "schemes_seed"
    seeds.mkdir()
    (seeds / "broken-json.json").write_text("{ not json")
    good = load("schemes_seed/pm-kisan.json")
    (seeds / "wrong-name.json").write_text(json.dumps(good))  # slug pm-kisan != file name
    unknown_doc = copy.deepcopy(good) | {"slug": "unknown-doc"}
    unknown_doc["version"]["documents"] = [{"code": "nope"}]
    (seeds / "unknown-doc.json").write_text(json.dumps(unknown_doc))

    with pytest.raises(SeedError) as error:
        read_seed_files(tmp_path)

    assert len(error.value.problems) == 3, error.value.problems


def test_engine_field_list_matches_the_test_pin() -> None:
    from app.rules.fields import ATTRIBUTE_FIELDS as ENGINE_FIELDS

    assert ENGINE_FIELDS == ATTRIBUTE_FIELDS


def test_any_member_is_accepted_by_the_schema() -> None:
    rule = {"not": {"any_member": {"field": "paid_income_tax_last_year", "op": "is_true"}}}

    assert rule_problems(rule) == []
    assert rule_problems({"any_member": rule["not"]["any_member"], "among": "household"}) == []


@pytest.mark.parametrize(
    "node",
    [
        {"any_member": {"field": "age", "op": "gte", "value": 1}, "among": "everyone"},
        {"any_member": {"field": "age", "op": "gte", "value": 1}, "extra": 1},
        {"any_member": {"field": "agee", "op": "gte", "value": 1}},
        {"any_member": []},
    ],
)
def test_bad_any_member_is_rejected(node: dict[str, Any]) -> None:
    assert rule_problems(node)


def test_engine_accepts_every_committed_scheme() -> None:
    """The schema cannot check value lists (grup_d) or the combination rules; the engine can."""
    from app.rules.engine import validate_rules

    for scheme in read_seed_files().schemes:
        validate_rules(scheme["version"]["rules"])


def test_seed_folder_holds_only_json_files() -> None:
    """Source text belongs in data/scheme_sources/; a stray .txt here was once committed."""
    stray = sorted(
        path.name
        for path in (DEFAULT_DATA_DIR / "schemes_seed").iterdir()
        if path.suffix != ".json"
    )

    assert stray == [], f"move these to data/scheme_sources/ or delete them: {stray}"


def test_the_pm_kisan_source_keeps_its_second_labelled_block_word_for_word() -> None:
    """The PIB release of 2019 has no amount, so the 2026 PIB paragraph was added as a labelled
    second block. The benefit amounts must be in the file, in the exact words, with its own URL."""
    source = read_source("pm-kisan")
    text = " ".join(source.text.split())

    assert source.url == "https://pib.gov.in/PressReleasePage.aspx?PRID=1575610"
    assert "=== SECOND SOURCE, added for the benefit amount: PIB" in source.text
    assert "doc2026620898101.pdf" in source.text
    assert "each eligible farmer family receives annual financial assistance of ₹6,000" in text
    assert "disbursed in three equal instalments of ₹2,000" in text
