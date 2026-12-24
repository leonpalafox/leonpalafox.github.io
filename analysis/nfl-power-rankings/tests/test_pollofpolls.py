#!/usr/bin/env python3
"""Self-contained tests for the poll-of-polls pipeline.

Run with ``python3 -m unittest discover -s tests -v`` (or ``python3 tests/test_pollofpolls.py``).
No third-party packages, no network, no fixtures on disk: every HTML sample is
inlined so a broken parser fails here rather than in a published chart.
"""

from __future__ import annotations

import json
import math
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from pollofpolls import playoffs, sources, stats, teams, validate, weighted  # noqa: E402


class TestTeamResolution(unittest.TestCase):
    def test_full_names(self):
        self.assertEqual(teams.normalize("Seattle Seahawks"), "Seattle Seahawks")
        self.assertEqual(teams.normalize("seattle seahawks"), "Seattle Seahawks")

    def test_nicknames_and_abbreviations(self):
        self.assertEqual(teams.normalize("49ers"), "San Francisco 49ers")
        self.assertEqual(teams.normalize("SF"), "San Francisco 49ers")
        self.assertEqual(teams.normalize("L.A. Rams"), "Los Angeles Rams")
        self.assertEqual(teams.normalize("Jags"), "Jacksonville Jaguars")

    def test_noise_is_rejected(self):
        self.assertIsNone(teams.normalize("Caret Up"))
        self.assertIsNone(teams.normalize("Rank increased by"))
        self.assertIsNone(teams.normalize(""))

    def test_plural_city_collisions_stay_distinct(self):
        self.assertEqual(teams.normalize("New York Jets"), "New York Jets")
        self.assertEqual(teams.normalize("New York Giants"), "New York Giants")


class TestDistributionMath(unittest.TestCase):
    def test_uniform_rank_moments(self):
        # 1..32: mean 16.5, sd sqrt((32^2-1)/12)
        self.assertAlmostEqual(stats.uniform_rank_mean(32), 16.5)
        self.assertAlmostEqual(stats.uniform_rank_sd(32), math.sqrt((32**2 - 1) / 12))

    def test_normal_quantile(self):
        self.assertAlmostEqual(stats._normal_quantile(0.975), 1.959964, places=4)
        self.assertAlmostEqual(stats._normal_quantile(0.5), 0.0, places=6)
        self.assertAlmostEqual(stats._normal_quantile(0.025), -1.959964, places=4)

    def test_t_quantile_matches_published_values(self):
        self.assertAlmostEqual(stats._t_quantile(0.975, 8), 2.306, places=2)
        self.assertAlmostEqual(stats._t_quantile(0.975, 30), 2.042, places=2)
        self.assertAlmostEqual(stats._t_quantile(0.95, 10), 1.812, places=2)

    def test_spearman(self):
        self.assertAlmostEqual(stats.spearman([1, 2, 3, 4], [1, 2, 3, 4]), 1.0)
        self.assertAlmostEqual(stats.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)
        # Ties are averaged rather than broken arbitrarily.
        self.assertAlmostEqual(stats.spearman([1, 1, 2], [1, 1, 2]), 1.0)

    def test_percentile_interpolates(self):
        self.assertAlmostEqual(stats.percentile([1, 2, 3, 4], 0.5), 2.5)
        self.assertAlmostEqual(stats.percentile([1, 2, 3, 4], 0.0), 1.0)
        self.assertAlmostEqual(stats.percentile([1, 2, 3, 4], 1.0), 4.0)


def _ballot(order: list[str]) -> dict[str, int]:
    return {team: rank for rank, team in enumerate(order, start=1)}


class TestConsensus(unittest.TestCase):
    def setUp(self):
        self.order = sorted(teams.TEAMS)
        self.n = len(self.order)

    def _rotated(self, shift: int) -> dict[str, int]:
        rotated = self.order[shift:] + self.order[:shift]
        return _ballot(rotated)

    def test_identical_ballots_are_perfectly_consistent(self):
        ballots = {f"src{i}": _ballot(self.order) for i in range(5)}
        panel = stats.build_panel(ballots, teams=self.order)
        rows, diag = stats.consensus(panel, bootstrap=200)
        self.assertEqual([row.rank for row in rows], list(range(1, self.n + 1)))
        self.assertEqual(rows[0].team, self.order[0])
        self.assertAlmostEqual(diag.mean_pairwise_spearman, 1.0)
        # Every team, including the last one, is on the diagonal.
        for row in rows:
            self.assertEqual(row.rank_min, row.rank)
            self.assertEqual(row.rank_max, row.rank)
            self.assertEqual(row.spread, 0)

    def test_scores_are_monotone_in_rank_and_shrunk(self):
        ballots = {f"src{i}": self._rotated(i) for i in range(5)}
        panel = stats.build_panel(ballots, teams=self.order)
        rows, diag = stats.consensus(panel, bootstrap=500)
        scores = [row.score for row in rows]
        self.assertEqual(scores, sorted(scores, reverse=True))
        # Shrinkage compresses the top, so the best score sits below the raw z
        # score a team would get on a perfectly uniform ballot.
        self.assertLess(rows[0].score, 1.4)
        # Ordering by the shrunk score matches ordering by the pooled z.
        by_raw = sorted(rows, key=lambda row: -row.score_raw)
        self.assertEqual([row.team for row in by_raw], [row.team for row in rows])

    def test_uncertainty_is_non_negative_and_ordered(self):
        ballots = {f"src{i}": self._rotated(i * 3) for i in range(6)}
        panel = stats.build_panel(ballots, teams=self.order)
        rows, _ = stats.consensus(panel, bootstrap=300)
        for row in rows:
            self.assertGreaterEqual(row.se, 0.0)
            self.assertLessEqual(row.ci_low, row.score)
            self.assertLessEqual(row.score, row.ci_high)
            self.assertLessEqual(row.rank_ci_low, row.rank)
            self.assertLessEqual(row.rank, row.rank_ci_high)
            self.assertTrue(0.0 <= row.p_top1 <= 1.0)
        self.assertAlmostEqual(sum(row.p_top1 for row in rows), 1.0, places=6)

    def test_contested_team_gets_more_uncertainty(self):
        # Everyone agrees on team 0; two sources fight over team 1.
        base = _ballot(self.order)
        noisy = dict(base)
        noisy[self.order[1]], noisy[self.order[2]] = 3, 2
        ballots = {"a": base, "b": base, "c": base, "d": noisy}
        panel = stats.build_panel(ballots, teams=self.order)
        rows, _ = stats.consensus(panel, bootstrap=400)
        by_team = {row.team: row for row in rows}
        self.assertLess(
            by_team[self.order[0]].se,
            by_team[self.order[1]].se,
        )

    def test_requires_two_complete_ballots(self):
        panel = stats.build_panel({"only": _ballot(self.order)}, teams=self.order)
        with self.assertRaises(ValueError):
            stats.consensus(panel)

    def test_incomplete_ballot_is_dropped_not_imputed(self):
        full = _ballot(self.order)
        partial = {team: rank for team, rank in list(full.items())[:20]}
        panel = stats.build_panel({"full": full, "partial": partial}, teams=self.order)
        self.assertEqual(len(panel.matrix(require_complete=True)), 1)
        self.assertIn("partial", panel.matrix(require_complete=False))


class TestValidation(unittest.TestCase):
    def test_complete_ballot_passes(self):
        ballot = _ballot(sorted(teams.TEAMS))
        self.assertEqual(validate.validate_ballot("ok", ballot), [])

    def test_missing_team_is_an_error(self):
        ballot = _ballot(sorted(teams.TEAMS))
        del ballot["Seattle Seahawks"]
        issues = validate.validate_ballot("short", ballot)
        self.assertTrue(any("missing" in issue.message for issue in issues))

    def test_duplicate_rank_is_an_error(self):
        ballot = _ballot(sorted(teams.TEAMS))
        # Give one club a rank another club already holds, leaving rank 1 free.
        ballot["Arizona Cardinals"] = ballot["Atlanta Falcons"]
        messages = " ".join(issue.message for issue in validate.validate_ballot("dupe", ballot))
        self.assertIn("duplicate", messages)

    def test_too_few_sources_fails_the_panel(self):
        order = sorted(teams.TEAMS)
        ballots = {f"s{i}": _ballot(order) for i in range(4)}
        report = validate.validate_panel(ballots)
        self.assertFalse(report.ok)

    def test_identical_syndicated_copies_are_rejected(self):
        order = sorted(teams.TEAMS)
        ballots = {f"s{i}": _ballot(order) for i in range(5)}
        report = validate.validate_panel(ballots)
        self.assertFalse(report.ok)
        self.assertTrue(any("identical" in issue.message for issue in report.errors))


class TestExtractors(unittest.TestCase):
    """Each extractor is exercised on a minimal, hand-built sample of the
    markup it targets, so a site redesign surfaces here immediately."""

    def _assert_full(self, ballot: dict[str, int]):
        self.assertEqual(len(ballot), 32)
        self.assertEqual(sorted(ballot.values()), list(range(1, 33)))

    def test_nflcom_rank_marker(self):
        rows = []
        for rank, team in enumerate(sorted(teams.TEAMS), start=1):
            rows.append(
                f'<div aria-label="Rank {rank}"><div>Rank</div><div>{rank}</div>'
                f"<span>Caret Up</span><span>Rank increased by</span>"
                f"<a>{team}</a><span>1-0</span></div>"
            )
        ballot = sources.extract("nflcom_rank_marker", "<html>" + "".join(rows) + "</html>")
        self._assert_full(ballot)
        self.assertEqual(ballot["Arizona Cardinals"], 1)

    def test_cbs_table(self):
        rows = []
        for rank, team in enumerate(sorted(teams.TEAMS), start=1):
            rows.append(
                f'<tr class="team-rankings-stats"><td><span class="rank"> {rank} </span></td>'
                f'<td class="cell-left team"><span class="team-name"> {team} </span>'
                f"</td></tr>"
            )
        ballot = sources.extract("cbs_table", "<table>" + "".join(rows) + "</table>")
        self._assert_full(ballot)

    def test_sharp_embedded_table(self):
        ordered = sorted(teams.TEAMS)
        payload = '[["Power Rank","Team","Change"]' + "".join(
            f',["{rank}","{team}","+1"]' for rank, team in enumerate(ordered, start=1)
        ) + "]"
        ballot = sources.extract("sharp_embedded_table", f"<script>{payload}</script>")
        self._assert_full(ballot)

    def test_fox_hash_allows_digit_leading_names(self):
        # FOX prints the rank inside the anchor text, so the assertion is that
        # the parser reads the printed rank (and never position in the page).
        ranked = sorted(teams.TEAMS)
        rows = [
            f'<a class="entity-title text">#{rank} {team}</a>'
            for rank, team in enumerate(ranked, start=1)
        ]
        ballot = sources.extract("fox_hash", "".join(rows))
        self._assert_full(ballot)
        self.assertEqual(
            ballot["San Francisco 49ers"], ranked.index("San Francisco 49ers") + 1
        )
        self.assertEqual(ballot["Arizona Cardinals"], 1)

    def test_fox_hash_reads_rank_not_position(self):
        # A 32 -> 1 page must not be silently reversed: the last card is #1.
        ranked = sorted(teams.TEAMS)
        rows = [
            f'<a class="entity-title text">#{rank} {team}</a>'
            for rank, team in enumerate(reversed(ranked), start=1)
        ]
        ballot = sources.extract("fox_hash", "".join(rows))
        self.assertEqual(ballot["Arizona Cardinals"], len(ranked))
        self.assertEqual(ballot["San Francisco 49ers"], len(ranked) - ranked.index("San Francisco 49ers"))

    def test_numbered_table_skips_prose(self):
        # Prose mentioning a rank must not be picked up as a table row.
        prose = "<p>In Week 2, 3 teams stood out and 24 points were scored.</p>"
        rows = "".join(
            f"<p>{rank}. <a>{team}</a> (previous rank: {rank}):</p>"
            for rank, team in enumerate(sorted(teams.TEAMS), start=1)
        )
        ballot = sources.extract("si_numbered", prose + rows)
        self._assert_full(ballot)

    def test_reynolds_ordered_list_without_start_attribute(self):
        rows = []
        for rank, team in enumerate(sorted(teams.TEAMS), start=1):
            if rank == 1:
                rows.append(f"<ol><li><strong>{team} --</strong></li></ol>")
            else:
                rows.append(f'<ol start="{rank}"><li><strong>{team} +2</strong></li></ol>')
        rows.append("<ol><li>Unrelated sidebar</li></ol>")
        ballot = sources.extract("nflcom_reynolds", "".join(rows))
        self._assert_full(ballot)
        self.assertEqual(ballot[sorted(teams.TEAMS)[0]], 1)
        self.assertEqual(ballot[sorted(teams.TEAMS)[5]], 6)

    def test_unknown_extractor_raises(self):
        with self.assertRaises(KeyError):
            sources.extract("does_not_exist", "<html></html>")




class TestHeadToHead(unittest.TestCase):
    def setUp(self):
        from pollofpolls import headtohead

        self.h2h = headtohead
        self.model = headtohead.Model(k=4.59, home_field=2.56, sigma=13.16)

    def test_normal_cdf_endpoints(self):
        self.assertAlmostEqual(self.h2h.normal_cdf(0.0), 0.5, places=9)
        self.assertAlmostEqual(self.h2h.normal_cdf(1.959964), 0.975, places=5)
        self.assertAlmostEqual(self.h2h.normal_cdf(-1.959964), 0.025, places=5)

    def test_equal_teams_give_home_edge(self):
        probability = self.h2h.home_win_probability(1.0, 1.0, self.model)
        self.assertGreater(probability, 0.5)
        # The edge is exactly the home-field term over sigma.
        self.assertAlmostEqual(
            probability, self.h2h.normal_cdf(self.model.home_field / self.model.sigma), places=9
        )

    def test_neutral_site_removes_home_edge(self):
        self.assertAlmostEqual(
            self.h2h.home_win_probability(1.0, 1.0, self.model, neutral=True), 0.5, places=9
        )

    def test_better_team_is_favoured(self):
        strong = self.h2h.predict("Seattle Seahawks", "Cleveland Browns",
                                 {"Seattle Seahawks": 1.5, "Cleveland Browns": -1.5}, self.model)
        self.assertGreater(strong["homeWinProbability"], 0.5)
        self.assertEqual(strong["favourite"], "Seattle Seahawks")
        self.assertEqual(strong["pick"], "SEA by 16.3")

    def test_probabilities_sum_to_one(self):
        record = self.h2h.predict("Chicago Bears", "Green Bay Packers",
                                  {"Chicago Bears": 0.9, "Green Bay Packers": -0.1}, self.model)
        self.assertAlmostEqual(
            record["homeWinProbability"] + record["awayWinProbability"], 1.0, places=12
        )

    def test_margin_sign_matches_favourite(self):
        away_better = self.h2h.predict("Cleveland Browns", "Seattle Seahawks",
                                       {"Seattle Seahawks": 1.5, "Cleveland Browns": -1.5}, self.model)
        self.assertLess(away_better["expectedMargin"], 0)
        self.assertEqual(away_better["favourite"], "Seattle Seahawks")
        self.assertLess(away_better["homeWinProbability"], 0.5)

    def test_unknown_team_raises(self):
        with self.assertRaises(KeyError):
            self.h2h.predict("Seattle Seahawks", "Nowhere FC",
                             {"Seattle Seahawks": 1.0}, self.model)

    def test_default_model_matches_calibration(self):
        from pollofpolls import headtohead

        self.assertAlmostEqual(headtohead.DEFAULT_MODEL.k, 4.59, places=2)
        self.assertAlmostEqual(headtohead.DEFAULT_MODEL.sigma, 13.16, places=2)

    def test_scoring_rules(self):
        self.assertAlmostEqual(self.h2h.brier_score(0.9, True), 0.01, places=9)
        self.assertAlmostEqual(self.h2h.brier_score(0.1, False), 0.01, places=9)
        self.assertLess(self.h2h.log_loss(0.9, True), self.h2h.log_loss(0.6, True))

    def test_calibration_table_buckets(self):
        records = [(0.55, True)] * 10 + [(0.95, True)] * 10 + [(0.95, False)] * 10
        table = self.h2h.calibration_table(records, buckets=5)
        self.assertEqual(sum(row["n"] for row in table), 30)
        top = table[-1]
        self.assertGreater(top["low"], 0.85)
        self.assertAlmostEqual(top["observed"], 0.5, places=6)


class TestSchedule(unittest.TestCase):
    NFLVERSE_SAMPLE = (
        "game_id,season,game_type,week,gameday,gametime,away_team,home_team,"
        "away_score,home_score,location,spread_line,stadium\n"
        "1,2026,REG,2,2026-09-17,20:15,DET,BUF,,,Home,4.5,Highmark Stadium\n"
        "2,2026,REG,2,2026-09-20,13:00,CAR,ATL,,,Home,-2.5,Mercedes-Benz Stadium\n"
        "3,2026,REG,2,2026-09-20,16:25,MIA,SF,,,Home,13.5,Levi's Stadium\n"
        "4,2026,REG,2,2026-09-21,20:15,NYG,LA,,,Neutral,7.0,SoFi Stadium\n"
        "5,2026,REG,3,2026-09-24,20:15,SEA,ARI,,,Home,-3.5,State Farm Stadium\n"
        "6,2025,REG,2,2025-09-14,13:00,SEA,NE,10,13,Home,-1.5,Gillette Stadium\n"
    )

    def test_parses_only_the_requested_week(self):
        from pollofpolls import games

        slate = games.parse_nflverse_games(self.NFLVERSE_SAMPLE, season=2026, week=2)
        self.assertEqual(len(slate), 4)
        self.assertEqual({(g.away, g.home) for g in slate},
                         {("Detroit Lions", "Buffalo Bills"),
                          ("Carolina Panthers", "Atlanta Falcons"),
                          ("Miami Dolphins", "San Francisco 49ers"),
                          ("New York Giants", "Los Angeles Rams")})

    def test_reads_kickoff_spread_and_venue(self):
        from pollofpolls import games

        slate = games.parse_nflverse_games(self.NFLVERSE_SAMPLE, season=2026, week=2)
        det = next(g for g in slate if g.away == "Detroit Lions")
        self.assertEqual(det.gameday, "2026-09-17")
        self.assertEqual(det.kickoff, "20:15")
        self.assertEqual(det.spread, 4.5)
        self.assertEqual(det.venue, "Highmark Stadium")
        self.assertFalse(det.played)

    def test_neutral_site_detected(self):
        from pollofpolls import games

        slate = games.parse_nflverse_games(self.NFLVERSE_SAMPLE, season=2026, week=2)
        giants = next(g for g in slate if g.away == "New York Giants")
        self.assertTrue(giants.neutral)
        self.assertTrue(all(not g.neutral for g in slate if g.away != "New York Giants"))

    def test_played_game_exposes_margin(self):
        from pollofpolls import games

        slate = games.parse_nflverse_games(self.NFLVERSE_SAMPLE, season=2025, week=2)
        self.assertEqual(len(slate), 1)
        self.assertTrue(slate[0].played)
        self.assertEqual(slate[0].margin, 3)

    def test_sorted_by_kickoff(self):
        from pollofpolls import games

        slate = games.parse_nflverse_games(self.NFLVERSE_SAMPLE, season=2026, week=2)
        keys = [(g.gameday, g.kickoff) for g in slate]
        self.assertEqual(keys, sorted(keys))

    def test_nflcom_fallback_handles_digit_leading_names(self):
        from pollofpolls import games

        html = (
            '<a data-analytics="{&quot;linkName&quot;:&quot;Lions at Bills, '
            'Thursday, September 17th, 8:15 PM, GamePass&quot;}"></a>'
            '<a data-analytics="{&quot;linkName&quot;:&quot;Dolphins at 49ers, '
            'Sunday, September 20th, 4:25 PM, GamePass&quot;}"></a>'
        )
        slate = games.parse_nflcom_schedule(html, season=2026, week=2)
        self.assertEqual(len(slate), 2)
        forty_niners = next(g for g in slate if g.home == "San Francisco 49ers")
        self.assertEqual(forty_niners.away, "Miami Dolphins")
        self.assertEqual(forty_niners.gameday, "2026-09-20")

    def test_bye_teams_are_those_without_a_game(self):
        from pollofpolls import games, teams as teams_mod

        slate = games.parse_nflverse_games(self.NFLVERSE_SAMPLE, season=2026, week=2)
        resting = games.remaining_bye_teams(sorted(teams_mod.TEAMS), slate)
        self.assertIn("Seattle Seahawks", resting)
        self.assertNotIn("Buffalo Bills", resting)
        self.assertEqual(len(resting), 32 - 8)  # 4 games in the sample


class TestLogoNormalisation(unittest.TestCase):
    """The logo tool is part of the build; its failure modes were all visible
    artifacts on the published page, so they are pinned here."""

    def setUp(self):
        import importlib.util
        import pathlib

        path = pathlib.Path(__file__).resolve().parents[1] / "tools" / "normalize_logos.py"
        spec = importlib.util.spec_from_file_location("normalize_logos", path)
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)

    def test_canvas_plate_is_stripped(self):
        svg = (
            '<svg width="500" height="500"><g fill="none">'
            '<path d="M0 0h500v500H0z"/><path fill="#fff" d="M10 10h20v20H10z"/>'
            "</g></svg>"
        )
        cleaned, removed = self.tool.strip_canvas_plates(svg)
        self.assertEqual(removed, 1)
        self.assertNotIn("M0 0h500v500H0z", cleaned)
        self.assertIn("M10 10h20v20H10z", cleaned)

    def test_frame_never_hugs_the_artwork(self):
        # A mark that fills its whole canvas must still get a larger frame, or
        # white artwork touching the edge shows a square seam on the badge.
        full = (0, 0, 499, 499)
        x, y, side = self.tool.square_viewbox(full)
        self.assertGreater(side, 500)
        self.assertLessEqual(x, 0)
        self.assertLessEqual(y, 0)

    def test_frame_is_square_and_centred(self):
        bounds = (60, 20, 440, 300)
        x, y, side = self.tool.square_viewbox(bounds)
        self.assertAlmostEqual(side, 500, places=6)  # padded floor is the canvas
        self.assertAlmostEqual((x + side / 2), (60 + 441) / 2, places=6)
        self.assertAlmostEqual((y + side / 2), (20 + 301) / 2, places=6)

    def test_rewrite_viewbox_replaces_existing(self):
        svg = '<svg width="500" height="500" viewBox="0 0 10 10"><path d="M0 0h1v1H0z"/></svg>'
        out = self.tool.rewrite_viewbox(svg, -1.0, -2.0, 504.0)
        self.assertIn('viewBox="-1 -2 504 504"', out)
        self.assertEqual(out.count("viewBox"), 1)

    def test_rewrite_viewbox_inserts_when_missing(self):
        svg = '<svg width="500" height="500"><path d="M0 0h1v1H0z"/></svg>'
        out = self.tool.rewrite_viewbox(svg, 0.0, 0.0, 500.0)
        self.assertIn('viewBox="0 0 500 500"', out)


class TestPlayoffSimulation(unittest.TestCase):
    """The bracket simulation must conserve probability and respect byes."""

    # 16 teams per conference, four divisions of four, with distinct records so
    # the seeding is deterministic and each division has a clear winner.
    RECORDS = ["5-0", "4-1", "4-1", "3-2", "3-2", "3-2", "3-2", "2-3",
               "2-3", "2-3", "2-3", "1-4", "1-4", "0-5", "0-5", "0-5"]

    def _rows(self):
        rows = []
        for conf in ("AFC", "NFC"):
            for i, record in enumerate(self.RECORDS):
                rows.append({
                    "team": f"{conf}-{i}",
                    "abbr": f"{conf[0]}{i}",
                    "conference": conf,
                    "division": f"Div{i % 4}",
                    "record": record,
                    "score": 2.0 - 0.1 * i,
                })
        return rows

    def test_probabilities_sum_correctly(self):
        sim = playoffs.simulate(self._rows(), n_sims=3000, seed=1)
        # One team per conference reaches the Super Bowl, and exactly one wins it.
        self.assertAlmostEqual(sum(t["pSuperBowl"] for t in sim["teams"]), 2.0, places=9)
        self.assertAlmostEqual(sum(t["pChampion"] for t in sim["teams"]), 1.0, places=9)

    def test_top_seed_gets_a_bye(self):
        sim = playoffs.simulate(self._rows(), n_sims=3000, seed=1)
        tops = [t for t in sim["teams"] if t["seed"] == 1]
        self.assertEqual(len(tops), 2)
        for team in tops:
            self.assertEqual(team["pDivisional"], 1.0)

    def test_wild_card_odds_match_the_first_round(self):
        # A non-bye team reaches the divisional round exactly when it wins its
        # wild card game, so the two probabilities must agree.
        sim = playoffs.simulate(self._rows(), n_sims=6000, seed=1)
        for conf, games in sim["wildCard"].items():
            by_abbr = {t["abbr"]: t for t in sim["teams"]}
            for game in games:
                home = by_abbr[game["homeAbbr"]]
                self.assertAlmostEqual(home["pDivisional"], game["pHome"], delta=0.02)

    def test_weight_bounds_switch_which_signal_seeds(self):
        """The endpoints must reduce to each single-signal bracket.

        Rating the 4-1 teams far above the 5-0 teams makes the two signals
        disagree, so the weight decides the seeding: at 1.0 the bracket follows
        the rankings, at 0.0 it follows the records.
        """
        rows = self._rows()
        for row in rows:
            if row["record"] == "4-1":
                row["score"] = 99.0

        by_rankings = playoffs.simulate(rows, n_sims=500, seed=1, weight=1.0)
        seeded_rank = {t["team"]: t["seed"] for t in by_rankings["teams"]}
        self.assertEqual(seeded_rank["AFC-1"], 1)        # the highly-rated 4-1 team
        self.assertGreater(seeded_rank["AFC-0"], seeded_rank["AFC-1"])

        by_records = playoffs.simulate(rows, n_sims=500, seed=1, weight=0.0)
        seeded_rec = {t["team"]: t["seed"] for t in by_records["teams"]}
        self.assertEqual(seeded_rec["AFC-0"], 1)         # the 5-0 team
        self.assertGreater(seeded_rec["AFC-1"], seeded_rec["AFC-0"])

    def test_strength_table_standardises_before_mixing(self):
        """The blend must mix standardised signals, not raw margins.

        Mixing raw margins let the record dominate -- k_rec is more than twice
        k_rank -- so the weight barely moved the bracket. This pins the actual
        arithmetic: each signal divided by its own spread, mixed, then rescaled
        to points at the matchup model's rate.
        """
        import statistics

        rows = self._rows()
        weight = 0.5
        got = playoffs.strength_table(rows, weight=weight)

        rank_pts = [playoffs.headtohead.DEFAULT_MODEL.k * r["score"] for r in rows]
        rec_pts = [playoffs.DEFAULT_RECORD_K * playoffs.win_pct(r["record"]) for r in rows]
        sd_rank = statistics.pstdev(rank_pts)
        sd_rec = statistics.pstdev(rec_pts)

        for i, row in enumerate(rows):
            expected = playoffs.headtohead.DEFAULT_MODEL.k * (
                weight * (rank_pts[i] / sd_rank) + (1 - weight) * (rec_pts[i] / sd_rec)
            )
            self.assertAlmostEqual(got[row["team"]], expected, places=9)

    def test_strength_table_responds_to_both_signals(self):
        """Changing either signal must move at least one team's strength."""
        rows = self._rows()
        base = playoffs.strength_table(rows, weight=0.5)

        by_record = [dict(r) for r in rows]
        for row in by_record:
            if row["record"] == "5-0":
                row["record"] = "0-5"
        moved_by_record = playoffs.strength_table(by_record, weight=0.5)
        self.assertNotEqual(base["AFC-0"], moved_by_record["AFC-0"])

        by_score = [dict(r) for r in rows]
        for row in by_score:
            if row["team"] == "AFC-0":
                row["score"] = -5.0
        moved_by_score = playoffs.strength_table(by_score, weight=0.5)
        self.assertNotEqual(base["AFC-0"], moved_by_score["AFC-0"])

    def test_seven_teams_per_conference(self):
        sim = playoffs.simulate(self._rows(), n_sims=500, seed=1)
        for conf, seeds in sim["conferences"].items():
            self.assertEqual([s["seed"] for s in seeds], list(range(1, 8)))
            self.assertEqual(len(sim["wildCard"][conf]), 3)

    def test_division_winners_are_seeds_one_to_four(self):
        sim = playoffs.simulate(self._rows(), n_sims=500, seed=1)
        for conf, seeds in sim["conferences"].items():
            for entry in seeds:
                if entry["seed"] <= 4:
                    self.assertTrue(entry["divisionWinner"])
                else:
                    self.assertFalse(entry["divisionWinner"])


class TestWeightedBlend(unittest.TestCase):
    """The blended prediction must read records correctly and stay bounded."""

    # Anchored to this file, not the process working directory: these tests
    # failed when run from the repo root, where the relative paths below do not
    # resolve. `unittest discover` is run from both places.
    ANALYSIS = pathlib.Path(__file__).resolve().parents[1]
    REPO = ANALYSIS.parents[1]

    def _csv(self) -> str:
        path = self.ANALYSIS / "cache" / "schedule" / "nflverse-games.csv"
        if not path.exists():
            self.skipTest("nflverse game cache not present")
        return path.read_text(encoding="utf-8")

    def test_win_pct_handles_ties(self):
        self.assertAlmostEqual(weighted.win_pct("5-0"), 1.0)
        self.assertAlmostEqual(weighted.win_pct("0-5"), 0.0)
        self.assertAlmostEqual(weighted.win_pct("3-1-1"), 0.7)   # (3 + 0.5) / 5
        self.assertAlmostEqual(weighted.win_pct("0-0"), 0.5)     # no games yet

    def test_advance_forecast_requires_publication_before_eastern_kickoff(self):
        game = {"gameday": "2026-11-25", "kickoff": "20:00"}
        self.assertTrue(weighted._published_before_kickoff(
            {"generated": "2026-11-26T00:59:59Z"}, game))
        self.assertFalse(weighted._published_before_kickoff(
            {"generated": "2026-11-26T01:00:00Z"}, game))
        self.assertFalse(weighted._published_before_kickoff(
            {"generated": "2026-11-26T02:05:26Z"}, game))

    def test_advance_forecast_handles_daylight_saving_and_missing_evidence(self):
        game = {"gameday": "2026-10-08", "kickoff": "20:15"}
        self.assertFalse(weighted._published_before_kickoff(
            {"generated": "2026-10-09T00:30:00Z"}, game))
        for bundle in ({}, {"generated": "invalid"}, {"generated": "2026-10-08T12:00:00"}):
            self.assertFalse(weighted._published_before_kickoff(bundle, game))

    def test_late_bundle_cannot_enter_blend_fit_or_evaluation(self):
        csv_text = self._csv()
        path = self.REPO / "src/data/nfl-power-rankings-2026-wk12.json"
        bundle = json.loads(path.read_text(encoding="utf-8"))
        bundle["generated"] = "2027-01-01T00:00:00Z"
        args = dict(csv_text=csv_text, season=2026, bundles={12: bundle}, weeks=(12,))
        self.assertEqual(weighted.fit_blend(**args)["nEval"], 0)
        self.assertEqual(weighted.evaluate(**args)["nEval"], 0)

    def test_running_records_do_not_leak_across_seasons(self):
        csv_text = (
            "season,week,game_type,gameday,home_team,away_team,home_score,away_score\n"
            "2020,1,REG,2020-09-10,KC,HOU,34,20\n"
            "2020,2,REG,2020-09-17,KC,LV,10,20\n"
            "2021,1,REG,2021-09-09,KC,HOU,30,10\n"
        )
        obs = weighted._running_records(csv_text)
        self.assertEqual(len(obs), 3)
        # The 2021 game must not see KC's 1-1 record from 2020.
        last = obs[-1]
        self.assertAlmostEqual(last["homePct"], 0.5)   # fresh season, 0-0 entering
        self.assertAlmostEqual(last["awayPct"], 0.5)
        # And the second 2020 game must see the 1-0 from the first.
        self.assertAlmostEqual(obs[1]["homePct"], 1.0)

    def test_record_model_fits_the_same_window_as_head_to_head(self):
        csv_text = self._csv()
        model = weighted.fit_record_model(csv_text)
        # Same 6,719 games the head-to-head constants were fitted on, so the two
        # log-losses are comparable.
        self.assertEqual(model["nGames"], 6719)
        self.assertGreater(model["k"], 5.0)
        self.assertLess(model["k"], 20.0)
        self.assertTrue(2.0 < model["homeField"] < 3.0)

    def test_blend_weight_is_bounded_and_sensitivity_is_computed(self):
        csv_text = self._csv()
        bundles = {}
        for week in (3, 4, 5):
            path = self.REPO / "src" / "data" / f"nfl-power-rankings-2026-wk{week:02d}.json"
            if path.exists():
                bundles[week] = json.loads(path.read_text(encoding="utf-8"))
        if len(bundles) < 3:
            self.skipTest("weekly bundles not present")
        fit = weighted.fit_blend(csv_text=csv_text, season=2026, bundles=bundles)
        self.assertGreaterEqual(fit["weight"], 0.0)
        self.assertLessEqual(fit["weight"], 1.0)
        self.assertEqual(len(fit["curve"]), 101)          # weight 0.00 .. 1.00
        # The interval must be a real range, and the endpoints of the curve must
        # reproduce the two single-signal baselines.
        self.assertLessEqual(fit["weightInterval"][0], fit["weightInterval"][1])
        self.assertEqual(fit["curve"][0]["weight"], 0.0)
        self.assertEqual(fit["curve"][-1]["weight"], 1.0)

    def test_predicted_probabilities_are_probabilities(self):
        """Price whatever week the newest bundle is for, if it is still upcoming.

        The target week is derived from the bundle (`recordsThroughWeek + 1`)
        rather than hardcoded, because a hardcoded week silently became a
        no-op once those games were played. If that week has already been
        played the test skips rather than failing, since `predict_games`
        correctly returns nothing for a slate that is in the books.
        """
        csv_text = self._csv()
        bundles = sorted(self.REPO.glob("src/data/nfl-power-rankings-2026-wk*.json"))
        if not bundles:
            self.skipTest("no weekly bundles present")
        bundle = json.loads(bundles[-1].read_text(encoding="utf-8"))
        season = bundle.get("season", 2026)
        week = (bundle.get("recordsThroughWeek") or 0) + 1

        model = weighted.fit_record_model(csv_text)
        games = weighted.predict_games(
            csv_text=csv_text, season=season, week=week, bundle=bundle,
            weight=0.5, sigma=14.0, record_model=model,
        )
        if not games:
            self.skipTest(f"week {week} of {season} is already played")

        for game in games:
            for key in ("pRank", "pBlend"):
                self.assertGreaterEqual(game[key], 0.0)
                self.assertLessEqual(game[key], 1.0)
            self.assertEqual(game["pickBlend"], game["home"] if game["pBlend"] >= 0.5 else game["away"])
            self.assertEqual(game["agrees"], (game["pRank"] >= 0.5) == (game["pBlend"] >= 0.5))

class TestPostMarkup(unittest.TestCase):
    """Guards against two artefacts that reached production on 2026-11-04.

    Both were introduced by splicing widget markup between editions, and both
    were invisible to an anchor check: a duplicated IIFE closer that leaked into
    the body as visible ``})();`` text, and a hardcoded "agree on the favourite in
    15 of 16 games" sentence copied forward from the first post while the data
    underneath it said something else.
    """

    ANALYSIS = pathlib.Path(__file__).resolve().parents[1]
    REPO = ANALYSIS.parents[1]

    def _posts(self):
        posts = sorted((self.REPO / "src" / "content" / "blog").glob("nfl-power-rankings*.md"))
        if not posts:
            self.skipTest("no poll-of-polls posts found")
        return posts

    def test_script_tags_are_balanced(self):
        for post in self._posts():
            text = post.read_text(encoding="utf-8")
            self.assertEqual(
                text.count("<script>"), text.count("</script>"),
                f"{post.name} has unbalanced <script>/</script> tags",
            )

    def test_no_code_leaks_into_the_body(self):
        """A closer outside a script element renders as literal text on the page."""
        for post in self._posts():
            lines = post.read_text(encoding="utf-8").split("\n")
            open_at = None
            for number, line in enumerate(lines, start=1):
                if line.strip() == "<script>":
                    open_at = number
                elif line.strip() == "</script>":
                    open_at = None
                elif line.strip() == "})();" and open_at is None:
                    self.fail(f"{post.name}:{number} has a stray '}})();' outside any script")

    def test_market_agreement_is_not_hardcoded(self):
        """The count must come from the data, not from a sentence copied forward."""
        pattern = "agree on the favourite in"
        for post in self._posts():
            text = post.read_text(encoding="utf-8")
            if pattern in text:
                self.assertNotRegex(
                    text, r"favourite in \d+ of \d+ games",
                    f"{post.name} hardcodes the market-agreement count instead of computing it",
                )


class TestBareRankFallback(unittest.TestCase):
    """A rank printed without punctuation must still parse.

    Sports Illustrated wrote "21 Tampa Bay Buccaneers (3-6)" with no period on
    the number, which a strict pattern reads as 31 entries. That was reported as
    the outlet skipping a number, when in fact the list was complete.
    """

    def test_unpunctuated_rank_is_recovered(self):
        clubs = list(teams.TEAMS)
        lines = []
        for i, club in enumerate(clubs, start=1):
            # SI's real defect: rank 21 written as "21 Tampa Bay Buccaneers (3-6)"
            lines.append(f"{i} {club} (5-4)" if i == 21 else f"{i}. {club} (5-4)")
        found = sources.extract("si_numbered", "<br>".join(lines))
        self.assertEqual(len(found), 32, "all 32 clubs should parse")
        self.assertEqual(found[clubs[20]], 21, "the unpunctuated entry is rank 21")

    def test_fallback_does_not_invent_ranks(self):
        # A prose line beginning with a number must not create a rank when the
        # strict pass already populated the field.
        lines = [f"{i}. {list(teams.TEAMS)[i - 1]}" for i in range(1, 33)]
        lines.append("4 Buffalo Bills players were named to the Pro Bowl")
        found = sources.extract("si_numbered", "<br>".join(lines))
        self.assertEqual(len(found), 32)
        self.assertEqual(found[list(teams.TEAMS)[3]], 4)


class TestPlayoffStatus(unittest.TestCase):
    """The Playoffs column: league declarations merged into the bundle.

    Clinched berths and eliminations are official NFL statuses, not model output,
    so the pipeline reads them from playoff-status.json rather than deriving
    them. These checks guard the merge: the three groups must partition the
    32 teams, and the post must still carry the column that shows them.
    """

    ANALYSIS = pathlib.Path(__file__).resolve().parents[1]
    REPO = ANALYSIS.parents[1]

    def _newest_status_bundle(self):
        data_dir = self.REPO / "src" / "data"
        bundles = []
        for path in sorted(data_dir.glob("nfl-power-rankings-20*-wk*.json")):
            try:
                bundle = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if "playoffStatus" in bundle:
                bundles.append(bundle)
        if not bundles:
            self.skipTest("no bundle with a playoffStatus block yet")
        return max(bundles, key=lambda b: b["week"])

    def test_status_partitions_the_league(self):
        bundle = self._newest_status_bundle()
        teams_by_abbr = {t["abbr"]: t for t in bundle["teams"]}
        self.assertEqual(len(teams_by_abbr), 32)

        clinched = {a for a, t in teams_by_abbr.items() if t.get("playoffStatus") == "clinched"}
        eliminated = {a for a, t in teams_by_abbr.items() if t.get("playoffStatus") == "eliminated"}

        self.assertFalse(clinched & eliminated, "a team cannot be both clinched and eliminated")
        self.assertEqual(clinched, set(bundle["playoffStatus"]["clinched"]))
        self.assertEqual(eliminated, set(bundle["playoffStatus"]["eliminated"]))
        for abbr in clinched:
            self.assertTrue(teams_by_abbr[abbr].get("clinchedDivision"), f"{abbr} needs its division")
        self.assertLess(len(clinched) + len(eliminated), 32, "someone is still in contention")
        for abbr, team in teams_by_abbr.items():
            self.assertIn(team.get("playoffStatus"), (None, "clinched", "eliminated"))

    def test_post_carries_the_playoffs_column(self):
        bundle = self._newest_status_bundle()
        post = self.REPO / "src" / "content" / "blog" / f"nfl-power-rankings-week-{bundle['week']}.md"
        if not post.exists():
            self.skipTest(f"no post for week {bundle['week']}")
        text = post.read_text(encoding="utf-8")
        self.assertIn('class="pop-th-status"', text)
        self.assertIn("pop-td-status", text)
        self.assertIn("statusTag(t)", text)
        self.assertIn("colSpan = 10", text)
        self.assertIn('colspan="10"', text)


class TestSeasonSim(unittest.TestCase):
    """Rest-of-season simulation honours the league's clinched/eliminated statuses."""

    @staticmethod
    def _toy_rows():
        rows = []
        for conf, prefix in (("AFC", "A"), ("NFC", "N")):
            for div, d in (("East", "E"), ("West", "W")):
                for i in range(4):
                    abbr = f"{prefix}{d}{i}"
                    rows.append({
                        "team": f"{abbr} Team", "abbr": abbr,
                        "conference": conf, "division": div,
                        "record": f"{8 - i}-{6 + i}",
                        "score": 1.0 - 0.1 * i,
                    })
        return rows

    def _sim(self, **kw):
        from pollofpolls import seasonsim

        opts = dict(n_sims=60, seed=7, weight=0.5, sigma=13.16)
        opts.update(kw)
        return seasonsim.simulate_season(self._toy_rows(), opts.pop("games", []), **opts)

    def test_clinched_division_winner_is_locked_in(self):
        # AE3 is the worst team in its division (5-9); clinched, it must still win it.
        out = self._sim(clinched_divisions={"AE3": "East"})
        ae3 = next(t for t in out["teams"] if t["abbr"] == "AE3")
        self.assertEqual(ae3["pDivision"], 1.0)
        self.assertEqual(ae3["pPlayoffs"], 1.0)

    def test_eliminated_team_is_never_seeded(self):
        # AE0 has the best record in the toy league but is eliminated.
        out = self._sim(eliminated=["AE0"])
        ae0 = next(t for t in out["teams"] if t["abbr"] == "AE0")
        self.assertEqual(ae0["pPlayoffs"], 0.0)
        self.assertEqual(ae0["pChampion"], 0.0)

    def test_probabilities_partition(self):
        out = self._sim(eliminated=["AE0"])
        # 14 playoff spots, two conferences of seven; one champion; eight divisions.
        self.assertAlmostEqual(sum(t["pPlayoffs"] for t in out["teams"]), 14.0, places=3)
        self.assertAlmostEqual(sum(t["pChampion"] for t in out["teams"]), 1.0, places=3)
        self.assertAlmostEqual(sum(t["pDivision"] for t in out["teams"]), 8.0, places=3)

    def test_remaining_games_are_played(self):
        games = [
            {"week": 2, "home": "AE1", "away": "AE0"},
            {"week": 2, "home": "AE2", "away": "NE0"},
            {"week": 3, "home": "AE0", "away": "AE3"},
        ]
        out = self._sim(games=games)
        self.assertEqual(out["gamesSimulated"], 3)
        self.assertEqual(out["weeks"], [2, 3])
        # records are the ones entering the week; the sim cannot finish below them
        ae0 = next(t for t in out["teams"] if t["abbr"] == "AE0")
        self.assertEqual(ae0["record"], "8-6")

    def test_same_seed_same_answer(self):
        a = self._sim(seed=11)
        b = self._sim(seed=11)
        self.assertEqual(a["teams"], b["teams"])


class TestProjectedBracket(unittest.TestCase):
    """The drawn bracket: favourites advance, and the tree is internally consistent."""

    REPO = pathlib.Path(__file__).resolve().parents[3]

    def _bundle(self):
        data_dir = self.REPO / "src" / "data"
        bundles = []
        for path in sorted(data_dir.glob("nfl-power-rankings-20*-wk*.json")):
            try:
                b = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if "projectedBracket" in b.get("playoffs", {}):
                bundles.append(b)
        if not bundles:
            self.skipTest("no bundle with a projectedBracket yet")
        return max(bundles, key=lambda b: b["week"])

    def test_favourite_always_advances(self):
        pb = self._bundle()["playoffs"]["projectedBracket"]
        games = [g for c in pb["conferences"].values() for g in c["divisional"] + [c["championship"]]]
        games.append(pb["superBowl"])
        for c in pb["conferences"].values():
            games += [s["game"] for s in c["wildCardSlots"] if s["type"] == "game"]
        for g in games:
            self.assertIn(g["winner"], (g["home"], g["away"]))
            winner_p = g["pHome"] if g["winner"] == g["home"] else g["pAway"]
            self.assertGreaterEqual(winner_p, 0.5)
            self.assertAlmostEqual(g["pHome"] + g["pAway"], 1.0, places=3)

    def test_tree_is_complete(self):
        pb = self._bundle()["playoffs"]["projectedBracket"]
        for conf, c in pb["conferences"].items():
            slots = c["wildCardSlots"]
            self.assertEqual(len(slots), 4)
            self.assertEqual(slots[0]["type"], "bye")
            teams = {slots[0]["abbr"]}
            for slot in slots[1:]:
                teams |= {slot["game"]["home"], slot["game"]["away"]}
            self.assertEqual(len(teams), 7, f"{conf} should have seven distinct seeds")
            # The bye meets the winner of slot 1; slots 2 and 3 feed the other game.
            self.assertEqual(c["divisional"][0]["home"], slots[0]["abbr"])
            self.assertEqual(c["divisional"][0]["away"], slots[1]["game"]["winner"])
            self.assertEqual(c["divisional"][1]["home"], slots[2]["game"]["winner"])
            self.assertEqual(c["divisional"][1]["away"], slots[3]["game"]["winner"])
            self.assertEqual(c["championship"]["winner"], c["champion"]["abbr"])
        self.assertEqual(pb["superBowl"]["home"], pb["conferences"]["AFC"]["champion"]["abbr"])
        self.assertEqual(pb["superBowl"]["away"], pb["conferences"]["NFC"]["champion"]["abbr"])
        self.assertEqual(pb["champion"], pb["superBowl"]["winner"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
