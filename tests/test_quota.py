from concurrent.futures import ThreadPoolExecutor
from itertools import product
import json
import sqlite3
from threading import Barrier

from tenantquota import open_ledger
from tenantquota.reconciliation import consumption
from support import Scenario


class Quota(Scenario):
    def setup_rights(self):
        self.fixture('grant-normal','grant')

    def hold(self, hold, at, units=15, epoch=1, tenant='app', burst=True, expires=40):
        return self.send('reserve',hold=hold,tenant=tenant,epoch=epoch,at=at,expires=expires,
                         units=units,burst=burst,meters=['index','worker'])

    def read(self, meter, at, units, rev=1, hold='hold-a', measured=18, final=True):
        return self.send('reading',hold=hold,meter=meter,revision=rev,units=units,measured=measured,
                         arrived=at,final=final)

    def finalize(self, at, hold='hold-a'):
        return self.send('finalize',hold=hold,at=at)

    def balance(self, epoch, scope):
        return self.send('balance',epoch=epoch,scope=scope)

    def revise(self, epoch=2, starts=20, pool=45):
        self.send('epoch',epoch=epoch,starts=starts)
        for scope,cap,protected in [('pool',pool,0),('region',16,6),('coast',17,7),('lake',16,7),
                                    ('app',8,0),('peer-a',9,3),('peer-b',9,4)]:
            self.send('grant',epoch=epoch,scope=scope,cap=cap,protected=protected,borrow_cap=0)
        return self.send('activate',epoch=epoch,at=starts)

    def test_nearest_grant_is_inherited_and_topology_freezes(self):
        self.setup_rights()
        result = self.send('entitlement',epoch=1,tenant='inherited')
        self.assertEqual([(e['scope'],e['cap'],e['basis']) for e in result['chain']],
                         [('pool',100,'pool'),('coast',50,'coast'),('inherited',50,'coast')])
        self.assertEqual(self.send('scope',scope='late',parent='pool')['status'],'topology_frozen')
        self.assertEqual(self.hold('internal',1,tenant='coast')['status'],'leaf_entitlement_required')

    def test_book_rejects_overbooked_protection_and_can_be_repaired(self):
        decision = self.fixture('grant-failure','grant')[-1]
        self.assertEqual((decision['status'],decision['required']),('protection_overbooked',12))
        self.assertEqual(self.rows('epochs')[0]['state'],'staged')
        self.send('grant',epoch=1,scope='b',cap=8,protected=4,borrow_cap=0)
        self.assertEqual(self.send('activate',epoch=1,at=0)['status'],'epoch_activated')
        self.assertEqual(self.send('grant',epoch=1,scope='a',cap=8,protected=0,borrow_cap=0)['status'],
                         'grant_book_unavailable')

    def test_epoch_grant_must_fit_parent_and_pool_is_required(self):
        self.send('scope',scope='pool')
        self.send('scope',scope='leaf',parent='pool')
        self.send('epoch',epoch=1,starts=0)
        self.assertEqual(self.send('activate',epoch=1,at=0)['status'],'pool_grant_required')
        self.send('grant',epoch=1,scope='pool',cap=10,protected=0,borrow_cap=0)
        self.send('grant',epoch=1,scope='leaf',cap=11,protected=0,borrow_cap=0)
        self.assertEqual(self.send('activate',epoch=1,at=0)['scope'],'leaf')
        self.assertEqual(self.send('epoch',epoch=3,starts=30)['status'],'epoch_order_conflict')

    def test_weighted_pledges_split_at_each_nested_level(self):
        self.setup_rights()
        result = self.fixture('reserve-normal','reserve')[-1]
        self.assertEqual(result['status'],'reserved')
        vector = [(x['scope'],x['payer'],x['units']) for x in result['charges']]
        self.assertEqual(vector,[('pool','pool',15),('region','region',11),('region','coast',1),
                                ('region','lake',3),('app','app',6),('app','peer-a',3),('app','peer-b',6)])
        self.assertEqual(self.balance(1,'peer-b')['charged'],6)

    def test_failed_nested_reservation_never_charges_ancestor(self):
        self.setup_rights()
        outcomes = self.fixture('reserve-failure','reserve')
        self.assertEqual([r['status'] for r in outcomes],['pledge_scope_invalid','reservation_denied'])
        self.assertEqual(outcomes[-1]['scope'],'region')
        self.assertEqual(self.rows('charges'),[])
        self.assertEqual(self.rows('holds'),[])

    def test_protected_sibling_can_still_use_its_floor_after_borrowing(self):
        self.setup_rights()
        self.fixture('reserve-normal','reserve')
        allowed = self.hold('peer-floor',3,units=5,tenant='peer-b',burst=False)
        self.assertEqual(allowed['status'],'reserved')
        denied = self.hold('peer-over',4,units=4,tenant='peer-b',burst=False)
        self.assertEqual(denied['status'],'reservation_denied')
        self.assertEqual(denied['scope'],'region')
        self.assertEqual(self.balance(1,'peer-b')['own'],5)

    def test_pledge_expiry_or_revocation_fences_only_new_loans(self):
        self.setup_rights()
        self.fixture('reserve-normal','reserve')
        record = self.send('revoke',epoch=1,donor='peer-b',borrower='app',at=3)
        self.assertEqual(record['status'],'pledge_revoked')
        self.assertEqual(self.balance(1,'peer-b')['charged'],6)
        self.assertEqual(self.hold('late',19,units=1)['status'],'reservation_denied')
        self.assertEqual(self.read('index',20,0)['status'],'meter_recorded')

    def test_path_hierarchy_and_pledges_enable_same_call_after_denial(self):
        self.setup_rights()
        first = self.hold('original',1)
        self.assertEqual((first['status'],first['scope'],first['sibling_floor']),('reservation_denied','region',9))
        for donor,borrower,weight in [('coast','region',1),('lake','region',3),('peer-a','app',1),('peer-b','app',2)]:
            self.send('pledge',epoch=1,donor=donor,borrower=borrower,cap=15,weight=weight,starts=1,expires=19)
        self.reopen()
        self.assertEqual(self.hold('original',2)['status'],'reserved')
        self.assertEqual(self.balance(1,'app')['borrowed'],9)
        self.compare_fresh_replay()

    def test_path_epoch_roll_retains_loan_lineage_until_late_refund(self):
        self.setup_rights()
        self.fixture('reserve-normal','reserve')
        rolled = self.revise()
        self.assertEqual(rolled['carry_units_by_level'],45)
        self.assertEqual(self.balance(2,'peer-b')['charged'],6)
        self.assertEqual(self.hold('new',21,6,epoch=2)['status'],'reservation_denied')
        self.assertEqual(self.hold('stale',21,1,epoch=1)['status'],'reservation_epoch_fenced')
        self.reopen()
        self.read('index',22,3)
        self.read('worker',23,4)
        receipt = self.finalize(24)
        self.assertEqual((receipt['epoch'],receipt['active_epoch'],receipt['units'],receipt['carry_released']),
                         (1,2,7,45))
        self.assertEqual(self.balance(1,'pool')['charged'],7)
        self.assertEqual(self.balance(2,'pool')['charged'],0)
        self.assertEqual(self.hold('new',25,6,epoch=2)['status'],'reserved')
        self.compare_fresh_replay()

    def test_path_meter_revision_releases_donor_and_parent_after_overrun(self):
        self.setup_rights()
        self.fixture('reserve-normal','reserve')
        self.assertEqual(self.read('index',18,13)['status'],'meter_recorded')
        self.assertEqual(self.finalize(18)['missing'],['worker'])
        self.read('worker',19,4)
        self.assertEqual(self.finalize(19)['status'],'meter_overrun')
        self.assertEqual(self.balance(1,'pool')['charged'],15)
        self.reopen()
        self.assertEqual(self.read('index',20,3,rev=3)['status'],'meter_revision_fenced')
        self.read('index',20,3,rev=2)
        receipt = self.finalize(21)
        self.assertEqual(receipt['units'],7)
        self.assertEqual(self.balance(1,'peer-a')['charged'],0)
        self.assertEqual(self.balance(1,'peer-b')['charged'],1)
        self.assertEqual(self.balance(1,'region')['charged'],7)
        self.assertEqual(self.finalize(22)['status'],'already_reconciled')
        self.compare_fresh_replay()

    def test_expired_hold_stays_reserved_until_zero_evidence(self):
        self.setup_rights()
        self.hold('hold-a',2,4,expires=20)
        self.assertEqual(self.send('expire',hold='hold-a',at=20)['status'],'expired_awaiting_meter')
        self.assertEqual(self.finalize(21)['missing'],['index','worker'])
        self.assertEqual(self.balance(1,'pool')['charged'],4)
        self.assertEqual(self.read('index',22,0,measured=20)['status'],'meter_hold_fenced')
        self.read('index',22,0)
        self.read('worker',23,0)
        self.assertEqual(self.finalize(23)['units'],0)
        self.assertEqual(self.balance(1,'pool')['charged'],0)

    def test_meter_requires_bound_lane_and_final_revision(self):
        self.setup_rights()
        self.hold('hold-a',2,4)
        self.assertEqual(self.read('invalid',18,3)['status'],'meter_not_bound')
        self.read('index',19,1,final=False)
        self.read('worker',19,1)
        self.assertEqual(self.finalize(20)['missing'],['index'])
        self.read('index',21,2,rev=2)
        self.assertEqual(self.read('index',22,1,rev=3,final=False)['status'],'meter_revision_fenced')
        self.assertEqual(self.finalize(22)['units'],3)
        self.assertEqual(self.read('index',24,1,rev=3)['status'],'meter_hold_fenced')

    def test_carry_survives_two_epochs_without_double_counting_active_balance(self):
        self.setup_rights()
        self.fixture('reserve-normal','reserve')
        self.revise()
        self.revise(3,30)
        self.assertEqual(self.balance(3,'pool')['charged'],15)
        self.assertEqual(len(self.rows('carry')),14)
        self.read('index',31,1)
        self.read('worker',32,1)
        self.assertEqual(self.finalize(33)['carry_released'],45)
        self.assertEqual({r['released'] for r in self.rows('carry')},{33})
        self.assertEqual(self.balance(3,'pool')['charged'],0)

    def test_refund_allocation_conserves_each_frozen_level(self):
        for owned,a,b in product(range(1,6),range(1,6),range(1,6)):
            parts = [{'scope':'own','payer':payer,'units':value}
                     for payer,value in [('own',owned),('a',a),('b',b)]]
            for used in range(owned+a+b+1):
                keep = consumption(parts,used)
                self.assertEqual(sum(keep.values()),used)
                self.assertEqual(keep['own'],min(owned,used))
                self.assertTrue(all(0<=keep[p['payer']]<=p['units'] for p in parts))

    def test_partial_writes_rollback_entire_multilevel_hold(self):
        self.setup_rights()
        self.interrupt('hold_meters')
        with self.assertRaises(sqlite3.IntegrityError):
            self.hold('partial',1,4)
        self.assertEqual(self.rows('holds'),[])
        self.assertEqual(self.rows('charges'),[])
        self.reopen()
        self.assertEqual(self.hold('partial',1,4)['status'],'reserved')
        self.compare_fresh_replay()

    def test_reconciliation_write_failure_does_not_release_any_carry(self):
        self.setup_rights()
        self.fixture('reserve-normal','reserve')
        self.revise()
        self.read('index',22,3)
        self.read('worker',23,4)
        self.interrupt('reconciliations')
        with self.assertRaises(sqlite3.IntegrityError):
            self.finalize(24)
        self.assertEqual({r['released'] for r in self.rows('carry')},{None})
        self.assertEqual({r['refund'] for r in self.rows('charges')},{0})
        self.reopen()
        self.assertEqual(self.finalize(24)['status'],'reconciled')
        self.compare_fresh_replay()

    def test_concurrent_leaf_holds_cannot_overspend_same_entitlement(self):
        self.setup_rights()
        barrier = Barrier(2)
        def reserve(hold):
            with open_ledger(self.path) as ledger:
                barrier.wait(timeout=10)
                raw = json.dumps({'id':hold,'op':'reserve','data':dict(hold=hold,tenant='app',epoch=1,
                                 at=1,expires=20,units=4,burst=False,meters=['index'])}).encode()
                return ledger.apply(raw)['status']
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(reserve,['left','right']))
        self.assertCountEqual(outcomes,['reserved','reservation_denied'])
        self.assertEqual(self.balance(1,'app')['charged'],4)
        self.compare_fresh_replay()

    def test_normal_and_corrective_settlement_fixtures(self):
        self.setup_rights()
        self.fixture('reserve-normal','reserve')
        self.assertEqual(self.fixture('settle-failure','settle')[-1]['units'],7)
        with open_ledger(self.root/'second.sqlite') as fresh:
            for filename,group in [('grant-normal','grant'),('reserve-normal','reserve'),('settle-normal','settle')]:
                from tenantquota.store import records
                from support import ROOT
                outcomes = [fresh.apply(raw,group) for _,raw in records(ROOT/'fixtures'/f'{filename}.jsonl')]
            self.assertEqual(outcomes[-1]['units'],7)

    def test_demo_replays_raw_business_refusals_and_recovery(self):
        outcomes = self.fixture('demo')
        self.assertIn('meter_overrun',[r['status'] for r in outcomes])
        self.assertIn('reconciled',[r['status'] for r in outcomes])
        self.assertEqual(outcomes[-2]['charged'],7)
        self.assertEqual(outcomes[-1]['charged'],6)
        self.assertEqual(self.compare_fresh_replay(),outcomes)
