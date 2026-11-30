"""Import carousel snapshots from a locally supplied authorized export."""

import hashlib
import json
import re
import sqlite3
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

from instagram_organizer.research.storage import (
    atomic_bytes,
    database,
    encode,
    get_state,
    set_state,
    transaction,
)

METRICS = ("likes", "comments", "shares", "saves", "reposts")
HANDLE = re.compile(r"[a-z0-9_](?:[a-z0-9_.]{0,28}[a-z0-9_])?")
POST_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
IMAGE_EXTENSIONS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
KINDS = {"authorized_import", "test_fixture"}


def read_accounts(path: Path) -> set[str]:
    document = json.loads(path.read_text(encoding="utf-8"))
    handles = [account["handle"] for account in document["accounts"]]
    if (
        not handles
        or any(not isinstance(handle, str) or not HANDLE.fullmatch(handle) for handle in handles)
        or len(set(handles)) != len(handles)
    ):
        raise ValueError("Account config must contain unique lowercase Instagram handles")
    return set(handles)


def timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Timestamps must include a UTC offset")
    return parsed.astimezone(UTC)


def instagram_url(value: str) -> str:
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or url.netloc.lower() not in {"instagram.com", "www.instagram.com"}
        or not re.fullmatch(r"/p/[A-Za-z0-9_-]+/?", url.path)
    ):
        raise ValueError("Expected an HTTPS Instagram /p/ permalink")
    return f"https://www.instagram.com/{url.path.strip('/')}/"


def image_bytes(directory: Path, relative_path: str) -> tuple[bytes, str, str]:
    source = (directory / relative_path).resolve()
    if Path(relative_path).is_absolute() or not source.is_relative_to(directory):
        raise ValueError("Slide paths must stay within the manifest directory")
    if source.stat().st_size > 20_000_000:
        raise ValueError("Slide exceeds the 20 MB import limit")
    data = source.read_bytes()
    with Image.open(BytesIO(data)) as image:
        extension = IMAGE_EXTENSIONS.get(image.format or "")
        if not extension or getattr(image, "n_frames", 1) != 1:
            raise ValueError("Expected a static JPEG, PNG or WebP slide")
        image.verify()
    with Image.open(BytesIO(data)) as image:
        image.load()
    return data, extension, hashlib.sha256(data).hexdigest()


def normalize(raw: dict, handles: set[str], as_of: date) -> dict | None:
    if raw["media_type"] != "CAROUSEL_ALBUM":
        return None
    creator = raw["creator_handle"].lower().removeprefix("@")
    if creator not in handles:
        return None
    published = timestamp(raw["published_at"])
    collected = timestamp(raw["collected_at"])
    if collected < published or collected.date() > as_of:
        raise ValueError(
            "Collection time must be on or after publication and within the as-of date"
        )
    if not as_of - timedelta(days=90) <= published.date() <= as_of:
        return None
    post_id = raw["post_id"]
    if not isinstance(post_id, str) or not POST_ID.fullmatch(post_id):
        raise ValueError("Post IDs must be stable strings containing letters, digits, _ or -")
    if not isinstance(raw["slides"], list) or not 2 <= len(raw["slides"]) <= 20:
        raise ValueError("Carousel must provide 2 to 20 ordered slides")
    if any(
        not isinstance(slide["path"], str) or slide["media_type"] != "IMAGE"
        for slide in raw["slides"]
    ):
        raise ValueError("Only image-only carousels can supply the full ordered image library")
    metrics = raw["metrics"]
    if not isinstance(metrics, dict) or metrics.keys() - set(METRICS):
        raise ValueError("Invalid engagement metric names")
    if any(
        value is not None and (type(value) is not int or value < 0) for value in metrics.values()
    ):
        raise ValueError("Metrics must be nonnegative integers or null")
    available = [name for name in METRICS if metrics.get(name) is not None]
    source = raw["data_source"]
    caption = raw.get("caption")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("A source label is required for metric comparability")
    if caption is not None and not isinstance(caption, str):
        raise ValueError("Caption must be a string or null")
    return {
        "post_id": post_id,
        "creator_handle": creator,
        "published_at": published.isoformat(),
        "collected_at": collected.isoformat(),
        "post_age_days": (collected - published) / timedelta(days=1),
        "post_url": instagram_url(raw["post_url"]),
        "caption": caption,
        "slide_count": len(raw["slides"]),
        "metrics": {name: metrics.get(name) for name in METRICS},
        "available_metrics": available,
        "data_source": source.strip(),
        "observable_engagement": sum(metrics[name] for name in available) if available else None,
        "engagement_scope": "total" if len(available) == len(METRICS) else "observable",
    }


def import_manifest(
    root: Path,
    manifest: Path,
    handles: set[str],
    as_of: date,
    *,
    dry_run: bool = False,
) -> dict:
    document = json.loads(manifest.read_text(encoding="utf-8"))
    kind = document["provenance"]
    if (
        document["schema_version"] != 1
        or kind not in KINDS
        or not isinstance(document["posts"], list)
    ):
        raise ValueError("Expected a version 1 authorized_import or test_fixture manifest")
    directory = manifest.resolve().parent
    summary = {
        "imported": 0,
        "unchanged": 0,
        "skipped": 0,
        "errors": [],
        "provenance": kind,
        "dry_run": dry_run,
    }
    if dry_run and not (root / "intelligence.sqlite3").exists():
        check_posts(None, root, directory, document["posts"], handles, as_of, summary, dry_run=True)
        return summary
    with database(root, readonly=dry_run) as db, transaction(db, write=not dry_run):
        existing_kind = get_state(db, "provenance")
        if existing_kind and existing_kind != kind:
            raise ValueError(
                "Use a separate research directory for fixtures and authorized imports"
            )
        check_posts(
            db, root, directory, document["posts"], handles, as_of, summary, dry_run=dry_run
        )
        if not dry_run and summary["imported"]:
            set_state(db, "provenance", kind)
            db.execute("DELETE FROM scores")
            db.execute("DELETE FROM state WHERE key = 'score_run'")
    return summary


def check_posts(
    db: sqlite3.Connection | None,
    root: Path,
    directory: Path,
    rows: list,
    handles: set[str],
    as_of: date,
    summary: dict,
    *,
    dry_run: bool,
) -> None:
    accepted = {}
    accepted_urls = {}
    for index, raw in enumerate(rows, 1):
        try:
            record = normalize(raw, handles, as_of)
            if record is None:
                summary["skipped"] += 1
                continue
            post_id = record["post_id"]
            creator = record["creator_handle"]
            assets = {}
            record["slides"] = []
            for position, slide in enumerate(raw["slides"], 1):
                data, extension, digest = image_bytes(directory, slide["path"])
                relative = f"images/{creator}/{post_id}/{position:02d}-{digest}.{extension}"
                assets[relative] = data
                record["slides"].append({"position": position, "path": relative, "sha256": digest})
            url = record["post_url"]
            url_owner = accepted_urls.get(url)
            if url_owner is None and db is not None:
                row = db.execute("SELECT post_id FROM posts WHERE post_url = ?", (url,)).fetchone()
                url_owner = row[0] if row else None
            if url_owner and url_owner != post_id:
                raise ValueError("Permalink already belongs to another post ID")
            previous = accepted.get(post_id)
            if previous is None and db is not None:
                row = db.execute(
                    "SELECT record FROM posts WHERE post_id = ?", (post_id,)
                ).fetchone()
                previous = json.loads(row[0]) if row else None
            if previous:
                if (
                    creator != previous["creator_handle"]
                    or record["post_url"] != previous["post_url"]
                ):
                    raise ValueError("Post ID conflicts with its existing creator or permalink")
                if record["published_at"] != previous["published_at"]:
                    raise ValueError("Post ID conflicts with its existing publication timestamp")
                if timestamp(record["collected_at"]) < timestamp(previous["collected_at"]):
                    summary["unchanged"] += 1
                    continue
                if record["collected_at"] == previous["collected_at"] and record != previous:
                    raise ValueError("Conflicting observations at the same collection timestamp")
            if not dry_run:
                for relative, data in assets.items():
                    path = root / relative
                    if not path.exists() or path.read_bytes() != data:
                        atomic_bytes(path, data)
            if record == previous:
                summary["unchanged"] += 1
                continue
            if not dry_run:
                db.execute(
                    "INSERT INTO posts VALUES (?, ?, ?) "
                    "ON CONFLICT(post_id) DO UPDATE SET record = excluded.record",
                    (post_id, url, encode(record)),
                )
            accepted[post_id] = record
            accepted_urls[url] = post_id
            summary["imported"] += 1
        except (
            AttributeError,
            Image.DecompressionBombError,
            KeyError,
            OSError,
            TypeError,
            ValueError,
        ) as exc:
            summary["errors"].append({"row": index, "error": str(exc)})
