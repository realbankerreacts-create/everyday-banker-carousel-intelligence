"""Budgeted Gemini analysis of previously selected carousels."""

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from google.genai import errors, types

from instagram_organizer.config.settings import DEFAULT_GEMINI_MODEL
from instagram_organizer.infrastructure.ai.transport import create_client, image_part
from instagram_organizer.research.storage import (
    database,
    encode,
    get_state,
    records,
    transaction,
)
from instagram_organizer.research.taxonomy import (
    SYSTEM_INSTRUCTION,
    TAXONOMY_VERSION,
    response_schema,
    validate_response,
)

MAX_OUTPUT_TOKENS = 16_384
MODEL_MAX_OUTPUT_TOKENS = 65_536
# Standard Developer API prices from 2027, rounded up in microdollars per token.
INPUT_MICRO_USD = 2
OUTPUT_MICRO_USD = 8
MAX_INPUT_TOKENS = 1_048_576
MAX_INLINE_BYTES = 18_000_000
LEASE_SECONDS = 900
RESERVATION = MAX_INPUT_TOKENS * INPUT_MICRO_USD + MODEL_MAX_OUTPUT_TOKENS * OUTPUT_MICRO_USD


Analyzer = Callable[[Path, dict], tuple[dict, int | None]]


def cache_key(post: dict, model: str) -> str:
    payload = [
        model,
        TAXONOMY_VERSION,
        SYSTEM_INSTRUCTION,
        post["caption"],
        [slide["sha256"] for slide in post["slides"]],
    ]
    return hashlib.sha256(encode(payload).encode()).hexdigest()


def estimate_actual(usage: object) -> int | None:
    prompt = getattr(usage, "prompt_token_count", None)
    total = getattr(usage, "total_token_count", None)
    if type(total) is not int or type(prompt) is not int or not 0 < prompt <= total:
        return None
    return prompt * INPUT_MICRO_USD + (total - prompt) * OUTPUT_MICRO_USD


class GeminiResearchAnalyzer:
    def __init__(self, key: str, model: str) -> None:
        self.client = create_client(key)
        self.model = model

    def __call__(self, root: Path, post: dict) -> tuple[dict, int | None]:
        prompt = encode({"caption": post["caption"], "slide_count": post["slide_count"]})
        parts = []
        remaining = MAX_INLINE_BYTES - len(prompt.encode()) - 16_384
        for slide in post["slides"]:
            path = root / slide["path"]
            if path.stat().st_size * 4 // 3 > remaining:
                raise ValueError("Carousel exceeds the inline analysis payload limit")
            part = image_part(path)
            raw = part.inline_data.data
            if hashlib.sha256(raw).hexdigest() != slide["sha256"]:
                raise ValueError("Slide contents do not match the research database")
            remaining -= (len(raw) + 2) // 3 * 4 + 256
            if remaining < 0:
                raise ValueError("Carousel exceeds the inline analysis payload limit")
            parts.append(part)
        response = self.client.models.generate_content(
            model=self.model,
            contents=[prompt, *parts],
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION,
                response_mime_type="application/json",
                response_json_schema=response_schema(post["slide_count"]),
                max_output_tokens=MAX_OUTPUT_TOKENS,
                thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
            ),
        )
        return json.loads(response.text or ""), estimate_actual(response.usage_metadata)


def spent(db: sqlite3.Connection) -> int:
    return db.execute("SELECT COALESCE(SUM(reserved_micro_usd), 0) FROM ai_attempts").fetchone()[0]


def get_selection(db: sqlite3.Connection) -> list[dict]:
    if get_state(db, "score_run") is None:
        raise ValueError("Run score on the current dataset before analyzing")
    scores = [row for row in records(db, "scores") if row["selection"]]
    posts = {row["post_id"]: row for row in records(db, "posts")}
    winners = sorted(
        (row for row in scores if row["selection"] == "winner"),
        key=lambda row: (row["matched_post_id"] is None, -row["cos"], row["post_id"]),
    )
    # Schedule a matched control immediately after its winner to preserve usable pairs
    # when the budget ends partway through a run.
    pair_order = []
    for winner in winners:
        pair_order.append(posts[winner["post_id"]])
        if winner["matched_post_id"]:
            pair_order.append(posts[winner["matched_post_id"]])
    return pair_order


def current_selection(db: sqlite3.Connection, post: dict) -> bool:
    row = db.execute(
        "SELECT posts.record, scores.record FROM posts JOIN scores USING (post_id) "
        "WHERE post_id = ?",
        (post["post_id"],),
    ).fetchone()
    return bool(row and json.loads(row[0]) == post and json.loads(row[1])["selection"])


def cache_exists(db: sqlite3.Connection, key: str) -> bool:
    return db.execute("SELECT 1 FROM analyses WHERE cache_key = ?", (key,)).fetchone() is not None


def link_current(db: sqlite3.Connection, post: dict, key: str, model: str) -> None:
    row = db.execute("SELECT record FROM posts WHERE post_id = ?", (post["post_id"],)).fetchone()
    if row and cache_key(json.loads(row[0]), model) == key:
        db.execute(
            "INSERT OR REPLACE INTO analysis_links VALUES (?, ?, ?)", (post["post_id"], key, model)
        )


def claim(db: sqlite3.Connection, key: str, budget: int) -> tuple[str, int | None]:
    now = int(time.time())
    if db.execute(
        "SELECT 1 FROM ai_attempts WHERE cache_key = ? AND status = 'running' AND claimed_at > ?",
        (key, now - LEASE_SECONDS),
    ).fetchone():
        return "in_progress", None
    if spent(db) + RESERVATION > budget:
        return "budget_limited", None
    cursor = db.execute(
        "INSERT INTO ai_attempts (cache_key, reserved_micro_usd, claimed_at, status) "
        "VALUES (?, ?, ?, 'running')",
        (key, RESERVATION, now),
    )
    return "claimed", cursor.lastrowid


def analyze_database(
    root: Path,
    model: str,
    budget_usd: Decimal,
    limit: int,
    *,
    analyzer_factory: Callable[[], Analyzer] | None = None,
    dry_run: bool = False,
) -> dict:
    if not budget_usd.is_finite() or budget_usd < 0 or limit < 0:
        raise ValueError("AI budget and request limit must be finite and nonnegative")
    # The budget is rounded down to whole microdollars.
    budget = int(budget_usd * 1_000_000)
    reservation_usd = str(Decimal(RESERVATION) / 1_000_000)
    summary = {
        "completed": 0,
        "cache_hits": 0,
        "pending": 0,
        "budget_limited": 0,
        "in_progress": 0,
        "selection_changed": 0,
        "errors": [],
        "dry_run": dry_run,
        "per_attempt_reservation_usd": reservation_usd,
    }
    with database(root, readonly=dry_run) as db:
        with transaction(db):
            selection = get_selection(db)
            if dry_run:
                keys = {cache_key(post, model) for post in selection}
                summary["cache_hits"] = sum(
                    cache_exists(db, cache_key(post, model)) for post in selection
                )
                summary["pending"] = sum(not cache_exists(db, key) for key in keys)
                return dict(summary, selected=len(selection), accounted_micro_usd=spent(db))
        attempts = 0
        analyzer = None
        for post in selection:
            key = cache_key(post, model)
            with transaction(db, write=True):
                if not current_selection(db, post):
                    summary["selection_changed"] += 1
                    continue
                if cache_exists(db, key):
                    link_current(db, post, key, model)
                    summary["cache_hits"] += 1
                    continue
                if attempts >= limit or spent(db) + RESERVATION > budget:
                    summary["budget_limited"] += 1
                    continue
                if model != DEFAULT_GEMINI_MODEL:
                    raise ValueError(f"Budgeted analysis currently supports {DEFAULT_GEMINI_MODEL}")
                if analyzer is None:
                    if analyzer_factory is None:
                        raise ValueError("Set GEMINI_API_KEY for uncached analysis")
                    analyzer = analyzer_factory()
                status, attempt_id = claim(db, key, budget)
                if attempt_id is None:
                    summary[status] += 1
                    continue
            attempts += 1
            try:
                result, usage = analyzer(root, post)
                validated = validate_response(result, post["slide_count"])
            except Exception as exc:
                with transaction(db, write=True):
                    db.execute(
                        "UPDATE ai_attempts SET status = 'failed' WHERE id = ?", (attempt_id,)
                    )
                error = {"post_id": post["post_id"], "error": type(exc).__name__}
                if isinstance(exc, errors.APIError):
                    error["provider_status"] = exc.code
                summary["errors"].append(error)
                if isinstance(exc, errors.APIError) and exc.code in {401, 403, 404, 429, 500, 503}:
                    break
                continue
            with transaction(db, write=True):
                db.execute("INSERT OR IGNORE INTO analyses VALUES (?, ?)", (key, encode(validated)))
                db.execute(
                    "UPDATE ai_attempts SET status = 'complete', reserved_micro_usd = ? "
                    "WHERE id = ?",
                    (usage if usage is not None else RESERVATION, attempt_id),
                )
                link_current(db, post, key, model)
            summary["completed"] += 1
        return dict(summary, selected=len(selection), accounted_micro_usd=spent(db))
