"""Rest-of-season simulation: play out the remaining schedule, then the bracket.

``playoffs.simulate`` answers a counterfactual: if the season ended today and the
bracket were seeded from the current blended strength, who wins? This module
answers the question with the clock running. It plays the remaining regular-
season games with the same blended-strength model, seeds each conference from
the simulated final records, and then plays the bracket.

It respects the league's own statuses, passed in from ``playoff-status.json``:

* a team that has clinched its division is its division winner however the
  remaining weeks go;
* a team that is eliminated cannot be seeded, even if a simulated table would
  otherwise let it in.

Tiebreakers are approximated by blended strength (as everywhere else in this
pipeline); the NFL's head-to-head chain is not modelled, and the model assumes
teams keep their present strength through the remaining weeks.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from . import headtohead, playoffs

DEFAULT_SEASON_SIMS = 20_000


def _split_record(record: str) -> tuple[int, int, int]:
    """Return (wins, losses, ties) from a ``W-L`` or ``W-L-T`` string."""
    parts = [int(p) for p in record.split("-") if p != ""]
    if len(parts) == 2:
        return parts[0], parts[1], 0
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    return 0, 0, 0


def _record_string(wins: int, losses: int, ties: int) -> str:
    return f"{wins}-{losses}-{ties}" if ties else f"{wins}-{losses}"


def _pct(wins: int, losses: int, ties: int) -> float:
    played = wins + losses + ties
    return (wins + 0.5 * ties) / played if played else 0.0


@dataclass
class _Seed:
    """Minimal seeding record compatible with ``playoffs.home_win_probability``."""

    team: str
    abbr: str
    seed: int
    record: str
    score: float
    win_pct: float
    division_winner: bool
    strength: float


def simulate_season(
    rows: list[dict],
    remaining_games: list[dict],
    *,
    clinched_divisions: dict[str, str] | None = None,
    eliminated: list[str] | None = None,
    n_sims: int = DEFAULT_SEASON_SIMS,
    seed: int = 20260016,
    weight: float = 0.54,
    sigma: float | None = None,
    record_model: dict | None = None,
    rank_model=headtohead.DEFAULT_MODEL,
) -> dict:
    """Simulate the rest of the regular season and the bracket that follows.

    ``rows`` are the per-team dicts used by the bracket simulator: ``team``,
    ``abbr``, ``conference``, ``division``, ``record`` (entering this week) and
    ``score`` (consensus).  ``remaining_games`` is a list of dicts with ``week``,
    ``home`` and ``away`` abbreviations.  ``clinched_divisions`` maps an
    abbreviation to its division (as in playoff-status.json); ``eliminated`` is
    the set of abbreviations already knocked out.
    """
    if record_model is None:
        record_model = {"k": playoffs.DEFAULT_RECORD_K, "homeField": rank_model.home_field}
    if sigma is None:
        sigma = rank_model.sigma

    clinched = dict(clinched_divisions or {})
    out = set(eliminated or [])

    home_field = weight * rank_model.home_field + (1.0 - weight) * record_model.get(
        "homeField", rank_model.home_field
    )

    strength_by_team = playoffs.strength_table(
        rows, weight=weight, rank_model=rank_model, record_model=record_model
    )
    by_abbr = {row["abbr"]: row for row in rows}
    strengths = {row["abbr"]: strength_by_team[row["team"]] for row in rows}
    by_team = {row["team"]: row for row in rows}

    wins: dict[str, int] = {}
    losses: dict[str, int] = {}
    ties: dict[str, int] = {}
    for row in rows:
        w, l, t = _split_record(row["record"])
        wins[row["abbr"]], losses[row["abbr"]], ties[row["abbr"]] = w, l, t

    # Division -> member abbreviations. Divisions are keyed by conference+name.
    divisions: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        divisions.setdefault((row["conference"], row["division"]), []).append(row["abbr"])

    # The division each clinched team has already won, as a (conf, division) key.
    clinched_div: dict[tuple[str, str], str] = {}
    for abbr in clinched:
        row = by_abbr.get(abbr)
        if row is not None:
            clinched_div[(row["conference"], row["division"])] = abbr

    conferences = sorted({row["conference"] for row in rows})

    # P(home win) for every remaining game is fixed across sims: strengths and
    # home field do not change as the simulated records move.
    game_probs: list[tuple[str, str, float, int]] = []
    for game in remaining_games:
        home, away = game["home"], game["away"]
        if home not in strengths or away not in strengths:
            continue
        margin = strengths[home] - strengths[away] + home_field
        game_probs.append((home, away, headtohead.normal_cdf(margin / sigma), game["week"]))
    game_probs.sort(key=lambda g: (g[3], g[0], g[1]))

    rng = random.Random(seed)

    made = {abbr: 0 for abbr in by_abbr}
    division = {abbr: 0 for abbr in by_abbr}
    bye = {abbr: 0 for abbr in by_abbr}
    seed_counts: dict[str, dict[int, int]] = {abbr: {} for abbr in by_abbr}
    reached = {
        abbr: {"divisional": 0, "conference": 0, "superbowl": 0, "champion": 0}
        for abbr in by_abbr
    }
    matchups: dict[str, dict[tuple[str, str], int]] = {
        "wildCard": {},
        "conference": {},
        "superBowl": {},
    }

    def bump(bucket: str, a: str, b: str) -> None:
        key = tuple(sorted((a, b)))
        matchups[bucket][key] = matchups[bucket].get(key, 0) + 1

    for _ in range(n_sims):
        w = dict(wins)
        l = dict(losses)
        for home, away, p_home, _week in game_probs:
            if rng.random() < p_home:
                w[home] += 1
                l[away] += 1
            else:
                w[away] += 1
                l[home] += 1
        pct = {a: _pct(w[a], l[a], ties[a]) for a in by_abbr}

        # Division winners: the clinched winner if there is one, else the best
        # eligible (non-eliminated) record, ties broken by blended strength.
        div_winners: dict[tuple[str, str], str] = {}
        for key, members in divisions.items():
            if key in clinched_div:
                div_winners[key] = clinched_div[key]
                continue
            eligible = [a for a in members if a not in out]
            div_winners[key] = max(
                eligible, key=lambda a: (pct[a], strengths[a], -ord(a[0]))
            )

        seeds_by_conf: dict[str, list[str]] = {}
        for conf in conferences:
            winners = [div_winners[key] for key in divisions if key[0] == conf]
            winners.sort(key=lambda a: (pct[a], strengths[a]), reverse=True)
            taken = set(winners)
            rest = sorted(
                (a for a in by_abbr
                 if by_abbr[a]["conference"] == conf and a not in taken and a not in out),
                key=lambda a: (pct[a], strengths[a]),
                reverse=True,
            )
            seeds_by_conf[conf] = winners + rest[: playoffs.PLAYOFF_FIELD - len(winners)]

        # Play the bracket for this simulated field.
        champions: dict[str, _Seed] = {}
        for conf in conferences:
            field = seeds_by_conf[conf]
            if len(field) < playoffs.PLAYOFF_FIELD:
                continue
            seeded = [
                _Seed(
                    team=by_abbr[a]["team"], abbr=a, seed=i + 1,
                    record=_record_string(w[a], l[a], ties[a]),
                    score=by_abbr[a]["score"], win_pct=pct[a],
                    division_winner=bool(i < 4), strength=strengths[a],
                )
                for i, a in enumerate(field)
            ]
            for s in seeded:
                made[s.abbr] += 1
                seed_counts[s.abbr][s.seed] = seed_counts[s.abbr].get(s.seed, 0) + 1
                if s.division_winner:
                    division[s.abbr] += 1
            by_seed = {s.seed: s for s in seeded}

            wc_winners = [
                playoffs._play(by_seed[hi], by_seed[lo], rng, neutral=False,
                               home_field=home_field, sigma=sigma)
                for hi, lo in ((2, 7), (3, 6), (4, 5))
            ]
            for i, pair in enumerate(((2, 7), (3, 6), (4, 5))):
                bump("wildCard", by_seed[pair[0]].abbr, by_seed[pair[1]].abbr)
            for winner in wc_winners:
                reached[winner.abbr]["divisional"] += 1
            reached[by_seed[1].abbr]["divisional"] += 1
            bye[by_seed[1].abbr] += 1

            wc_winners.sort(key=lambda t: t.seed)
            bye_game = playoffs._play(by_seed[1], wc_winners[-1], rng, neutral=False,
                                      home_field=home_field, sigma=sigma)
            other_game = playoffs._play(wc_winners[0], wc_winners[1], rng, neutral=False,
                                        home_field=home_field, sigma=sigma)
            for winner in (bye_game, other_game):
                reached[winner.abbr]["conference"] += 1

            finalists = sorted((bye_game, other_game), key=lambda t: t.seed)
            champion = playoffs._play(finalists[0], finalists[1], rng, neutral=False,
                                      home_field=home_field, sigma=sigma)
            bump("conference", finalists[0].abbr, finalists[1].abbr)
            reached[champion.abbr]["superbowl"] += 1
            champions[conf] = champion

        if len(champions) == 2:
            left, right = (champions[c] for c in conferences)
            winner = playoffs._play(left, right, rng, neutral=True,
                                    home_field=home_field, sigma=sigma)
            bump("superBowl", left.abbr, right.abbr)
            reached[winner.abbr]["champion"] += 1

    def prob(n: int) -> float:
        return round(n / n_sims, 5)

    team_rows = []
    for abbr in by_abbr:
        row = by_abbr[abbr]
        counts = seed_counts.get(abbr, {})
        most_likely_seed = max(counts, key=counts.get) if counts else None
        team_rows.append({
            "team": row["team"],
            "abbr": abbr,
            "conference": row["conference"],
            "division": row["division"],
            "record": row["record"],
            "score": round(row["score"], 4),
            "strength": round(strengths[abbr], 3),
            "status": "clinched" if abbr in clinched else ("eliminated" if abbr in out else "alive"),
            "pPlayoffs": prob(made[abbr]),
            "pDivision": prob(division[abbr]),
            "pBye": prob(bye[abbr]),
            "pDivisional": prob(reached[abbr]["divisional"]),
            "pConference": prob(reached[abbr]["conference"]),
            "pSuperBowl": prob(reached[abbr]["superbowl"]),
            "pChampion": prob(reached[abbr]["champion"]),
            "mostLikelySeed": most_likely_seed,
            "pMostLikelySeed": prob(counts.get(most_likely_seed, 0)) if most_likely_seed else 0.0,
            "seedDistribution": {str(k): prob(v) for k, v in sorted(counts.items())},
        })
    team_rows.sort(key=lambda r: (-r["pPlayoffs"], -r["pSuperBowl"], r["abbr"]))

    def matchup_list(bucket: str, limit: int = 10) -> list[dict]:
        items = sorted(matchups[bucket].items(), key=lambda kv: -kv[1])[:limit]
        return [
            {
                "a": by_abbr[k[0]]["abbr"], "b": by_abbr[k[1]]["abbr"],
                "aTeam": by_abbr[k[0]]["team"], "bTeam": by_abbr[k[1]]["team"],
                "probability": prob(v),
            }
            for k, v in items
        ]

    return {
        "nSims": n_sims,
        "seed": seed,
        "weight": weight,
        "weightOnRankings": weight,
        "weightOnRecords": 1.0 - weight,
        "sigma": sigma,
        "homeField": home_field,
        "weeks": sorted({g["week"] for g in remaining_games}),
        "gamesSimulated": len(game_probs),
        "clinched": clinched,
        "eliminated": sorted(out),
        "teams": team_rows,
        "matchups": {
            "wildCard": matchup_list("wildCard", 8),
            "conference": matchup_list("conference", 6),
            "superBowl": matchup_list("superBowl", 8),
        },
    }
