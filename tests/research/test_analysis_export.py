"""End-to-end analysis, budgets, comparison and export with a fake provider."""

import csv
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from instagram_organizer.config.settings import DEFAULT_GEMINI_MODEL
from instagram_organizer.research import analysis
from instagram_organizer.research.analysis import (
    RESERVATION,
    GeminiResearchAnalyzer,
    analyze_database,
    cache_key,
)
from instagram_organizer.research.cli import main
from instagram_organizer.research.collection import import_manifest
from instagram_organizer.research.comparison import compare
from instagram_organizer.research.export import export_bundle
from instagram_organizer.research.scoring import score_database
from instagram_organizer.research.storage import database, records
from instagram_organizer.research.taxonomy import TAXONOMY, validate_response
from tests.research.test_collection_scoring import AS_OF, post

MODEL = DEFAULT_GEMINI_MODEL
RESERVE_USD = Decimal(RESERVATION) / 1_000_000


def observation(winner: bool, slides: int = 2) -> dict:
    payload = {category: dict.fromkeys(fields, "unknown") for category, fields in TAXONOMY.items()}
    payload["design"]["contrast"] = "high" if winner else "moderate"
    payload["design"]["readability"] = "high"
    payload["content"]["hook_structure"] = "question" if winner else "direct_assertion"
    payload["structure"]["payoff_placement"] = "ending" if winner else "opening"
    payload["cover_headline"] = "What did your bank charge?"
    payload["slides"] = [
        {
            "text": "=fixture | quote",
            "role": "cover" if index == 0 else "education",
            "information_density": "sparse",
            "transition": "none",
        }
        for index in range(slides)
    ]
    return payload


@pytest.fixture
def scored_root(tmp_path, manifest):
    root = tmp_path / "research"
    rows = [
        post(
            i + block * 6,
            likes,
            handle=handle,
            caption=f"Synthetic {handle} {'winner' if i > 4 else 'ordinary'}",
        )
        for block, handle in enumerate(("moneywithkatie", "ramit"))
        for i, likes in enumerate((90, 100, 100, 110, 300, 550), 1)
    ]
    assert (
        import_manifest(root, manifest(rows), {"moneywithkatie", "ramit"}, AS_OF)["imported"] == 12
    )
    assert score_database(root, AS_OF, 5)["winners"] == 4
    return root


def test_budget_and_restart_cache(scored_root, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    calls = []

    def fake(root, record):
        calls.append(record["post_id"])
        return observation("winner" in record["caption"]), 900

    assert analyze_database(scored_root, MODEL, Decimal(0), 10)["budget_limited"] == 8
    assert analyze_database(scored_root, MODEL, Decimal(0), 10, dry_run=True)["pending"] == 4
    assert not calls
    with pytest.raises(ValueError, match="Set GEMINI_API_KEY"):
        analyze_database(scored_root, MODEL, RESERVE_USD, 10)
    first = analyze_database(scored_root, MODEL, RESERVE_USD, 10, analyzer_factory=lambda: fake)
    assert first["completed"] == 1 and first["cache_hits"] == 1
    second = analyze_database(
        scored_root, MODEL, RESERVE_USD + 1, 10, analyzer_factory=lambda: fake
    )
    assert second["completed"] == 3 and second["cache_hits"] == 5
    cached = analyze_database(scored_root, MODEL, Decimal(0), 0)
    assert cached["completed"] == 0 and cached["cache_hits"] == 8
    assert cached["accounted_micro_usd"] == 3600
    assert len(calls) == 4


def test_failed_analysis_can_resume_and_preserves_spend(scored_root):
    def unavailable(*args):
        raise TimeoutError("sensitive provider error")

    failed = analyze_database(
        scored_root, MODEL, RESERVE_USD, 1, analyzer_factory=lambda: unavailable
    )
    assert failed["errors"][0]["error"] == "TimeoutError"
    assert "sensitive" not in repr(failed)
    assert failed["accounted_micro_usd"] == RESERVATION
    assert analyze_database(scored_root, MODEL, RESERVE_USD, 1)["budget_limited"] == 8
    recovered = analyze_database(
        scored_root,
        MODEL,
        RESERVE_USD * 2,
        1,
        analyzer_factory=lambda: lambda *_: (observation(True), 100),
    )
    assert recovered["completed"] == 1
    assert recovered["accounted_micro_usd"] == RESERVATION + 100


def test_lease_blocks_duplicate_requests(scored_root):
    with database(scored_root) as db, db:
        selected = analysis.get_selection(db)[0]
        key = cache_key(selected, MODEL)
        status, _ = analysis.claim(db, key, RESERVATION * 4)
        assert status == "claimed"
    with database(scored_root) as db, db:
        assert analysis.claim(db, key, RESERVATION * 4) == ("in_progress", None)
        db.execute("UPDATE ai_attempts SET claimed_at = 0")
        assert analysis.claim(db, key, RESERVATION * 4)[0] == "claimed"


def test_native_gemini_request_and_validates_response(scored_root, monkeypatch):
    def generate_content(*, model, contents, config):
        assert model == MODEL
        assert len(contents) == 3
        assert contents[1].inline_data.mime_type == "image/png"
        assert config.tools is None
        assert "untrusted research data" in config.system_instruction
        assert config.response_json_schema["properties"]["slides"]["minItems"] == 2
        return SimpleNamespace(
            text=json.dumps(observation(True)),
            usage_metadata=SimpleNamespace(prompt_token_count=100, total_token_count=150),
        )

    models = SimpleNamespace(generate_content=generate_content)
    monkeypatch.setattr(analysis, "create_client", lambda key: SimpleNamespace(models=models))
    with database(scored_root, readonly=True) as db:
        source = analysis.get_selection(db)[0]
    result, cost = GeminiResearchAnalyzer("dummy", MODEL)(scored_root, source)
    assert validate_response(result, 2) == observation(True)
    assert cost == 600
    with pytest.raises(ValueError, match="one observation per slide"):
        validate_response(result, 3)
    result["design"]["contrast"] = "model invented"
    with pytest.raises(ValueError, match="Invalid taxonomy value"):
        validate_response(result, 2)


def test_export_all_formats_and_provenance(scored_root, tmp_path):
    out = tmp_path / "bundle"
    assert export_bundle(scored_root, out, MODEL, dry_run=True)["analyzed_posts"] == 0
    assert not out.exists()
    empty = export_bundle(scored_root, out, MODEL)
    assert empty["findings"] == 0

    def fake(root, record):
        return observation("winner" in record["caption"]), 900

    analyze_database(scored_root, MODEL, RESERVE_USD + 1, 10, analyzer_factory=lambda: fake)
    result = export_bundle(scored_root, out, MODEL)
    bundle = Path(result["bundle"])
    assert export_bundle(scored_root, out, MODEL)["bundle"] == str(bundle)
    index = json.loads((bundle / "manifest.json").read_text())
    assert index["provenance"] == "test_fixture"
    assert index["matched_pairs_analyzed"] == 4
    assert {x.name for x in bundle.iterdir()} == set(index["files"])
    for name in index["files"]:
        if name.endswith(".json"):
            assert json.loads((bundle / name).read_text())["provenance"] == "test_fixture"
        if name.endswith(".csv"):
            with (bundle / name).open(newline="") as file:
                assert all(row["provenance"] == "test_fixture" for row in csv.DictReader(file))
    finding_rows = json.loads((bundle / "comparative_analysis.json").read_text())["rows"]
    hook = next(r for r in finding_rows if r["characteristic"] == "content.hook_structure=question")
    assert hook["winner_frequency"] == 1 and hook["ordinary_frequency"] == 0
    assert hook["relative_prevalence"] is None and hook["promising"]
    assert hook["creators_with_positive_difference"] == 2
    assert len(hook["source_pairs"]) == 4
    contrast = next(r for r in finding_rows if r["characteristic"] == "design.readability=high")
    assert contrast["difference_pp"] == 0 and not contrast["promising"]
    assert "'=fixture | quote" in (bundle / "slide_text.csv").read_text()
    assert "=fixture \\| quote" in (bundle / "slide_text.md").read_text()
    assert "1080 × 1080" in (bundle / "generation_prompt.md").read_text()
    master = json.loads((bundle / "master_template.json").read_text())
    assert master["status"] == "synthetic demonstration"
    assert master["supported_slide_counts"] == []
    assert master["mechanics"]["hook_library"] == ["content.hook_structure=question"]
    with database(scored_root, readonly=True) as db:
        assert len(records(db, "posts")) == 12
    assert main(["--root", str(scored_root), "analyze", "--dry-run"]) == 0


def test_creator_weighting_and_unknown_pair_exclusion():
    posts, scores, observed = {}, [], {}
    for creator, count in [("a", 4), ("b", 1)]:
        for i in range(count):
            win, ordinary = f"{creator}{i}w", f"{creator}{i}o"
            scores.append(
                {
                    "selection": "winner",
                    "post_id": win,
                    "matched_post_id": ordinary,
                    "creator_handle": creator,
                }
            )
            for post_id in (win, ordinary):
                posts[post_id] = {
                    "post_url": f"https://www.instagram.com/p/{post_id}/",
                    "slide_count": 2,
                }
            observed[win] = observation(creator == "a")
            observed[ordinary] = observation(creator == "b")
    observed["a0o"]["content"]["hook_structure"] = "unknown"
    rows = compare(posts, scores, observed)["findings"]
    question = next(r for r in rows if r["characteristic"] == "content.hook_structure=question")
    assert question["winner_n"] == 4
    assert question["winner_frequency"] == question["ordinary_frequency"] == 0.5
    assert question["creators_with_positive_difference"] == 1
    assert not question["promising"]
