"""Carousel collection and scoring contracts, using synthetic local inputs."""

from datetime import date
from fractions import Fraction
from pathlib import Path

import pytest
from PIL import Image

from instagram_organizer.research.cli import main
from instagram_organizer.research.collection import import_manifest, read_accounts
from instagram_organizer.research.scoring import classification, rank_posts
from instagram_organizer.research.storage import database, get_state, records

AS_OF = date(2026, 11, 30)


def post(number, likes, *, handle="moneywithkatie", **changes):
    return {
        "media_type": "CAROUSEL_ALBUM",
        "creator_handle": handle,
        "post_id": str(number),
        "post_url": f"https://www.instagram.com/p/fixture_{number}/",
        "published_at": "2026-11-20T12:00:00Z",
        "collected_at": "2026-11-30T12:00:00Z",
        "caption": "Synthetic test caption",
        "data_source": "synthetic",
        "slides": [
            {"path": "2.png", "media_type": "IMAGE"},
            {"path": "1.png", "media_type": "IMAGE"},
        ],
        "metrics": {"likes": likes, "comments": None},
        **changes,
    }


def test_import_restart_slide_order_and_exclusion(tmp_path, manifest, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    root = tmp_path / "out"
    rows = [
        post(1, 0),
        post(2, None),
        post(3, 10, media_type="VIDEO"),
        post(4, 10, published_at="2026-08-01T00:00:00Z"),
        post(5, 10, handle="other_account"),
    ]
    path = manifest(rows)
    args = ["--root", str(root), "import", str(path), "--as-of", str(AS_OF)]
    assert main([*args, "--dry-run"]) == 0
    assert not root.exists()
    assert main(args) == main(args) == 0
    with database(root, readonly=True) as db:
        first, second = records(db, "posts")
    assert first["post_age_days"] == 10
    assert first["observable_engagement"] == 0
    assert first["available_metrics"] == ["likes"]
    assert second["observable_engagement"] is None
    assert second["metrics"]["comments"] is None
    with Image.open(root / first["slides"][0]["path"]) as image:
        assert image.getpixel((0, 0)) == (0, 128, 0)
    assert read_accounts(Path("config/research-accounts.json")) == {
        "moneywithkatie",
        "thefinancialdiet",
        "herfirst100k",
        "ramit",
        "salarytransparentstreet",
    }


def test_invalid_rows_isolated_and_run_invalidated_after_new_snapshot(tmp_path, manifest):
    root = tmp_path / "out"
    handles = {"moneywithkatie"}
    rows = [
        post(1, 100),
        post(2, True),
        post(3, 12, slides=[{"path": "../untrusted.png", "media_type": "IMAGE"}] * 2),
        post(4, 10, post_url=post(1, 0)["post_url"]),
    ]
    summary = import_manifest(root, manifest(rows), handles, AS_OF)
    assert summary["imported"] == 1
    assert [row["row"] for row in summary["errors"]] == [2, 3, 4]
    args = ["--root", str(root), "score", "--as-of", str(AS_OF)]
    assert main(args) == 0
    changed = post(1, 120, collected_at="2026-11-30T13:00:00Z")
    assert import_manifest(root, manifest([changed]), handles, AS_OF)["imported"] == 1
    assert import_manifest(root, manifest([rows[0]]), handles, AS_OF)["unchanged"] == 1
    with database(root, readonly=True) as db:
        assert get_state(db, "score_run") is None
        assert not records(db, "scores")
        assert records(db, "posts")[0]["metrics"]["likes"] == 120
    with pytest.raises(ValueError, match="separate research directory"):
        import_manifest(root, manifest([changed], "authorized_import"), handles, AS_OF)


def test_creator_cohorts_and_matched_controls(tmp_path, manifest):
    root = tmp_path / "out"
    rows = [post(i, value) for i, value in enumerate([90, 100, 100, 110, 300, 550], 1)]
    rows += [
        post(7, 10_000, metrics={"likes": 10_000, "comments": 2}),
        post(8, 1_000, published_at="2026-11-10T12:00:00Z"),
        post(9, None),
        post(10, 9999, data_source="another scope"),
    ]
    rows += [post(i, 0, handle="ramit") for i in range(11, 16)]
    import_manifest(root, manifest(rows), {"moneywithkatie", "ramit"}, AS_OF)
    with database(root, readonly=True) as db:
        result = {row["post_id"]: row for row in rank_posts(records(db, "posts"), AS_OF, 5)}
    assert result["6"]["classification"] == "Major outlier"
    assert result["6"]["median_engagement"] == 105
    assert result["5"]["classification"] == "Strong performer"
    assert result["6"]["selection"] == "winner"
    match = result[result["6"]["matched_post_id"]]
    assert match["selection"] == "ordinary" and match["matched_post_id"] == "6"
    assert result["5"]["matched_post_id"] != match["post_id"]
    for i in ("7", "8", "10"):
        assert result[i]["flags"] == ["insufficient_sample"]
        assert result[i]["cos"] is None
    assert result["9"]["flags"] == ["no_observable_metrics"]
    assert result["11"]["flags"] == ["zero_median"]


@pytest.mark.parametrize(
    ("cos", "label"),
    [
        ("0.99", "Underperformer"),
        ("1", "Baseline"),
        ("1.999", "Baseline"),
        ("2", "Strong performer"),
        ("3", "Outlier"),
        ("5", "Major outlier"),
        ("10", "Extreme outlier"),
    ],
)
def test_classification_boundaries(cos, label):
    assert classification(Fraction(cos)) == label


def test_winner_cap_and_age_matching(tmp_path, manifest):
    root = tmp_path / "out"
    rows = [post(i, 100, published_at="2026-09-30T12:00:00Z") for i in range(1, 9)] + [
        post(i, 100 * i, published_at="2026-09-03T12:00:00Z") for i in range(9, 15)
    ]
    import_manifest(root, manifest(rows), {"moneywithkatie"}, AS_OF)
    with database(root, readonly=True) as db:
        ranked = rank_posts(records(db, "posts"), AS_OF, 5)
    winners = [row for row in ranked if row["selection"] == "winner"]
    assert [row["post_id"] for row in winners] == ["14", "13", "12", "11", "10"]
    assert all(row["flags"] == ["no_matched_ordinary"] for row in winners)
    assert not any(row["selection"] == "ordinary" for row in ranked)


def test_combines_all_available_metrics_and_rejects_conflicting_snapshots(tmp_path, manifest):
    root = tmp_path / "out"
    item = post(1, 10, metrics={"likes": 10, "comments": 2, "shares": 3, "saves": 0, "reposts": 5})
    assert import_manifest(root, manifest([item]), {"moneywithkatie"}, AS_OF)["imported"] == 1
    changed = {**item, "caption": "Different caption at the same snapshot timestamp"}
    result = import_manifest(root, manifest([changed]), {"moneywithkatie"}, AS_OF)
    assert "Conflicting observations" in result["errors"][0]["error"]
    with database(root, readonly=True) as db:
        (record,) = records(db, "posts")
    assert record["observable_engagement"] == 20
    assert record["engagement_scope"] == "total"
