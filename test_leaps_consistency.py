"""Frozen, multi-rule LEAPS reports. Every test uses synthetic observations only."""
from datetime import date, timedelta
import unittest
from unittest.mock import patch

from drawdown import leaps_option_ga_v4 as v4
from drawdown.leaps_consistency import checkpoint, select_fixed
from test_leaps_ga_v4 import BOUNDS, DATA, DAYS, END, Fake, START, run


def metrics(roi, n=3, dd=5):
    return dict(total_roi=roi, max_drawdown_pct=dd, trade_count=n)


def candidate(key, returns, score=0.1, **kwargs):
    parts = [metrics(0, 0) if n is None else metrics(n) for n in returns]
    row = dict(key=key, params={}, training=metrics(20, 8), train_blocks=parts,
               neighbor_count=5, neighbor_passed=4, stable=True, plateau_score=score,
               train_worst_drawdown=5)
    row.update(kwargs)
    return row


class RankingTest(unittest.TestCase):
    def setUp(self):
        self.stocks = [metrics(n) for n in (25, -30, 14, 0)]

    def test_profit_first_then_profits_beating_stock_then_active_then_worst(self):
        rows = [
            candidate('one', (35, 4, 20, 10)),
            candidate('two', (34, 3, 25, 10), score=2000),
            candidate('three', (25, 20, 15, 8)),  # matching stocks is not outperforming
            candidate('four', (21, 20, 10, 9)),
            candidate('five', (27, -1, 20, 15)),  # losing less than stocks still loses
            candidate('six', (26, None, 20, 15)),  # no exposure is not a win
        ]
        s = select_fixed(rows[::-1], self.stocks, [], 6)
        self.assertEqual(s['all_profitable'], 4)
        self.assertEqual(s['all_won'], 2)
        self.assertEqual(checkpoint(s)['keys'], [row['key'] for row in rows])
        self.assertEqual([x['stats']['wins'] for x in s['diagnostics']], [4, 4, 3, 2, 3, 3])
        self.assertEqual(s['diagnostics'][5]['stats'], dict(wins=3, profits=3, active=3, worst=15))
        self.assertEqual(len(select_fixed(rows, self.stocks, [], 5)['diagnostics']), 5)

    def test_no_placeholder_duplicates_or_missing_history(self):
        rows = [
            candidate('unstable', (55,) * 4, stable=False),
            candidate('empty', (None,) * 4, training=metrics(0, 0)),
            candidate('copy', (1, 2, 3, 4)),
            candidate('preferred', (1, 2, 3, 4), score=10),
            candidate('other', (1, 2, 3, 4), training=metrics(12, 7)),
        ]
        s = select_fixed(rows, self.stocks, [], 5)
        self.assertEqual((s['evaluated'], s['eligible'], s['distinct']), (5, 3, 2))
        self.assertEqual(checkpoint(s)['keys'], ['preferred', 'other'])
        self.assertEqual(s['diagnostics'][0]['same'], 2)
        self.assertFalse(select_fixed(rows[:2], self.stocks, [], 5)['diagnostics'])
        self.assertFalse(select_fixed(rows, self.stocks, ['warmup'], 5)['diagnostics'])
        self.assertFalse(select_fixed(rows, [None, *self.stocks[1:]], [], 5)['diagnostics'])


class TimeBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(v4, 'Evaluator', Fake))
        self.enterContext(patch.object(Fake, 'calls', []))
        self.enterContext(patch.object(Fake, 'dd', 5))
        self.enterContext(patch.object(Fake, 'wf_trades', 3))

    def test_concentration_excludes_only_most_traded_and_replays_remaining_quotes(self):
        details = {'a': {'activity': {'purchases': [{'symbol': s} for s in ['B', 'A', 'B']]}},
                   'b': {'activity': {'purchases': [{'symbol': s} for s in ['B', 'A']]}}}
        data = {'A': [(START, 90.)], 'B': [(START, 98.)]}
        with patch.object(v4, '_simulate', side_effect=[{'a': metrics(0, 0)}, {'b': metrics(4)}]) as fn:
            result = v4._concentration(data, (START, END), {'a': 1, 'b': 2}, details, 10000, 100, False)
            self.assertEqual(result['a'], dict(symbol='B', count=2, without=metrics(0, 0)))
            self.assertEqual(result['b'], dict(symbol='A', count=1, without=metrics(4)))
            self.assertEqual(fn.call_args_list[0].args, ({'A': data['A']}, (START, END), {'a': 1}, 10000, 100))
            self.assertEqual(fn.call_args_list[1].args, ({'B': data['B']}, (START, END), {'b': 2}, 10000, 100))
            single = v4._concentration({'B': data['B']}, (START, END), {'a': 1},
                                        {'a': {'activity': {'purchases': [{'symbol': 'B'}]}}},
                                        10000, 100, False)
            self.assertIsNone(single['a']['without'])
            self.assertEqual(fn.call_count, 2)

    def test_prefix_is_identical_to_actually_running_smaller_budgets(self):
        full = run()['v4_report']['fixed']['screens']
        for i, size in enumerate((8, 16, 24)):
            cfg = v4.LeapsEvolutionConfig(population_size=size // 2, generations=2, seed=7)
            small = v4.evolve_leaps_parameters_v4(DATA, cfg, min_entry_date=START, end_date=END)
            for label in ('early', 'all'):
                with self.subTest(label=label, size=size):
                    other = small['v4_report']['fixed']['screens'][label]
                    self.assertEqual(full[label]['checks'][i], checkpoint(other))

    def test_later_market_reversal_cannot_move_the_early_list_or_unlock_the_final_period(self):
        def collect(change_date=None):
            data = {s: [(d, 1. if change_date and d >= change_date else p) for d, p in pts]
                    for s, pts in DATA.items()}
            return run(data, include_years=True)['v4_report']

        original, changed = collect(), collect(BOUNDS[2][0])
        before, after = original['fixed'], changed['fixed']
        self.assertTrue(before['screens']['early']['diagnostics'])
        self.assertEqual(before['screens']['early'], after['screens']['early'])
        self.assertNotEqual(before['later'], after['later'])
        self.assertFalse(after['screens']['all']['diagnostics'])
        self.assertFalse(changed['holdout_evaluated'])
        self.assertEqual(before, collect(BOUNDS[4][0])['fixed'])
        self.assertEqual(len(before['periods']), 4)
        self.assertEqual(before['periods'][-1]['end'], str(BOUNDS[3][1]))
        self.assertEqual(before['screens']['early']['years'][-1]['end'], str(BOUNDS[1][1]))
        self.assertEqual(before['later']['years'][0]['start'], str(BOUNDS[2][0]))
        self.assertEqual(before['later']['years'][-1]['end'], str(BOUNDS[3][1]))
        self.assertEqual(before['screens']['early']['rolling'][-1]['end'], str(BOUNDS[1][1]))
        self.assertEqual(before['later']['rolling'][0]['start'], str(BOUNDS[2][0]))
        self.assertLessEqual(before['later']['rolling'][-1]['end'], str(BOUNDS[3][1]))

    def test_years_reset_mark_gaps_and_never_count_incomplete_returns(self):
        a, b = date(2020, 3, 6), date(2022, 2, 1)
        missed = next(d for d in DAYS if d.year == 2021)
        data = {'QQQ.US': [(d, p) for d, p in DATA['QQQ.US'] if d != missed]}
        key, ind = next(iter(v4._pool(v4.CoarseSpace(v4.LeapsParamRanges()), 7, 1)[0].items()))
        runs = v4._calendar_runs(data, a, b, {key: ind}, 10000, 100, False)
        parts = runs['years']
        self.assertEqual([(p['start'], p['end']) for p in parts],
                         [(str(a), '2020-12-31'), ('2021-01-01', '2021-12-31'), ('2022-01-01', str(b))])
        self.assertEqual(parts[1]['issues'], ['incomplete_quotes'])
        self.assertEqual(parts[1]['results'], {})
        self.assertIsNone(parts[1]['benchmark'])
        for p in (parts[0], parts[2]):
            self.assertEqual(p['issues'], [])
            self.assertEqual(list(p['results']), [key])
        self.assertEqual([p['start'] for p in runs['rolling']],
                         ['2020-04-01', '2020-07-01', '2020-10-01', '2021-01-01'])
        self.assertTrue(all(not p['results'] for p in runs['rolling']))
        self.assertEqual(len(Fake.calls), 2)
        short = {s: [(d, p) for d, p in pts if d >= a - timedelta(days=8)] for s, pts in data.items()}
        warm = v4._calendar_runs(short, a, a, {key: ind}, 10000, 100, True)['years']
        self.assertEqual(warm[0]['issues'], ['warmup'])
        self.assertFalse(warm[0]['results'])


if __name__ == '__main__':
    unittest.main()
