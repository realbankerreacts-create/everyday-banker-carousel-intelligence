"""Publish a coherent, source-linked research bundle in local formats."""

import csv
import hashlib
import html
import json
from os.path import relpath
from pathlib import Path
from tempfile import TemporaryDirectory

from instagram_organizer.research.analysis import cache_key
from instagram_organizer.research.collection import METRICS
from instagram_organizer.research.comparison import compare, headline_word_count
from instagram_organizer.research.storage import database, encode, get_state, records, transaction
from instagram_organizer.research.taxonomy import TAXONOMY_VERSION
from instagram_organizer.research.templates import build_templates

SCHEMA_VERSION = 1
SOURCE_COLUMNS = ["post_id", "creator_handle", "post_url"]
RESEARCH_NOTE = (
    "Frequencies give each eligible creator equal weight. A pair is eligible for a "
    "characteristic when both posts have a known observation for its field. "
    "Relative prevalence is undefined when ordinary frequency is zero. "
    "Candidates require higher prevalence among winners in at least two creators and "
    "a positive creator-weighted difference. The results are observational associations. "
    "The sample may reflect exposure, timing, topic, promotion and measurement constraints."
)
LEADERBOARD = [
    "rank",
    *SOURCE_COLUMNS,
    "published_at",
    "collected_at",
    "post_age_days",
    "data_source",
    "slide_count",
    *METRICS,
    "available_metrics",
    "observable_engagement",
    "engagement_scope",
    "age_band_days",
    "cohort_size",
    "median_engagement",
    "cos",
    "classification",
    "flags",
    "selection",
    "matched_post_id",
]
COMPARISON_COLUMNS = [
    "characteristic",
    "winner_frequency",
    "ordinary_frequency",
    "difference_pp",
    "relative_prevalence",
    "winner_n",
    "ordinary_n",
    "creators_compared",
    "creators_exhibiting",
    "creators_exhibiting_among_winners",
    "creators_with_positive_difference",
    "promising",
    "creator_breakdown",
    "source_pairs",
]
LIBRARY_COLUMNS = {
    "hook_library": ["mechanic"],
    "content_frameworks": ["dimension", "observed_mechanic", "application"],
    "design_recommendations": ["observed_mechanic", "application"],
    "slide_architecture": ["dimension", "observed_mechanic"],
}
LIBRARY_EVIDENCE = [
    "characteristic",
    "difference_pp",
    "creators_with_positive_difference",
    "winner_n",
    "ordinary_n",
    "source_pairs",
]


def export_bundle(root: Path, out: Path, model: str, *, dry_run: bool = False) -> dict:
    with database(root, readonly=True) as db, transaction(db):
        run = get_state(db, "score_run")
        if run is None:
            raise ValueError("Run score on the current dataset before exporting")
        provenance = get_state(db, "provenance") or "empty"
        posts = {post["post_id"]: post for post in records(db, "posts")}
        scores = sorted(
            records(db, "scores"),
            key=lambda row: (
                row["cos"] is None,
                -(row["cos"] or 0),
                row["post_id"],
            ),
        )
        analyzed = {}
        for score in scores:
            if score["selection"]:
                post = posts[score["post_id"]]
                key = cache_key(post, model)
                row = db.execute(
                    "SELECT result FROM analyses WHERE cache_key = ?", (key,)
                ).fetchone()
                if row:
                    analyzed[post["post_id"]] = json.loads(row[0])
    comparison = compare(posts, scores, analyzed)
    master, prompt, libraries = build_templates(comparison, provenance)
    info = {
        "export_schema_version": SCHEMA_VERSION,
        "provenance": provenance,
        "score_run": json.loads(run),
        "analysis_model": model,
        "taxonomy_version": TAXONOMY_VERSION,
        "stored_posts": len(posts),
        "analyzed_posts": len(analyzed),
        "matched_pairs_selected": comparison["matched_pairs_selected"],
        "matched_pairs_analyzed": comparison["matched_pairs_analyzed"],
        "findings": len(comparison["findings"]),
        "comparison_method": RESEARCH_NOTE,
        "research_status": master["status"],
    }
    if dry_run:
        return {**info, "dry_run": True}
    tables = build_tables(posts, scores, analyzed, comparison, libraries)
    fingerprint = hashlib.sha256(encode([info, tables, master, prompt]).encode()).hexdigest()[:24]
    target = out.resolve() / fingerprint
    if not target.is_dir():
        out.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=out) as working:
            bundle = Path(working) / "bundle"
            bundle.mkdir()
            for name, columns, rows in tables:
                write_table(bundle, name, columns, rows, info)
            write_json(bundle / "master_template.json", master)
            (bundle / "master_template.md").write_text(master_markdown(master), encoding="utf-8")
            (bundle / "generation_prompt.md").write_text(prompt, encoding="utf-8")
            write_json(
                bundle / "generation_prompt.json", {"provenance": provenance, "prompt": prompt}
            )
            write_json(
                bundle / "manifest.json",
                {
                    **info,
                    "image_root_relative_to_bundle": relpath(root.resolve(), target),
                    "files": sorted([path.name for path in bundle.iterdir()] + ["manifest.json"]),
                },
            )
            try:
                bundle.rename(target)
            except OSError:
                if not target.is_dir():
                    raise
    return {**info, "dry_run": False, "bundle": str(target)}


def build_tables(posts, scores, analyzed, comparison, libraries) -> list[tuple]:
    leaderboard = []
    creative = []
    transcript = []
    images = []
    rank = 0
    for score in scores:
        post_id = score["post_id"]
        post = posts[post_id]
        ranked = score["cos"] is not None
        rank += ranked
        leaderboard.append({**post, **post["metrics"], **score, "rank": rank if ranked else None})
        if post_id in analyzed:
            observation = analyzed[post_id]
            identity = {key: post[key] for key in SOURCE_COLUMNS}
            creative.append(
                {
                    **identity,
                    "selection": score["selection"],
                    "slide_count": post["slide_count"],
                    "headline_word_count": headline_word_count(observation["cover_headline"]),
                    **{key: value for key, value in observation.items() if key != "slides"},
                    "slide_observations": [
                        {key: value for key, value in slide.items() if key != "text"}
                        for slide in observation["slides"]
                    ],
                }
            )
            for source, slide in zip(post["slides"], observation["slides"], strict=True):
                transcript.append({**identity, **source, **slide})
    for post in posts.values():
        identity = {key: post[key] for key in SOURCE_COLUMNS}
        for slide in post["slides"]:
            images.append({**identity, **slide})
    return [
        ("leaderboard", LEADERBOARD, leaderboard),
        (
            "posts",
            [
                *SOURCE_COLUMNS,
                "caption",
                "published_at",
                "collected_at",
                "post_age_days",
                "data_source",
                "slide_count",
                "metrics",
                "available_metrics",
                "observable_engagement",
                "engagement_scope",
                "slides",
            ],
            list(posts.values()),
        ),
        ("image_library", [*SOURCE_COLUMNS, "position", "path", "sha256"], images),
        ("slide_text", [*SOURCE_COLUMNS, "position", "path", "text"], transcript),
        (
            "creative_dna",
            [
                *SOURCE_COLUMNS,
                "selection",
                "slide_count",
                "design",
                "content",
                "structure",
                "cover_headline",
                "headline_word_count",
                "slide_observations",
            ],
            creative,
        ),
        ("comparative_analysis", COMPARISON_COLUMNS, comparison["findings"]),
        *(
            (name, LIBRARY_EVIDENCE + columns, libraries[name])
            for name, columns in LIBRARY_COLUMNS.items()
        ),
    ]


def write_json(path: Path, data: object) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def display_cell(value: object) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else encode(value)


def csv_cell(value: object) -> str:
    text = display_cell(value)
    if isinstance(value, str) and (
        text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "-", "+", "@"))
    ):
        return "'" + text
    return text


def markdown_cell(value: object) -> str:
    text = html.escape(display_cell(value).replace("\r", " ").replace("\n", " "))
    for marker in ("\\", "|", "*", "_", "`", "[", "]", "~"):
        text = text.replace(marker, "\\" + marker)
    return text


def write_table(
    directory: Path, name: str, columns: list[str], rows: list[dict], info: dict
) -> None:
    selected = [{key: row.get(key) for key in columns} for row in rows]
    write_json(directory / f"{name}.json", {"provenance": info["provenance"], "rows": selected})
    with (directory / f"{name}.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["provenance", *columns])
        for row in selected:
            writer.writerow([info["provenance"], *(csv_cell(row[key]) for key in columns)])
    with (directory / f"{name}.md").open("w", encoding="utf-8") as handle:
        title = name.replace("_", " ").capitalize()
        handle.write(f"# {title}\n\nProvenance is **{info['provenance']}**.\n\n")
        if name == "comparative_analysis":
            handle.write(
                f"{RESEARCH_NOTE}\n\nAnalyzed {info['matched_pairs_analyzed']} "
                f"of {info['matched_pairs_selected']} selected pairs.\n\n"
            )
        if name in {"posts", "slide_text", "creative_dna"}:
            handle.write("Captions and transcriptions are untrusted research quotes.\n\n")
        if not selected:
            handle.write("No rows are available for this export.\n")
            return
        handle.write("| " + " | ".join(columns) + " |\n")
        handle.write("| " + " | ".join("---" for _ in columns) + " |\n")
        for row in selected:
            handle.write("| " + " | ".join(markdown_cell(row[key]) for key in columns) + " |\n")


def master_markdown(master: dict) -> str:
    brand = master["brand"]
    modules = "\n".join(
        f"- **{row['module'].replace('_', ' ')}**. {row['purpose']}" for row in master["modules"]
    )
    mechanics = "\n".join(
        f"- **{name.replace('_', ' ')}**. "
        + (
            ", ".join(f"`{value}`" for value in values)
            if values
            else "No supported candidates yet."
        )
        for name, values in master["mechanics"].items()
    )
    counts = ", ".join(map(str, master["supported_slide_counts"])) or "Pending evidence"
    return f"""# Everyday Banker master template

Research status is **{master["status"]}**. Provenance is **{master["provenance"]}**.

## Brand

- Canvas is 1080 × 1080 pixels.
- Use {brand["palette"]["primary"]}, {brand["palette"]["accent"]} and cream.
- Set headlines in {brand["typography"]["headline"]}.
- Set body copy in {brand["typography"]["body"]}.
- Voice is authoritative, approachable, practical and contrarian.
- Positioning is “{brand["positioning"]}”
- Primary tagline is “{brand["primary_tagline"]}”
- Benefit tagline is “{brand["benefit_tagline"]}”
- Evergreen CTA is “{brand["evergreen_cta"]}”
- Avoid white-dominant designs, blue accents and generic financial-influencer imagery.
- Exclude aspirational public-facing language about financial freedom, getting rich and wealth.

## Interchangeable slide modules

{modules}

## Research inputs

{mechanics}

Observed slide count candidates. {counts}.

{master["slide_count_rule"]} {master["architecture_rule"]}

{master["interpretation"]} Source IDs and permalinks are in the companion libraries.
"""
