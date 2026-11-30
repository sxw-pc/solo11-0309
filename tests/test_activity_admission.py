import hashlib
from support import Scenario
from tenantquota.admission import hypergeom_upper
from tenantquota.store import encode

class ActivityAdmission(Scenario):
    def commitment(self, values):
        return hashlib.sha256(encode(sorted(values)).encode()).hexdigest()

    def setup_activity(self, sample_size=8, observed=None, max_active=2):
        self.send('scope',scope='pool')
        self.send('scope',scope='app',parent='pool')
        self.send('epoch',epoch=1,starts=0)
        for scope in ('pool','app'):
            self.send('grant',epoch=1,scope=scope,cap=2,protected=0,borrow_cap=0)
        self.send('activate',epoch=1,at=0)
        self.assertEqual(self.send('activity_domain',domain='active',owner='owner',sampler='sampler',universe=['u'+str(i) for i in range(8)])['status'],'activity_domain_registered')
        self.send('activity_source',domain='active',owner='owner',source='west',operator='collector')
        values=['u0','u1'] if observed is None else observed
        self.send('activity_commit',domain='active',source='west',operator='collector',version=1,commitment=self.commitment(values))
        self.send('activity_cut',cut='cut1',domain='active',sampler='sampler',sizes={'west':sample_size},draw=['u'+str(i) for i in range(8)],risk_num=1,risk_den=16)
        self.send('activity_bind',tenant='app',domain='active',source='west',owner='owner',max_active=max_active)
        return values

    def reserve(self, name, units=1, qualification='q1'):
        return self.send('reserve',hold=name,tenant='app',epoch=1,at=1,expires=50,units=units,burst=False,meters=['meter'],qualification=qualification)

    def test_census_qualification_does_not_create_hard_capacity(self):
        values=self.setup_activity()
        self.send('activity_report',cut='cut1',source='west',operator='collector',selected=values,proof='report1')
        q=self.send('activity_qualify',qualification='q1',tenant='app',cut='cut1')
        self.assertEqual((q['status'],q['upper_bound']),('activity_qualified',2))
        self.assertEqual(self.reserve('hold1',2)['status'],'reserved')
        self.assertEqual(self.reserve('hold2')['status'],'reservation_denied')
        self.assertTrue(self.ledger.audit()['verified'])

    def test_population_change_invalidates_current_use_not_past_hold(self):
        values=self.setup_activity()
        self.send('activity_report',cut='cut1',source='west',operator='collector',selected=values,proof='report1')
        self.send('activity_qualify',qualification='q1',tenant='app',cut='cut1')
        self.assertEqual(self.reserve('hold1')['status'],'reserved')
        self.send('activity_commit',domain='active',source='west',operator='collector',version=2,commitment=self.commitment(['u0','u1','u7']))
        self.assertEqual(self.reserve('hold2')['status'],'activity_qualification_required')
        self.assertEqual(len(self.rows('holds')),1)
        self.assertTrue(self.rows('activity_qualifications')[0]['eligible'])
        self.reopen()
        self.assertEqual(self.reserve('hold3')['status'],'activity_qualification_required')
        self.assertTrue(self.ledger.audit()['verified'])

    def test_fixed_sample_exact_tail_and_no_draw_reset(self):
        self.setup_activity(sample_size=4,observed=[],max_active=3)
        self.send('activity_report',cut='cut1',source='west',operator='collector',selected=[],proof='empty-report')
        q=self.send('activity_qualify',qualification='q1',tenant='app',cut='cut1')
        self.assertEqual(q['upper_bound'],3)
        self.assertEqual(hypergeom_upper(8,8,2,1,16),2)
        again=self.send('activity_cut',cut='cut2',domain='active',sampler='sampler',sizes={'west':4},draw=list(reversed(['u'+str(i) for i in range(8)])),risk_num=1,risk_den=16)
        self.assertEqual(again['status'],'activity_draw_already_frozen')
        self.assertEqual(self.reserve('legitimate')['status'],'reserved')
        self.assertTrue(self.ledger.audit()['verified'])

    def test_report_needs_source_role_and_actual_draw_scope(self):
        self.setup_activity(sample_size=4,observed=[])
        wrong=self.send('activity_report',cut='cut1',source='west',operator='other',selected=[],proof='p0')
        self.assertEqual(wrong['status'],'activity_operator_required')
        outside=self.send('activity_report',cut='cut1',source='west',operator='collector',selected=['u7'],proof='p1')
        self.assertEqual(outside['status'],'activity_sample_outside_draw')
        self.assertEqual(self.rows('activity_reports'),[])
        self.assertEqual(self.reserve('blocked')['status'],'activity_qualification_required')
        self.assertTrue(self.ledger.audit()['verified'])

    def test_same_population_cannot_get_new_version_or_sample(self):
        values=self.setup_activity()
        duplicate=self.send('activity_commit',domain='active',source='west',operator='collector',version=2,commitment=self.commitment(values))
        self.assertEqual(duplicate['status'],'activity_snapshot_already_committed')
        self.assertEqual(len(self.rows('activity_commits')),1)
        self.assertTrue(self.ledger.audit()['verified'])

    def test_qualification_waits_for_frozen_complete_report(self):
        self.setup_activity(sample_size=8,observed=['u0','u1','u2'],max_active=2)
        self.assertEqual(self.send('activity_qualify',qualification='q0',tenant='app',cut='cut1')['status'],'activity_sample_pending')
        self.send('activity_report',cut='cut1',source='west',operator='collector',selected=['u0','u1','u2'],proof='complete')
        q=self.send('activity_qualify',qualification='q1',tenant='app',cut='cut1')
        self.assertEqual((q['status'],q['upper_bound']),('activity_gate_pending',3))
        self.assertEqual(self.reserve('denied')['status'],'activity_qualification_required')
        self.assertTrue(self.ledger.audit()['verified'])

    def test_census_matches_precommitted_digest(self):
        self.setup_activity()
        changed=self.send('activity_report',cut='cut1',source='west',operator='collector',selected=['u0'],proof='changed-census')
        self.assertEqual(changed['status'],'activity_census_commitment_mismatch')
        self.assertEqual(self.rows('activity_reports'),[])

    def test_first_version_has_no_joint_population_contract(self):
        self.setup_activity()
        self.send('activity_source',domain='active',owner='owner',source='east',operator='second')
        self.send('activity_commit',domain='active',source='east',operator='second',version=1,commitment=self.commitment(['u2']))
        joint=self.send('activity_cut',cut='joint',domain='active',sampler='sampler',sizes={'west':4,'east':8},draw=['u'+str(i) for i in range(8)],risk_num=1,risk_den=16)
        self.assertEqual(joint['status'],'activity_joint_scope_not_supported')
        self.assertTrue(self.ledger.audit()['verified'])
