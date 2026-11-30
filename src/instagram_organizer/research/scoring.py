"""Creator-relative carousel scoring and age-matched control selection."""

from collections import defaultdict
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from statistics import median

from instagram_organizer.research.collection import timestamp
from instagram_organizer.research.storage import (
    database,
    encode,
    get_state,
    records,
    set_state,
    transaction,
)

AGE_BOUNDARIES = (2, 7, 14, 30, 60, 91)
MIN_SAMPLE = 5
MAX_WINNERS = 5


def classification(score: Fraction) -> str:
    for threshold, label in (
        (10, "Extreme outlier"),
        (5, "Major outlier"),
        (3, "Outlier"),
        (2, "Strong performer"),
        (1, "Baseline"),
    ):
        if score >= threshold:
            return label
    return "Underperformer"


def age_band(age: float) -> tuple[int, int] | None:
    return next(
        (
            (start, end)
            for start, end in zip(AGE_BOUNDARIES[:-1], AGE_BOUNDARIES[1:], strict=True)
            if start <= age < end
        ),
        None,
    )


def rank_posts(posts: list[dict], as_of: date, min_sample: int) -> list[dict]:
    if min_sample < 3:
        raise ValueError("Minimum cohort size must be at least 3")
    cohorts = defaultdict(list)
    results = []
    for post in posts:
        if not as_of - timedelta(days=90) <= timestamp(post["published_at"]).date() <= as_of:
            continue
        if timestamp(post["collected_at"]).date() > as_of:
            continue
        age = post["post_age_days"]
        band = age_band(age)
        result = {
            "post_id": post["post_id"],
            "creator_handle": post["creator_handle"],
            "post_url": post["post_url"],
            "post_age_days": age,
            "data_source": post["data_source"],
            "available_metrics": post["available_metrics"],
            "observable_engagement": post["observable_engagement"],
            "engagement_scope": post["engagement_scope"],
            "age_band_days": band,
            "cohort_size": 0,
            "median_engagement": None,
            "cos": None,
            "classification": None,
            "flags": [],
            "selection": None,
            "matched_post_id": None,
        }
        results.append(result)
        if not band:
            result["flags"].append("post_age_outside_comparable_bands")
        if not post["available_metrics"]:
            result["flags"].append("no_observable_metrics")
        if not result["flags"]:
            key = (
                post["creator_handle"],
                post["data_source"],
                tuple(post["available_metrics"]),
                band,
            )
            cohorts[key].append(result)

    winners_by_creator = defaultdict(list)
    for cohort in cohorts.values():
        baseline = median([Fraction(row["observable_engagement"]) for row in cohort])
        for row in cohort:
            row["cohort_size"] = len(cohort)
            row["median_engagement"] = float(baseline)
            if len(cohort) < min_sample:
                row["flags"].append("insufficient_sample")
            if baseline == 0:
                row["flags"].append("zero_median")
            if row["flags"]:
                continue
            score = Fraction(row["observable_engagement"]) / baseline
            row["cos"] = float(score)
            row["classification"] = classification(score)
            if score >= 2:
                winners_by_creator[row["creator_handle"]].append((score, row, cohort))

    for winners in winners_by_creator.values():
        candidates = sorted(winners, key=lambda entry: (-entry[0], entry[1]["post_id"]))
        for _, winner, cohort in candidates[:MAX_WINNERS]:
            winner["selection"] = "winner"
            max_age_gap = min(7, max(2, winner["post_age_days"] * 0.2))
            eligible = (
                row
                for row in cohort
                if row["classification"] in {"Baseline", "Underperformer"}
                and 0.5 <= row["cos"] < 2
                and not row["selection"]
                and abs(row["post_age_days"] - winner["post_age_days"]) <= max_age_gap
            )
            match = min(
                eligible,
                key=lambda row: (
                    abs(row["post_age_days"] - winner["post_age_days"]),
                    abs(row["cos"] - 1),
                    row["post_id"],
                ),
                default=None,
            )
            if match is None:
                winner["flags"].append("no_matched_ordinary")
                continue
            winner["matched_post_id"] = match["post_id"]
            match["matched_post_id"] = winner["post_id"]
            match["selection"] = "ordinary"
    return sorted(results, key=lambda row: (row["cos"] is None, -(row["cos"] or 0), row["post_id"]))


def score_database(root: Path, as_of: date, min_sample: int, *, dry_run: bool = False) -> dict:
    with database(root, readonly=dry_run) as db, transaction(db, write=not dry_run):
        rows = rank_posts(records(db, "posts"), as_of, min_sample)
        summary = {
            "window_days": 90,
            "minimum_cohort_size": min_sample,
            "as_of": as_of.isoformat(),
            "age_boundaries_days": AGE_BOUNDARIES,
            "provenance": get_state(db, "provenance"),
            "scored": sum(row["cos"] is not None for row in rows),
            "posts": len(rows),
            "winners": sum(row["selection"] == "winner" for row in rows),
            "ordinary": sum(row["selection"] == "ordinary" for row in rows),
        }
        if not dry_run:
            db.execute("DELETE FROM scores")
            db.executemany(
                "INSERT INTO scores VALUES (?, ?)",
                ((row["post_id"], encode(row)) for row in rows),
            )
            set_state(db, "score_run", encode(summary))
        return dict(summary, dry_run=dry_run)
