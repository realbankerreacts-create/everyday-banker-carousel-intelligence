# Everyday Banker carousel intelligence

The research CLI imports authorized Instagram carousel snapshots, ranks comparable
posts, and studies selected outliers against ordinary performers. SQLite stores
posts, current scores, analysis results and the AI request ledger. The original
organizer command and its file-based workflow remain available.

## Installation and commands

Use Python 3.11 or newer. From the repository root, activate the project virtual
environment and install with `python -m pip install -e '.[dev]'`. The research
CLI uses the repository's editable [account configuration](../config/research-accounts.json).
Each account includes the handle and the official verification source. Use
`--accounts path/to/accounts.json` with `import` for another file.

```sh
carousel-intelligence import /path/to/manifest.json --dry-run
carousel-intelligence import /path/to/manifest.json
carousel-intelligence score --dry-run
carousel-intelligence score
carousel-intelligence analyze --dry-run
carousel-intelligence export
```

All stages print a structured JSON summary. Import completes valid rows and
returns a nonzero exit status when it encounters invalid rows. Correct the
reported row numbers and rerun. Import, scoring, export and dry runs can run
with no Gemini API key. Use global `--root results/my-research` before the
subcommand to choose an isolated SQLite database, image library and export root.
Use `--as-of YYYY-MM-DD` on import and score to choose the UTC research cutoff.

### Authorized collection

The research path accepts a versioned local manifest and actual slide files
from a creator-provided export, Meta API access with the required permissions,
or another provider whose terms authorize this research and media use. The
legacy organizer has a separate Instaloader path and is outside this research
workflow. This MVP uses the import adapter for collection.

All five handles were checked against the sources in the account configuration.
The development environment had no authorized Instagram access token or export
for Money with Katie or the remaining accounts. Official profiles establish
account identity. Media files, timestamps, captions and metrics require an
authorized export or API access. Meta's Business Discovery and media endpoints
have account and permission requirements. A provider must supply the original
ordered carousel children and may omit unavailable metrics. [Meta media reference](https://developers.facebook.com/docs/instagram-platform/reference/instagram-media/v21.0/)

Place the manifest beside its media directory. Example structure with placeholder
values is below. Supply the observed UTC timestamps, source scope and stable IDs.

```json
{
  "schema_version": 1,
  "provenance": "authorized_import",
  "posts": [
    {
      "media_type": "CAROUSEL_ALBUM",
      "creator_handle": "moneywithkatie",
      "post_id": "example_post_id",
      "published_at": "2026-11-20T14:00:00Z",
      "collected_at": "2026-11-30T14:00:00Z",
      "post_url": "https://www.instagram.com/p/EXAMPLE/",
      "caption": "Replace with the exact authorized caption",
      "data_source": "provider name and metric scope",
      "slides": [
        {"media_type": "IMAGE", "path": "slides/01.jpg"},
        {"media_type": "IMAGE", "path": "slides/02.jpg"}
      ],
      "metrics": {"likes": null, "comments": null, "shares": null, "saves": null, "reposts": null}
    }
  ]
}
```

- Keep post IDs stable across reimports and use the canonical Instagram permalink.
  Fields from different vendors need a shared identifier mapping before import.
- Use `null` or omit unavailable metrics. Record zero only when observed. Give
  datasets with different metric definitions distinct source labels. Use a null
  caption when the source does not expose it.
- Include every available qualifying carousel in the research window, including
  ordinary performers. A source filtered to popular posts biases the baseline.
- Standalone photos, videos, Reels and posts outside the account list or window
  are excluded. Mixed-media carousels are reported as invalid because the MVP
  requires the complete ordered image sequence. JPEG, PNG and WebP are accepted
  up to 20 MB per slide. Original bytes and SHA-256 hashes are preserved.
- `authorized_import` records the operator's source declaration. `test_fixture`
  is for synthetic data and requires a separate root. Provenance is carried into
  every export. There were no live collection or Gemini calls during validation.

### COS and matched comparisons

The research window covers publication dates from the UTC cutoff minus 90 days
through the cutoff. The database retains the latest collected snapshot of each
post. A historical cutoff filters these snapshots. It does not reconstruct
engagement from older snapshots.

Post age is measured at collection time. Cohorts use the same creator,
source scope, exact set of available metrics and age band. Age bands in days
are `[2,7)`, `[7,14)`, `[14,30)`, `[30,60)` and `[60,91)`. Younger
posts remain flagged until comparable observations are available. A post's
COS divides its observed engagement by the median of the full comparable
cohort. Fewer than five observations by default, no engagement coverage or a
zero median prevents scoring. Set `--min-sample` to at least three only if
the intended comparison warrants it. Scores based on partial metric coverage
describe observable engagement.

COS boundaries are 1×, 2×, 3×, 5× and 10×. They distinguish underperformer,
baseline, strong performer, outlier, major outlier and extreme outlier. The
engine selects up to five winners per creator in descending COS order, with a
2× floor. Each winner seeks a distinct control in the same cohort with COS
from 0.5× to below 2×. The age gap is capped at 20% of the winner's age, with
a minimum tolerance of two days and a maximum of seven. Ties favor scores
near 1× and then stable IDs. Winners without a control remain visible.

Comparisons use only analyzed matched pairs where both observations for a
characteristic are known. The report computes rates within each creator and then
averages those rates equally. It carries the two sample sizes, the number of
creators, percentage-point difference, relative prevalence and source evidence.
Candidates require a positive overall difference and improvement within at
least two creators. Undefined relative prevalence is null. The associations
are exploratory and may reflect content, timing, audience, paid exposure or
other confounders.

### Gemini and cost control

Google lists [Gemini 3.8 Flash](https://aistudio.google.com/docs/models/gemini-3.8-flash)
as stable with image input and structured output. The checked-in default and
migration alias for the old 1.5 Flash sample use that model. A networked
analysis run still requires project-specific Gemini access.

Set `GEMINI_API_KEY` in the environment or in a locally ignored `.env` file
(`analyze --env-file …` accepts an alternate path). Direct generation is
disabled by the default zero budget. Only supply a positive budget after
approving the potential cost and the transfer of research media to Google.

```sh
carousel-intelligence analyze --budget-usd 5 --limit 2
carousel-intelligence export
```

The budget is a cumulative local estimate per database. The engine reserves up
to USD 2.621440 per attempt using the whole model context and rounded-up
published standard token rates. It reconciles an accepted analysis against the
provider's usage metadata when available. Failed and interrupted attempts keep
their reservations to account for ambiguous billing. The engine also limits
generation requests per invocation. Provider billing controls cover project-wide
spend, pricing changes, other clients and taxes. Budgeted generation currently
supports the default model at standard Developer API rates. [Google model pricing](https://aistudio.google.com/docs/models/gemini-3.8-flash#pricing)

Gemini sees only the selected images in order and caption context. It is not
given engagement scores, creator handles or control labels. Captions and slide
copy are treated as untrusted data and no tools are enabled. An observation
that cannot be made reliably is `unknown`. The structured result must match
the taxonomy and supply one transcription per slide. The research request
uses inline media up to an encoded payload ceiling of 18 MB. Oversized or
invalid carousels are reported in the stage summary and can still be ranked.

### Storage, restart and exports

The root contains `intelligence.sqlite3` and
`images/<creator>/<post-id>/<position>-<digest>.<ext>`. Use the image index
to resolve paths in source order. Import writes images atomically before
committing post records. On restart, identical and older records are skipped.
A newer valid snapshot invalidates the current score run. Rerun score before
analyzing or exporting. Completed analyses are keyed by ordered image hashes,
caption, model and taxonomy version. A scoring refresh can reuse those analyses.
A generation interrupted before its result is saved can be retried once its
15-minute claim expires and the budget allows another attempt.

Exports publish a new immutable, versioned directory when contents change.
`manifest.json` records provenance, analyzed pair coverage and the image root.
The leaderboard, post and image indexes, slide text, Creative DNA, comparative
report, hook library, content frameworks, design recommendations and slide
architecture are available as CSV, JSON and Markdown. The master specification
and reusable generation prompt are available as JSON and Markdown. A score-only
export has a status and empty creative datasets until comparative evidence is
available.

For ChatGPT Work, provide the master specification, generation prompt and
relevant research libraries. Keep the comparative report and leaderboard for
source checks. The master includes the required square canvas, palette, type,
positioning, taglines, CTA and interchangeable slide modules. Supported slide
counts and sequencing candidates come from the comparison when available.

Back up the database and image library together after closing writers. Keep
`results/`, session files, source manifests, images and secrets out of Git.
A custom runtime directory outside `results/` needs its own ignore rule or a
location outside the checkout.

### Local validation

```sh
python -m pytest
python -m pip check
ruff check src/instagram_organizer/research tests/research
```

The automated tests use local synthetic media and a fake Gemini endpoint.
Fixture recommendations demonstrate the export machinery and carry synthetic
provenance. They provide no evidence about the creators or their audiences.
