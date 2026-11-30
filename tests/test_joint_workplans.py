from support import Scenario


class JointPlanTests(Scenario):
    def setup_plan(self, b_cap=2):
        for name in ('pool','A','B','C'):
            self.send('scope',scope=name,parent=None if name=='pool' else 'pool')
        self.send('epoch',epoch=1,starts=0)
        for name,cap in [('pool',5),('A',2),('B',b_cap),('C',2)]:
            self.send('grant',epoch=1,scope=name,cap=cap,protected=0,borrow_cap=0)
        self.send('activate',epoch=1,at=0)
        self.fund('ordinary-B','B',1)
        self.send('work-create',work='other',owner='other-owner',worker='other-worker',epoch=1,units=1,choices=['B','C'])
        self.send('work-fix',work='other',actor='other-owner',branch='B')
        self.send('work-issue',work='other',actor='other-owner',hold='ordinary-B',permit='other-permit',at=1)
        self.send('work-create',work='W1',owner='demand',worker='exec1',epoch=1,units=1,choices=['A','B'])
        self.send('work-create',work='W2',owner='demand',worker='exec2',epoch=1,units=1,choices=['B','C'])
        self.assertEqual(self.send('work-plan-create',plan='P',actor='demand',works=['W1','W2'],
                                  scenarios=[{'W1':'A','W2':'B'},{'W1':'B','W2':'C'}])['status'],'joint_plan_created')

    def fund(self,hold,tenant,at):
        return self.send('reserve',hold=hold,tenant=tenant,epoch=1,at=at,expires=100,units=1,burst=False,meters=['actual'])

    def test_joint_exclusivity_is_not_an_independent_quota_limit(self):
        self.setup_plan(b_cap=3)
        self.send('work-fix',work='W1',actor='demand',branch='B')
        self.assertEqual(self.fund('W1-B','B',2)['status'],'reserved')
        self.send('work-issue',work='W1',actor='demand',hold='W1-B',permit='p1',at=2)
        self.assertEqual(self.fund('otherwise-funded-W2-B','B',2)['status'],'reserved')
        self.assertEqual(self.send('work-fix',work='W2',actor='demand',branch='B')['status'],'work_joint_choice_conflict')
        self.assertEqual(self.send('work-issue',work='W2',actor='demand',hold='otherwise-funded-W2-B',permit='p2',at=2)['status'],'work_fixed_choice_required')
        self.assertEqual(self.send('work-plan-view',plan='P')['compatible'],[1])
        self.assertTrue(self.ledger.audit()['verified'])

    def test_a_committed_prefix_is_enforced_by_actual_effects(self):
        self.setup_plan()
        self.send('work-fix',work='W1',actor='demand',branch='A')
        self.fund('h1','A',2)
        self.send('work-issue',work='W1',actor='demand',hold='h1',permit='p1',at=2)
        self.assertEqual(self.send('work-execute',permit='p1',worker='exec1',branch='B',receipt='wrong',at=3)['status'],'work_execution_not_permitted')
        self.send('work-execute',permit='p1',worker='exec1',branch='A',receipt='e1',at=3)
        self.assertEqual(self.send('work-fix',work='W2',actor='demand',branch='C')['status'],'work_joint_choice_conflict')
        self.send('work-fix',work='W2',actor='demand',branch='B')
        self.fund('h2','B',3)
        self.send('work-issue',work='W2',actor='demand',hold='h2',permit='p2',at=4)
        self.send('work-execute',permit='p2',worker='exec2',branch='B',receipt='e2',at=5)
        self.assertEqual(self.rows('leaf_effects'),[{'leaf':'A','units':1},{'leaf':'B','units':1}])
        self.compare_fresh_replay()
        self.ledger.db.execute("UPDATE joint_work_plans SET scenarios='[]'")
        self.assertFalse(self.ledger.audit()['verified'])

    def test_zero_quota_consumption_does_not_reopen_an_excluded_joint_plan(self):
        self.setup_plan()
        self.send('work-fix',work='W1',actor='demand',branch='A')
        self.fund('h1','A',2)
        self.send('work-issue',work='W1',actor='demand',hold='h1',permit='p1',at=2)
        self.send('reading',hold='h1',meter='actual',revision=1,units=0,measured=3,arrived=3,final=True)
        self.send('finalize',hold='h1',at=4)
        self.assertEqual(self.send('work-plan-view',plan='P')['compatible'],[0])
        self.assertEqual(self.send('work-fix',work='W2',actor='demand',branch='C')['status'],'work_joint_choice_conflict')
        self.assertEqual(self.send('work-execute',permit='p1',worker='exec1',branch='A',receipt='late',at=5)['status'],'work_execution_funding_fenced')
        self.assertTrue(self.ledger.audit()['verified'])

    def test_only_the_demand_owner_can_fix_the_joint_route(self):
        self.setup_plan()
        self.assertEqual(self.send('work-plan-fix',plan='P',actor='quota-admin',scenario=0)['status'],'joint_plan_owner_required')
        self.assertEqual(self.send('work-plan-view',plan='P')['compatible'],[0,1])
        self.assertEqual(self.send('work-plan-fix',plan='P',actor='demand',scenario=0)['status'],'joint_plan_fixed')
        self.assertEqual(self.send('work-plan-view',plan='P')['compatible'],[0])
        self.assertEqual(self.send('work-fix',work='W1',actor='demand',branch='B')['status'],'work_choice_frozen')
        self.assertTrue(self.ledger.audit()['verified'])
