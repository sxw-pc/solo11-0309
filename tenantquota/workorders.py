"""Irreversible one-of work-order facts, separate from quota amounts."""
from . import grants
from .domain import Invalid, identity, integer, result, row
from .store import encode, decode

SCHEMA = """
CREATE TABLE IF NOT EXISTS oneof_orders(
 work TEXT PRIMARY KEY,owner TEXT NOT NULL,worker TEXT NOT NULL,epoch INTEGER NOT NULL,
 units INTEGER NOT NULL,choices TEXT NOT NULL,chosen TEXT,state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS work_permits(
 permit TEXT PRIMARY KEY,work TEXT NOT NULL UNIQUE REFERENCES oneof_orders(work),
 hold TEXT NOT NULL UNIQUE REFERENCES holds(hold),branch TEXT NOT NULL,worker TEXT NOT NULL,issued INTEGER NOT NULL
);
"""


def order(db, work):
    identity(work)
    item = row(db, 'SELECT * FROM oneof_orders WHERE work=?', work)
    if not item:
        raise Invalid('unknown work order')
    return item


def create(db, work, owner, worker, epoch, units, choices):
    for value in (work, owner, worker):
        identity(value)
    integer(epoch, 'epoch', 1)
    integer(units, 'units', 1, 10000)
    if not isinstance(choices, list) or not 2 <= len(choices) <= 4:
        raise Invalid('work order needs 2-4 alternatives')
    choices = sorted(identity(x) for x in choices)
    if len(set(choices)) != len(choices):
        raise Invalid('duplicate work choice')
    rights = grants.effective(db, epoch)
    if any(x not in rights or row(db, 'SELECT 1 FROM scopes WHERE parent=?', x) for x in choices):
        return result('work_leaf_choice_required', work=work)
    if row(db, 'SELECT 1 FROM oneof_orders WHERE work=?', work):
        raise Invalid('work identity already bound')
    db.execute("INSERT INTO oneof_orders VALUES(?,?,?,?,?,?,NULL,'draft')",
               (work, owner, worker, epoch, units, encode(choices)))
    return result('work_created', work=work, choices=choices)


def fix(db, work, actor, branch):
    item = order(db, work)
    identity(branch)
    if actor != item['owner']:
        return result('work_owner_required', work=work)
    if item['state'] != 'draft' or item['chosen'] is not None:
        return result('work_choice_frozen', work=work, chosen=item['chosen'])
    if branch not in decode(item['choices']):
        return result('work_choice_outside_contract', work=work)
    from .workplans import choice_allowed
    if not choice_allowed(db, work, branch):
        return result("work_joint_choice_conflict", work=work, branch=branch)
    db.execute("UPDATE oneof_orders SET chosen=?,state='fixed' WHERE work=?", (branch, work))
    return result('work_choice_fixed', work=work, branch=branch)


def issue(db, work, actor, hold, permit, at):
    item = order(db, work)
    identity(hold)
    identity(permit)
    integer(at, 'at')
    if actor != item['owner']:
        return result('work_owner_required', work=work)
    if item['state'] != 'fixed':
        return result('work_fixed_choice_required', work=work)
    funding = row(db, 'SELECT * FROM holds WHERE hold=?', hold)
    if not funding or funding['state'] != 'open' or (
        funding['tenant'], funding['epoch'], funding['requested']) != (
            item['chosen'], item['epoch'], item['units']) or not funding['opened'] <= at < funding['expires']:
        return result('work_funding_mismatch', work=work)
    if row(db, 'SELECT 1 FROM work_permits WHERE permit=? OR work=? OR hold=?', permit, work, hold):
        return result('work_permit_already_bound', work=work)
    if not grants.advance(db, at):
        return result('work_time_regressed', work=work)
    db.execute('INSERT INTO work_permits VALUES(?,?,?,?,?,?)',
               (permit, work, hold, item['chosen'], item['worker'], at))
    db.execute("UPDATE oneof_orders SET state='permitted' WHERE work=?", (work,))
    return result('work_permit_issued', permit=permit, work=work, branch=item['chosen'])


def cancel(db, work, actor):
    item = order(db, work)
    if actor != item['owner']:
        return result('work_owner_required', work=work)
    member = row(db, 'SELECT plan FROM joint_work_members WHERE work=?', work)
    if member:
        return result('joint_plan_cancellation_required', work=work, plan=member['plan'])
    if item['state'] not in ('draft', 'fixed', 'permitted'):
        return result('work_cancellation_fenced', work=work)
    db.execute("UPDATE oneof_orders SET state='cancelled' WHERE work=?", (work,))
    return result('work_cancelled', work=work, chosen=item['chosen'], quota_released=False)


OPERATIONS = {'work-create': create, 'work-fix': fix, 'work-issue': issue, 'work-cancel': cancel}
