"""Compare matched carousels with equal creator weighting."""

import re
from collections import defaultdict
from statistics import mean

from instagram_organizer.research.taxonomy import SLIDE_FIELDS, TAXONOMY, UNKNOWN


def headline_word_count(headline: str | None) -> int | None:
    return None if headline is None else len(re.findall(r"\b[\w]+(?:['’-][\w]+)*\b", headline))


def characteristics(post: dict, analysis: dict) -> dict[str, set[str]]:
    values = {
        f"{category}.{field}": {value}
        for category in TAXONOMY
        for field, value in analysis[category].items()
        if value != UNKNOWN
    }
    values["structure.slide_count"] = {str(post["slide_count"])}
    length = headline_word_count(analysis["cover_headline"])
    if length is not None:
        band = "0" if not length else "1–5" if length <= 5 else "6–10" if length <= 10 else "11+"
        values["content.headline_words"] = {band}
    for field in SLIDE_FIELDS:
        observed = {slide[field] for slide in analysis["slides"]}
        if UNKNOWN not in observed:
            values[f"structure.slide_{field}"] = observed
    roles = [slide["role"] for slide in analysis["slides"]]
    if UNKNOWN not in roles:
        values["structure.opening_role"] = {roles[0]}
        values["structure.closing_role"] = {roles[-1]}
        values["structure.role_transition"] = {
            f"{first} → {second}" for first, second in zip(roles[:-1], roles[1:], strict=True)
        }
    return values


def compare(posts: dict[str, dict], scores: list[dict], analyses: dict[str, dict]) -> dict:
    by_field = defaultdict(lambda: defaultdict(list))
    expected_pairs = complete_pairs = 0
    for winner in (score for score in scores if score["selection"] == "winner"):
        winning_id = winner["post_id"]
        ordinary_id = winner["matched_post_id"]
        if ordinary_id is None:
            continue
        expected_pairs += 1
        if winning_id not in analyses or ordinary_id not in analyses:
            continue
        complete_pairs += 1
        winning = characteristics(posts[winning_id], analyses[winning_id])
        ordinary = characteristics(posts[ordinary_id], analyses[ordinary_id])
        for field in winning.keys() & ordinary.keys():
            by_field[field][winner["creator_handle"]].append(
                (winning_id, ordinary_id, winning[field], ordinary[field])
            )

    findings = []
    for field, creators in sorted(by_field.items()):
        values = {
            value
            for pairs in creators.values()
            for _, _, winner, ordinary in pairs
            for value in winner | ordinary
        }
        for value in sorted(values):
            findings.append(statistic(field, value, creators, posts))
    findings.sort(
        key=lambda row: (
            -row["creators_with_positive_difference"],
            -row["difference_pp"],
            row["characteristic"],
        )
    )
    return {
        "matched_pairs_selected": expected_pairs,
        "matched_pairs_analyzed": complete_pairs,
        "findings": findings,
    }


def statistic(field: str, value: str, creators: dict, posts: dict) -> dict:
    breakdown = []
    evidence = []
    for creator, pairs in sorted(creators.items()):
        winner_count = ordinary_count = 0
        for win_id, ordinary_id, win_values, ordinary_values in pairs:
            win_present = value in win_values
            ordinary_present = value in ordinary_values
            winner_count += win_present
            ordinary_count += ordinary_present
            evidence.append(
                {
                    "creator_handle": creator,
                    "winner_id": win_id,
                    "winner_url": posts[win_id]["post_url"],
                    "winner_has_characteristic": win_present,
                    "ordinary_id": ordinary_id,
                    "ordinary_url": posts[ordinary_id]["post_url"],
                    "ordinary_has_characteristic": ordinary_present,
                }
            )
        breakdown.append(
            {
                "creator_handle": creator,
                "pairs": len(pairs),
                "winners_present": winner_count,
                "ordinary_present": ordinary_count,
            }
        )
    winning_frequency = mean(row["winners_present"] / row["pairs"] for row in breakdown)
    ordinary_frequency = mean(row["ordinary_present"] / row["pairs"] for row in breakdown)
    lifts = sum(row["winners_present"] > row["ordinary_present"] for row in breakdown)
    difference = (winning_frequency - ordinary_frequency) * 100
    return {
        "characteristic": f"{field}={value}",
        "field": field,
        "value": value,
        "winner_frequency": winning_frequency,
        "ordinary_frequency": ordinary_frequency,
        "difference_pp": difference,
        "relative_prevalence": winning_frequency / ordinary_frequency
        if ordinary_frequency
        else None,
        "creators_exhibiting": sum(
            bool(row["winners_present"] or row["ordinary_present"]) for row in breakdown
        ),
        "creators_exhibiting_among_winners": sum(bool(row["winners_present"]) for row in breakdown),
        "creators_with_positive_difference": lifts,
        "creators_compared": len(creators),
        "winner_n": len(evidence),
        "ordinary_n": len(evidence),
        "promising": lifts >= 2 and difference > 1e-9,
        "creator_breakdown": breakdown,
        "source_pairs": evidence,
    }
