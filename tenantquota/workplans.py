"""Demand-owner authored joint work plans; alternatives are complete correlated maps."""
from .domain import Invalid, identity, integer, result, row
from .store import encode, decode

SCHEMA = """
CREATE TABLE IF NOT EXISTS joint_work_plans(plan TEXT PRIMARY KEY,owner TEXT NOT NULL,scenarios TEXT NOT NULL,state TEXT NOT NULL,fixed INTEGER);
CREATE TABLE IF NOT EXISTS joint_work_members(work TEXT PRIMARY KEY REFERENCES oneof_orders(work),plan TEXT NOT NULL REFERENCES joint_work_plans(plan));
"""


def members(db, plan):
    return db.execute('SELECT w.* FROM oneof_orders w JOIN joint_work_members m USING(work) WHERE m.plan=? ORDER BY w.work',(plan,)).fetchall()


def compatible(db, plan, candidate_work=None, candidate_branch=None):
    item=row(db,'SELECT * FROM joint_work_plans WHERE plan=?',plan)
    if not item or item['state']=='cancelled':
        return []
    chosen={w['work']:w['chosen'] for w in members(db,plan) if w['chosen'] is not None}
    if candidate_work is not None:
        chosen[candidate_work]=candidate_branch
    schemes=decode(item['scenarios'])
    allowed=[item['fixed']] if item['fixed'] is not None else range(len(schemes))
    return [i for i in allowed if all(schemes[i].get(w)==branch for w,branch in chosen.items())]


def choice_allowed(db, work, branch):
    item=row(db,'SELECT plan FROM joint_work_members WHERE work=?',work)
    return item is None or bool(compatible(db,item['plan'],work,branch))


def create(db, plan, actor, works, scenarios):
    identity(plan)
    identity(actor)
    if not isinstance(works,list) or not 2<=len(works)<=4 or len(set(works))!=len(works):
        raise Invalid('plan needs 2-4 distinct works')
    specs=[]
    for work in sorted(works):
        identity(work)
        item=row(db,'SELECT * FROM oneof_orders WHERE work=?',work)
        if not item or item['owner']!=actor or item['state']!='draft' or item['chosen'] is not None or row(db,'SELECT 1 FROM joint_work_members WHERE work=?',work):
            return result('joint_plan_work_unavailable',work=work)
        specs.append(item)
    if len(set(x['epoch'] for x in specs))!=1:
        return result('joint_plan_epoch_mismatch',plan=plan)
    if not isinstance(scenarios,list) or not 2<=len(scenarios)<=4:
        raise Invalid('plan needs 2-4 complete scenarios')
    for scheme in scenarios:
        if not isinstance(scheme,dict) or set(scheme)!=set(works) or any(scheme[x['work']] not in decode(x['choices']) for x in specs):
            raise Invalid('scenario must select one declared branch for every work')
    if len(set(encode(x) for x in scenarios))!=len(scenarios):
        raise Invalid('duplicate joint scenario')
    if row(db,'SELECT 1 FROM joint_work_plans WHERE plan=?',plan):
        raise Invalid('joint plan identity exists')
    db.execute("INSERT INTO joint_work_plans VALUES(?,?,?,'open',NULL)",(plan,actor,encode(scenarios)))
    db.executemany('INSERT INTO joint_work_members VALUES(?,?)',[(x['work'],plan) for x in specs])
    return result('joint_plan_created',plan=plan,scenarios=scenarios)


def fix(db, plan, actor, scenario):
    item=row(db,'SELECT * FROM joint_work_plans WHERE plan=?',plan)
    integer(scenario,'scenario')
    if not item or actor!=item['owner']:
        return result('joint_plan_owner_required',plan=plan)
    if item['state']!='open' or item['fixed'] is not None or scenario not in compatible(db,plan):
        return result('joint_plan_choice_fenced',plan=plan)
    scheme=decode(item['scenarios'])[scenario]
    for spec in members(db,plan):
        if spec['chosen'] is None:
            db.execute("UPDATE oneof_orders SET chosen=?,state='fixed' WHERE work=?",(scheme[spec['work']],spec['work']))
    db.execute("UPDATE joint_work_plans SET fixed=?,state='fixed' WHERE plan=?",(scenario,plan))
    return result('joint_plan_fixed',plan=plan,scenario=scenario)


def cancel(db, plan, actor):
    item=row(db,'SELECT * FROM joint_work_plans WHERE plan=?',plan)
    if not item or actor!=item['owner']:
        return result('joint_plan_owner_required',plan=plan)
    specs=members(db,plan)
    if item['state']=='cancelled' or any(x['state']=='executed' for x in specs):
        return result('joint_plan_cancellation_fenced',plan=plan)
    db.execute("UPDATE joint_work_plans SET state='cancelled' WHERE plan=?",(plan,))
    db.executemany("UPDATE oneof_orders SET state='cancelled' WHERE work=?",[(x['work'],) for x in specs])
    return result('joint_plan_cancelled',plan=plan)


def view(db, plan):
    item=row(db,'SELECT * FROM joint_work_plans WHERE plan=?',plan)
    if not item:
        return result('joint_plan_missing',plan=plan)
    return result('joint_plan_state',plan=plan,state=item['state'],fixed=item['fixed'],compatible=compatible(db,plan),
                  members=[{'work':x['work'],'chosen':x['chosen'],'state':x['state']} for x in members(db,plan)])


OPERATIONS={'work-plan-create':create,'work-plan-fix':fix,'work-plan-cancel':cancel,'work-plan-view':view}
