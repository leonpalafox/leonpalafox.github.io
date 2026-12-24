# NFL poll of polls

A reproducible, statistically explicit consensus NFL power ranking built from
multiple public weekly rankings. Pure Python standard library — no `numpy`,
`pandas`, or `requests` — so a fresh clone can re-run any archived week on any
machine with Python 3.10+.

The published write-up lives in the blog:
`src/content/blog/nfl-power-rankings-poll-of-polls.md`.

## Gotcha: the post body styles the widget

The blog widget is embedded in a post, so it renders inside `.prose-post`
(`src/styles/global.css`). Those article styles are unscoped and apply to
everything nested in the post, including the widget's internals. Two of them
caused visible defects that took a while to trace:

*   `prose-post img` draws a `1px` frame and `margin-block: 1.8em` around every
    image. It framed each logo `<img>` inside its circular badge, which read as
    a stray square outline on every team.
*   `prose-post th/td` draw full cell borders and a tinted header, and
    `prose-post table` adds margins — turning the widget's deliberately minimal
    table into a boxed grid.

The post's `<style>` block therefore opens with an explicit reset for `img`,
`table`, `th` and `td` inside `.pop-root`, and the widget styles paint from
there. Anything else added to the widget should assume the prose styles are in
play and reset what it does not want.

## Quick start

```bash
cd analysis/nfl-power-rankings

python3 -m unittest discover -s tests     # no network needed
python3 run.py --validate                 # fetch, parse, validate; write nothing
python3 run.py                            # full run, writes site data too
python3 run.py --offline                  # re-analyse from the HTML cache
python3 run.py --from-dir /path/to/html   # parse local fixtures instead of HTTP
```

There are no dependencies to install. `run.py` is the only entry point you
need.

## What a run produces

| Path | Contents |
|------|----------|
| `out/report.md` | Human-readable audit trail: consensus table, every ballot, the agreement matrix, variance components, source diagnostics, contested teams |
| `out/consensus.json` | The full machine-readable payload (same numbers, plus per-team source detail) |
| `out/ballots.json` | Raw per-source ballots — the input, archived next to the output |
| `out/matchups.csv` | One row per game for the week: projected margin, win probability, pick, closing line, with score columns left empty for grading |
| `out/site-data.json` | Compact bundle for the blog widget |
| `src/data/nfl-power-rankings-<season>-wk<NN>.json` | Week-stamped copy consumed by the Astro post |
| `src/data/nfl-power-rankings-latest.json` | Same bundle, stable filename |
| `public/images/nfl/<abbr>.svg` | The 32 club marks used by the widget (see below) |
| `cache/<season>-wk<NN>/<source>.html` | Raw HTML per source, so a run can be replayed offline |

### Club marks

The widget renders one logo per team from `public/images/nfl/`. Those files are
committed static assets, not fetched during a run or a site build, because the
marks change roughly once a decade and a build that depends on a third-party
CDN can fail for reasons unrelated to this article. Refresh the set on demand:

```bash
python3 tools/fetch_logos.py          # fetch anything missing
python3 tools/fetch_logos.py --force  # re-download all 32
```

Logos come from the NFL's own image CDN as vector marks and are used for
identification only. If an asset is ever missing the widget hides the broken
image and falls back to a text-only row.

The downloaded marks all claim a 500x500 canvas but use between 72% and 96% of
it, so sizing them with one CSS value would leave some touching the rim of the
circular badge and others floating in the middle. `tools/normalize_logos.py`
rewrites each `viewBox` to that mark's ink bounds plus a 4% margin, which leaves
the artwork untouched and makes every mark fill the same fraction of its canvas:

```bash
# 1. render each SVG to a 500x500 PNG (any headless browser, one file per mark)
# 2. measure the renders and rewrite the viewBoxes
python3 tools/normalize_logos.py --png-dir /tmp/ink --check   # report only
python3 tools/normalize_logos.py --png-dir /tmp/ink
```

It measures ink from **rendered pixels**, not from path data: cubic Bezier
control points sit outside the curves they steer, so a geometry-based bounding
box is far too large, and these files use implicit command repetition besides.
It also removes the full-canvas background plate that eleven of the marks carry
(`<path d="M0 0h500v500H0z"/>`), which paints nothing useful on the widget's own
disc.

Two rules matter, and both were learned from visible artifacts on the published
page:

*   **The frame must not hug the artwork.** If ink reaches the image edge the
    browser anti-aliases that boundary, and white parts of a mark then show a
    square seam against the badge behind them. Each mark is framed in a square
    at least as large as the original 500-unit canvas, so the ink stays interior.
*   **The badge must not stack circular treatments.** A radial gradient plus an
    inset ring plus multiple halos each draw a circle in the same few pixels and
    dither into visible concentric rings at 30px. The widget uses a flat white
    disc, one hairline ring and one halo.

Only re-run the tool if the marks are replaced.

## Pipeline shape

```
sources.json ──▶ fetch ──▶ sources.extract ──▶ validate ──▶ stats.consensus ──▶ report
   registry      cache      per-outlet parser     gate       standardise,        md + json
                                                             shrink, bootstrap
```

- `pollofpolls/teams.py` — canonical club identity; resolves "49ers",
  "L.A. Rams", "Jags", "SEA" to one key and rejects prose.
- `pollofpolls/fetch.py` — per-source HTTP with an on-disk cache, retries, and
  an explicit offline mode.
- `pollofpolls/sources.py` — one parser per outlet. All ordinal: every parser
  reads the rank the publication printed and never document position.
- `pollofpolls/validate.py` — hard gate: 32 distinct clubs, ranks a permutation
  of 1..32, at least 5 complete ballots, no two identical ballots.
- `pollofpolls/stats.py` — standardisation, jackknife uncertainty,
  empirical-Bayes shrinkage, bootstrap rank intervals. See `METHODOLOGY.md`.
- `pollofpolls/report.py` — Markdown audit trail and the site data bundle.

## Head to head

The blog's win probabilities come from the consensus score plus three fitted
constants (`model.json`):

```
margin = k * (score_home - score_away) + H        k = 4.59, H = 2.56
P(home wins) = Phi(margin / sigma)                sigma = 13.16
```

Refit them from completed seasons at any time:

```bash
python3 tools/calibrate.py                    # download nflverse and fit every season
python3 tools/calibrate.py --season 2025     # inspect one season
python3 tools/calibrate.py --csv games.csv --write   # offline, refresh model.json
```

`calibrate.py` fits `k` and `H` by least squares on realised margins (leave-one-out
ratings) and takes `sigma` from the residual spread. It deliberately does **not**
tune the constants by minimising log-loss: only the ratios `k/sigma` and
`H/sigma` affect the win/loss likelihood, so that objective has a flat ridge and
returns an arbitrary scale. `METHODOLOGY.md` §9.1 shows the two grids that
produced identical log-loss with `k` of 5.7 and 8.25 respectively.

The week's schedule comes from the nflverse games CSV (`pollofpolls/games.py`),
which also carries closing spreads used only as a benchmark. There is a
documented fallback parser for nfl.com's score strip if the CSV is unavailable.

## What the reader-facing bundle contains

`build_site_bundle` in `pollofpolls/report.py` emits everything the post needs,
so the page stays static and no Python runs at build time:

- **`teams`** — consensus scores, intervals, bootstrap rank ranges, and every
  source's ballot per team. Each entry carries `conference` and `division`,
  which is what the widget's AFC / NFC filters and division grouping read.
- **`sources`** — outlet, analyst, URL and agreement metrics.
- **`agreement`** — the pairwise Spearman matrix.
- **`headToHead`** — the week's schedule, the model constants, and a priced
  record per game (`expectedMargin`, `homeWinProbability`, `pick`,
  `marketSpread`).

The post renders two widgets from it. The consensus table has a collapsed
table of contents above it and filter chips for conference, playoff picture and
contested teams. A conference filter regroups the rows by division; a filter
that regroups renumbers rows within their group and keeps the league-wide rank
in a separate `Panel` column, so the consensus anchor is never lost. The
head-to-head widget lists the week's slate and lets a reader build any matchup.

### The playoff filter

The filter applies **NFL seeding rules**, not a flat cut of the top seven per
conference. Those differ, and the difference is the whole point:

- seeds **1-4** go to the four division winners, ordered among themselves by
  consensus. A weak division winner is therefore seeded ahead of better-rated
  wild cards.
- seeds **5-7** are the best remaining teams regardless of division.

A flat top seven cannot express either property. It would seed a division
winner behind a wild card from the same conference, and it would let a single
division claim more teams than the bracket allows. Under real seeding a division
can supply at most four teams, because its winner is always seeded first and so
can never occupy a wild-card slot.

For 2026 Week 2 the two rules disagree visibly: **Tampa Bay (Chicago's rival in
the NFC South, rated #21 overall) is the 4th seed**, which pushes San Francisco
(#4), the Rams (#6) and Detroit (#14) down to seeds 5, 6 and 7, and leaves
Minnesota (#15) out entirely.

Display choices that follow from the rule:

- rows are grouped by conference and ordered **by seed**, as a bracket is read,
  not by consensus rating
- the `#` column shows the seed for the seven qualifiers and the conference
  standing for the two bubble teams
- a `Field` column marks `DIV · IN`, `IN` or `OUT` from the same computation
  that selected the rows, so the badge cannot disagree with which rows are shown

Ties inside a division or conference are broken by consensus rank alone. Real
tiebreakers (head-to-head, division record, common games) are not modelled.

### Clinched and eliminated (the Playoffs column)

The `Playoffs` column in the main consensus table is the league's own declaration,
not a model output. It is read from `playoff-status.json` (hand-maintained;
guarded by `season` and `week` so a stale file cannot label a later week) and
merged into each team as `playoffStatus: "clinched" | "eliminated"`, plus
`clinchedDivision` for the clinched. Teams without a status are still in
contention.

Two league sources are needed because they answer different halves of the
question:

- the weekly **playoff scenarios** page on `media.nfl.com` lists the `CLINCHED`
  teams (`https://media.nfl.com/football-information/2026/playoff-scenarios/week-16-playoff-scenarios`)
- the NFL's **elimination roundup** on `nfl.com/news` names the teams knocked out

Check that the two agree with arithmetic: after Week 15 of 2026 they did — 4
clinched, 14 eliminated, 18 in contention for 14 spots, 32 teams in total. The
elimination list is the easier one to under-count: Sporting News's tracker
omitted Tampa Bay from its list but named it in the prose.

`run.py` prints `playoff status: N clinched, M eliminated (as of DATE)` when the
merge runs. A week mismatch is reported and the merge is skipped.

### The rest-of-season simulation (`seasonsim.py`)

`playoffs.simulate` answers the counterfactual "if the season ended today".
`seasonsim.simulate_season` plays the remaining regular-season games first and
then plays the bracket:

- remaining games (weeks N..18, unplayed rows from the nflverse feed) are
  independent draws from the same blended-strength model plus home field
- the simulated final records seed each conference: four division winners, then
  three wild cards; ties broken by blended strength
- the league's own statuses are hard constraints: a clinched division winner
  stays its division winner however the last weeks go, and an eliminated team
  is never seeded

The bundle field `seasonSim` carries, per team, `pPlayoffs`, `pDivision`,
`pBye`, `pDivisional`, `pConference`, `pSuperBowl`, `pChampion`, a seed
distribution and the most likely matchups per round. The post's "If the season
plays out" section renders it.

Caveats, stated on the page: the NFL's head-to-head tiebreaker chain is not
modelled (record, then blended strength) and strengths are held at the week's
values (no injuries, no rest). `--season-sims` sets the run count (default
20,000).

### The drawn bracket (`playoffs.projected_bracket`)

`playoff_sim["projectedBracket"]` feeds the March-Madness-style SVG in the
"Path to the Super Bowl" section. It is the same seeds, strengths and prices
with the **favourite advancing in every game**:

- the four wild-card games per conference use the exact prices from
  `sim["wildCard"]`; later rounds recompute the same normal margin
- the wild-card slots are returned in **tree order** because the NFL reseeds:
  slot 0 is the bye, slot 1 the game whose winner it meets (the lowest surviving
  seed), slots 2-3 feed the other divisional game
- `pHome`/`pAway` are the model's win probabilities; `winner` is the side at or
  above 0.5

The SVG (`viewBox 0 0 700 430`, drawn by inline JS from the bundle) lays the
AFC down the left and the NFC down the right, with the Super Bowl and projected
champion in the middle. It scales to the column (`min-width: 600px`) and
scrolls on narrow screens.

## Adding or changing sources

`SOURCES.md` is the operating manual: the full inventory, per-source structure
and failure modes, a weekly replication checklist, the excluded-source list,
and the exact steps for adding a tenth source.

## Determinism

Every random draw is seeded from the registry week (`seed=20260917` in
`run.py`). Two runs over the same cached HTML produce byte-identical
`consensus.json`, apart from the `generated` timestamp. Each cached page's
SHA-256 prefix is recorded in `consensus.json` so a reader can confirm which
bytes produced the published numbers.

## Hazard: never regenerate a past week

**Archived bundles must be restored from git, never re-run.** Two of the nine
sources are *rolling hubs* that always serve the current week in place:

- CBS Sports — `https://www.cbssports.com/nfl/powerrankings/`
- Sharp Football — `https://www.sharpfootballanalysis.com/analysis/nfl-power-rankings/`

They have no per-week URL, which is exactly why they are convenient, and exactly
why they cannot be reused later. Point `sources.json` at an old `week`, run the
pipeline, and those two fetch *today's* ballot while the other seven (which do
have per-week URLs) fetch the historical one. The archived edition is then a
mixture that never existed.

The freshness gate does not rescue you. It rejects a page whose own date falls
outside the requested week's window, so the rolling hub is refused — but refusing
it silently *shrinks the panel* and re-weights everything else. Either outcome
corrupts the archive: mixed weeks in one case, a smaller panel in the other.

This happened on 2026-11-04. Re-running the Week 8 registry while preparing Week 9
changed its consensus from ρ = 0.9428 to ρ = 0.9363 and reshuffled its playoff
seeds. It was caught in `git status` and restored with:

```bash
git checkout -- src/data/nfl-power-rankings-2026-wk08.json
```

Practical guard, after any run:

```bash
git status --porcelain src/data/
```

Only the bundle for the week you intended should appear. If an older one has
changed, restore it before committing. The per-week page cache under
`cache/<season>-wk<NN>/` preserves the original HTML, but only until it expires —
it is not a substitute for the committed bundle.

## Hazard: the page cache is keyed by source id, not by URL

Changing a source's `urls` entry in `sources.json` does **not** invalidate its
cached page. The cache path is `cache/<season>-wk<NN>/<source-id>.html`, so a
re-run happily parses yesterday's copy of a different URL and reports it as
current.

This bit on 2026-11-11: Sports Illustrated was re-pointed from its Spanish edition
back to the English column, the re-run logged `(cache, 576 KB)`, and the bundle
still carried the Spanish page's `datePublished`. The ballot happened to be
identical, so the numbers were unaffected, but the provenance was wrong and only
the publication date exposed it.

When you change a URL for a source, delete that source's cache entry first:

```bash
rm cache/<season>-wk<NN>/<source-id>.html
```

The run log says `(network, …)` when a page was actually fetched and `(cache, …)`
when it was not, so it is visible either way.

## Week-to-week use

1. Update `week` and the discovery-source URLs in `sources.json` (see the
   checklist in `SOURCES.md`).
2. `python3 run.py`
3. Check `git status --porcelain src/data/` — only the new week's bundle should
   have changed. If a past week moved, restore it (see the hazard above).
4. Point the blog post at the new week's bundle and rebuild the site.

The post reads its payload from the week-stamped bundle via
`src/components/PollOfPollsData.astro`, which takes the week as a prop, so each
published edition keeps rendering its own numbers.

## Publication timestamp gate

Blend fitting and evaluation require each saved bundle's timezone-aware
`generated` timestamp to precede kickoff (nflverse `gametime`, US Eastern).
Missing or malformed timing evidence excludes the game. This conservatively
excludes regenerated files with late timestamps, even if an earlier version may
have existed. See [the December 17 audit](AUDIT-2026-12-17.md).

When editions are skipped, pass `--previous` explicitly and label the movement
chart with both actual weeks; never describe that comparison as week-over-week.
