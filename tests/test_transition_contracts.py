import json

from tenantquota import open_ledger
from tenantquota.store import records
from support import ROOT, Scenario


def command(key, op, **data):
    return json.dumps({'id':key,'op':op,'data':data}).encode()


class TransitionContracts(Scenario):
    def test_same_successor_request_needs_independent_successor_funding_pledge(self):
        raw = command('new-hold','reserve',hold='new',tenant='app',epoch=2,at=21,expires=50,
                      units=6,burst=True,meters=['index','worker'])
        def execute(path, funded):
            with open_ledger(path) as book:
                for _,entry in records(ROOT/'fixtures'/'demo.jsonl'):
                    data = json.loads(entry)
                    if data['data'].get('hold') == 'blocked-by-carry':
                        break
                    if data['op'] == 'grant' and data['data']['epoch'] == 2 and data['data']['scope'] == 'region':
                        data['data']['borrow_cap'] = 6
                        entry = json.dumps(data).encode()
                    if data['op'] == 'grant' and data['data']['epoch'] == 2 and data['data']['scope'] == 'app':
                        data['data']['cap'] = 12
                        entry = json.dumps(data).encode()
                    book.apply(entry)
                if funded:
                    receipt = book.apply(command('new-pledge','pledge',epoch=2,donor='coast',borrower='region',
                                                 cap=6,weight=1,starts=20,expires=35))
                    self.assertEqual(receipt['status'],'pledge_recorded')
                decision = book.apply(raw)
                self.assertTrue(book.audit()['verified'])
                return decision,book.snapshot()
        denied, original = execute(self.path,False)
        funded, alternate = execute(self.root/'funded.sqlite',True)
        self.assertEqual((denied['status'],denied['scope']),('reservation_denied','region'))
        self.assertEqual(funded['status'],'reserved')
        self.assertIn({'scope':'region','payer':'coast','units':6},funded['charges'])
        self.assertEqual(original['carry'],alternate['carry'])
        self.assertEqual({r['epoch'] for r in alternate['pledges']},{1,2})

