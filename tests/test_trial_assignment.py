import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from dentroute.desk import CourierDesk
from dentroute.schema import ContractError
from dentroute import trial


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'prosthesis_dispatch.json').read_text(encoding='utf-8'))


def sample(signed, total):
    return {'signed': signed, 'total': total}


class TestChoice(TestCase):
    def batch(self):
        return trial.configure({}, 1)

    def test_cold_pickup_keeps_candidate_within_budget(self):
        # No local signature yet: keep sampling the new ordering, not the site rate.
        picked = trial.choose(self.batch(), {'pickup': {}, 'site': {}, 'exposures': {}})
        self.assertEqual(picked, trial.CANDIDATE)

    def test_budget_spent_returns_to_control(self):
        picked = trial.choose(self.batch(), {'pickup': {}, 'site': {},
                                             'exposures': {trial.CANDIDATE: trial.CANDIDATE_CAP}})
        self.assertEqual(picked, trial.CONTROL)

    def test_candidate_beats_site_rate_keeps_running(self):
        samples = {'pickup': {trial.CANDIDATE: {'r': sample(2, 3)}},
                   'site': {trial.CONTROL: {'r': sample(1, 3)}}, 'exposures': {}}
        self.assertEqual(trial.choose(self.batch(), samples), trial.CANDIDATE)

    def test_candidate_below_site_rate_falls_back(self):
        samples = {'pickup': {trial.CANDIDATE: {'r': sample(1, 3)}},
                   'site': {trial.CONTROL: {'r': sample(3, 4)}}, 'exposures': {}}
        self.assertEqual(trial.choose(self.batch(), samples), trial.CONTROL)

    def test_tie_keeps_the_proven_ordering(self):
        samples = {'pickup': {trial.CANDIDATE: {'r': sample(2, 4)}},
                   'site': {trial.CONTROL: {'r': sample(2, 4)}}, 'exposures': {}}
        self.assertEqual(trial.choose(self.batch(), samples), trial.CONTROL)

    def test_site_baseline_falls_back_to_other_arms(self):
        # Before the control arm has any sample, the remaining arms' rate is the
        # baseline rather than the candidate's own rate.
        samples = {'pickup': {trial.CANDIDATE: {'r': sample(1, 3)}},
                   'site': {trial.CONTROL: {'r': sample(0, 0)}, 'legacy': {'r': sample(3, 4)}},
                   'exposures': {}}
        self.assertEqual(trial.choose(self.batch(), samples), trial.CONTROL)


class TrialScenarios(TestCase):
    def setUp(self):
        self.root = TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.desk = CourierDesk(Path(self.root.name) / 'trial.sqlite')
        self.baseline = self.desk.publish(DATA['seed'])

    def ask(self, **facts):
        demand = DATA['demand'] | {'facts': DATA['demand']['facts'] | facts}
        return self.desk.lookup(demand)

    def sign(self, receipt, **routes):
        return self.desk.feedback({'receipt': receipt, 'routes': routes})

    def test_receipt_states_which_ordering_ran(self):
        # The receipt must say which of the two orderings produced the routes.
        answer = self.ask()
        described = answer['context']['trial']
        self.assertEqual(answer['context']['pickup_offer_receipt']['trial']['arm'], described['arm'])
        self.assertEqual(described['experiment'], 'route-ranking-v2')
        self.assertEqual(described['ordering'], trial.ORDERINGS[described['arm']])
        self.assertEqual(answer['request'], described['receipt'])

    def test_new_pickup_is_not_starved_by_site_rate(self):
        # A new pickup point without local signatures keeps getting the new
        # ordering for its first receipts instead of the site baseline.
        first = self.ask()
        self.sign(first['request'], **{})
        self.assertEqual(self.ask()['context']['trial']['arm'], trial.CANDIDATE)

    def test_unlisted_pickup_points_are_not_attributable(self):
        # A receipt with no pickup_from cannot be scored per pickup; it keeps
        # the established (control) ordering.
        demand = DATA['demand'] | {'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                              if name != 'pickup_from'}}
        answer = self.desk.lookup(demand)
        self.assertEqual(answer['context']['trial']['arm'], trial.CONTROL)
        self.assertEqual(answer['context']['trial']['ordering'], trial.ORDERINGS[trial.CONTROL])

    def test_candidate_ramp_is_capped_per_pickup(self):
        # Volume cannot crowd out the proven shift: after the batch budget the
        # pickup goes back to the control ordering, even with thin samples.
        for expected in range(1, trial.CANDIDATE_CAP + 1):
            answer = self.ask()
            self.assertEqual(answer['context']['trial']['arm'], trial.CANDIDATE)
            self.assertEqual(answer['request'], expected)
        capped = self.ask()
        self.assertEqual(capped['context']['trial']['arm'], trial.CONTROL)
        self.assertEqual(capped['context']['trial']['ordering'], trial.ORDERINGS[trial.CONTROL])

    def test_signature_replay_is_not_counted_twice(self):
        answer = self.ask()
        first = self.sign(answer['request'], **{'replacement-a': True})
        replay = self.sign(answer['request'], **{'replacement-a': True})
        self.assertEqual(first['recorded'], {'replacement-a': True})
        self.assertEqual(replay['recorded'], {})
        self.assertEqual(replay['replayed'], 1)
        with self.desk.journal.transaction() as db:
            count = db.execute('SELECT count(*) FROM outcomes').fetchone()[0]
        self.assertEqual(count, 1)

    def test_conflicting_signature_for_same_receipt_is_rejected(self):
        answer = self.ask()
        self.sign(answer['request'], **{'replacement-a': True})
        with self.assertRaises(ContractError) as seen:
            self.sign(answer['request'], **{'replacement-a': False})
        self.assertEqual(seen.exception.code, 'feedback_conflict')

    def test_routes_not_on_the_receipt_do_not_count(self):
        answer = self.ask()
        outcome = self.sign(answer['request'], **{'replacement-a': True, 'not-on-receipt': True})
        self.assertEqual(outcome['recorded'], {'replacement-a': True})
        self.assertEqual(outcome['ignored'], ['not-on-receipt'])
        self.assertEqual(sorted(outcome['routes']), ['replacement-a', 'replacement-b'])

    def test_unknown_receipt_is_rejected(self):
        with self.assertRaises(ContractError) as seen:
            self.sign(424242, **{'replacement-a': True})
        self.assertEqual(seen.exception.code, 'unknown_receipt')

    def test_late_signature_stays_in_original_batch(self):
        # Publish a change (a new pickup_offer batch), then sign the old receipt.
        old = self.ask()
        old_epoch = old['context']['trial']['epoch']
        self.desk.publish(DATA['change'])
        late = self.sign(old['request'], **{'replacement-a': True})
        self.assertEqual(late['epoch'], old_epoch)
        latest = self.ask()
        self.assertNotEqual(latest['context']['trial']['epoch'], old_epoch)
        # The late signature went to the old batch only; the current split is
        # driven by the current batch.
        with self.desk.journal.transaction() as db:
            current = self.desk.journal.trial_history(db, 'clinic-hub', latest['context']['trial']['epoch'])
        self.assertEqual(current['pickup'], {})

    def test_site_rate_is_computed_from_signed_results_only(self):
        # Unlisted routes never enter the site rate; only signed results count.
        answer = self.ask()
        self.sign(answer['request'], **{'replacement-a': True, 'not-on-receipt': True})
        epoch = answer['context']['trial']['epoch']
        with self.desk.journal.transaction() as db:
            history = self.desk.journal.trial_history(db, 'clinic-hub', epoch)
        self.assertEqual(history['site'][trial.CANDIDATE]['replacement-a'], {'signed': 1, 'total': 1})
        self.assertNotIn('not-on-receipt', history['site'][trial.CANDIDATE])
        self.assertEqual(history['pickup'][trial.CANDIDATE]['replacement-a'], {'signed': 1, 'total': 1})
