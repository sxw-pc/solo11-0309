"""A local executor actually enforces the issued one-of branch; no real work is launched."""
from . import grants
from .domain import identity, integer, result, row
from .workorders import order

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_effects(
 receipt TEXT PRIMARY KEY,work TEXT NOT NULL UNIQUE REFERENCES oneof_orders(work),
 permit TEXT NOT NULL REFERENCES work_permits(permit),branch TEXT NOT NULL,units INTEGER NOT NULL,at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS leaf_effects(leaf TEXT PRIMARY KEY,units INTEGER NOT NULL);
"""


def execute(db, permit, worker, branch, receipt, at):
    for value in (permit, worker, branch, receipt):
        identity(value)
    integer(at, 'at')
    token = row(db, 'SELECT * FROM work_permits WHERE permit=?', permit)
    if not token or worker != token['worker'] or branch != token['branch']:
        return result('work_execution_not_permitted', permit=permit)
    item = order(db, token['work'])
    if item['state'] != 'permitted' or item['chosen'] != branch:
        return result('work_execution_fenced', work=item['work'])
    from .workplans import choice_allowed
    if not choice_allowed(db, item['work'], branch):
        return result('work_joint_execution_fenced', work=item['work'])
    funding = row(db, 'SELECT * FROM holds WHERE hold=?', token['hold'])
    if funding['state'] != 'open' or not token['issued'] <= at < funding['expires'] or not grants.advance(db, at):
        return result('work_execution_funding_fenced', work=item['work'])
    if row(db, 'SELECT 1 FROM work_effects WHERE receipt=? OR work=?', receipt, item['work']):
        return result('work_effect_already_recorded', work=item['work'])
    db.execute('INSERT INTO work_effects VALUES(?,?,?,?,?,?)',
               (receipt, item['work'], permit, branch, item['units'], at))
    db.execute('INSERT INTO leaf_effects VALUES(?,?) ON CONFLICT(leaf) DO UPDATE SET units=units+excluded.units',
               (branch, item['units']))
    db.execute("UPDATE oneof_orders SET state='executed' WHERE work=?", (item['work'],))
    return result('work_executed', work=item['work'], branch=branch, units=item['units'], receipt=receipt)


OPERATIONS = {'work-execute': execute}
