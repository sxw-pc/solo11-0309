from support import Scenario


class WorkOrderTests(Scenario):
    def setup_book(self):
        for name, parent in [('pool', None), ('A', 'pool'), ('B', 'pool')]:
            self.assertEqual(self.send('scope', scope=name, parent=parent)['status'], 'scope_registered')
        self.send('epoch', epoch=1, starts=0)
        for name, cap in [('pool', 4), ('A', 2), ('B', 2)]:
            self.send('grant', epoch=1, scope=name, cap=cap, protected=0, borrow_cap=0)
        self.send('activate', epoch=1, at=0)
        self.send('work-create', work='W', owner='owner', worker='executor', epoch=1, units=1, choices=['A', 'B'])

    def fund(self, hold, tenant, at=1):
        return self.send('reserve', hold=hold, tenant=tenant, epoch=1, at=at, expires=50, units=1, burst=False, meters=['actual'])

    def test_fixed_choice_is_enforced_by_real_executor(self):
        self.setup_book()
        self.send('work-fix', work='W', actor='owner', branch='A')
        self.assertEqual(self.fund('hA', 'A')['status'], 'reserved')
        self.send('work-issue', work='W', actor='owner', hold='hA', permit='pA', at=2)
        bad=self.send('work-execute', permit='pA', worker='executor', branch='B', receipt='wrong', at=3)
        self.assertEqual(bad['status'], 'work_execution_not_permitted')
        self.assertEqual(self.rows('leaf_effects'), [])
        good=self.send('work-execute', permit='pA', worker='executor', branch='A', receipt='right', at=3)
        self.assertEqual(good['status'], 'work_executed')
        self.assertEqual(self.rows('leaf_effects'), [{'leaf': 'A', 'units': 1}])
        self.assertTrue(self.ledger.audit()['verified'])

    def test_order_is_not_a_pair_of_independent_branch_permissions(self):
        self.setup_book()
        self.fund('hA', 'A')
        self.fund('hB', 'B')
        self.assertEqual(self.send('work-issue', work='W', actor='owner', hold='hA', permit='early', at=2)['status'], 'work_fixed_choice_required')
        self.send('work-fix', work='W', actor='owner', branch='A')
        self.assertEqual(self.send('work-fix', work='W', actor='owner', branch='B')['status'], 'work_choice_frozen')
        self.assertEqual(self.send('work-issue', work='W', actor='owner', hold='hB', permit='badB', at=2)['status'], 'work_funding_mismatch')
        self.send('work-issue', work='W', actor='owner', hold='hA', permit='pA', at=2)
        self.assertEqual(self.send('work-issue', work='W', actor='owner', hold='hB', permit='pB', at=2)['status'], 'work_fixed_choice_required')
        self.assertTrue(self.ledger.audit()['verified'])

    def test_zero_usage_refund_does_not_reset_a_cancelled_choice(self):
        self.setup_book()
        self.send('work-fix', work='W', actor='owner', branch='A')
        self.fund('hA', 'A')
        self.send('work-issue', work='W', actor='owner', hold='hA', permit='pA', at=2)
        self.send('work-cancel', work='W', actor='owner')
        self.send('reading', hold='hA', meter='actual', revision=1, units=0, measured=3, arrived=3, final=True)
        self.assertEqual(self.send('finalize', hold='hA', at=4)['status'], 'reconciled')
        self.assertEqual(self.send('work-fix', work='W', actor='owner', branch='B')['status'], 'work_choice_frozen')
        self.assertEqual(self.send('work-execute', permit='pA', worker='executor', branch='A', receipt='late', at=5)['status'], 'work_execution_fenced')
        self.assertEqual(self.rows('leaf_effects'), [])
        self.assertTrue(self.ledger.audit()['verified'])

    def test_effect_is_once_and_tampering_is_audited(self):
        self.setup_book()
        self.send('work-fix', work='W', actor='owner', branch='A')
        self.fund('hA', 'A')
        self.send('work-issue', work='W', actor='owner', hold='hA', permit='pA', at=2)
        self.send('work-execute', permit='pA', worker='executor', branch='A', receipt='first', at=3)
        self.assertEqual(self.send('work-execute', permit='pA', worker='executor', branch='A', receipt='second', at=4)['status'], 'work_execution_fenced')
        self.assertEqual(len(self.rows('work_effects')), 1)
        self.compare_fresh_replay()
        self.ledger.db.execute('DELETE FROM work_effects')
        self.assertFalse(self.ledger.audit()['verified'])
