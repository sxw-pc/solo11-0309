"""Single-collector finite-population qualification before exact resource reservation."""
import json
from math import comb
from . import activity
from .domain import identity, integer, result, row

SCHEMA = """
CREATE TABLE IF NOT EXISTS activity_bindings(
 tenant TEXT PRIMARY KEY REFERENCES scopes(scope), domain TEXT NOT NULL,
 source TEXT NOT NULL, max_active INTEGER NOT NULL,
 FOREIGN KEY(domain,source) REFERENCES activity_sources(domain,source));
CREATE TABLE IF NOT EXISTS activity_qualifications(
 qualification TEXT PRIMARY KEY, tenant TEXT NOT NULL REFERENCES activity_bindings(tenant),
 cut TEXT NOT NULL REFERENCES activity_cuts(cut), source TEXT NOT NULL,
 upper_bound INTEGER NOT NULL, eligible INTEGER NOT NULL);
"""

def bind(db, tenant, domain, source, owner, max_active):
    for v in (tenant,domain,source,owner): identity(v)
    basis=row(db,'SELECT * FROM activity_domains WHERE domain=?',domain)
    if not basis or basis['owner']!=owner: return result('activity_owner_required',domain=domain)
    integer(max_active,'max_active',0,len(json.loads(basis['universe'])))
    if not row(db,'SELECT 1 FROM scopes WHERE scope=?',tenant) or not row(db,'SELECT 1 FROM activity_sources WHERE domain=? AND source=?',domain,source):
        return result('activity_binding_scope_missing',tenant=tenant)
    if row(db,'SELECT 1 FROM activity_bindings WHERE tenant=?',tenant): return result('activity_binding_exists',tenant=tenant)
    db.execute('INSERT INTO activity_bindings VALUES(?,?,?,?)',(tenant,domain,source,max_active))
    return result('activity_single_source_gate_bound',tenant=tenant,source=source)

def hypergeom_upper(population, sampled, observed, numerator, denominator):
    """Invert a fixed-draw lower tail; no asymptotics and no optional stopping."""
    scale=comb(population,sampled); upper=observed
    for active in range(observed,population+1):
        tail=sum(comb(active,j)*comb(population-active,sampled-j)
                 for j in range(observed+1)
                 if j<=active and 0<=sampled-j<=population-active)
        if denominator*tail>numerator*scale: upper=active
    return upper

def qualify(db, qualification, tenant, cut):
    for v in (qualification,tenant,cut): identity(v)
    binding=row(db,'SELECT * FROM activity_bindings WHERE tenant=?',tenant)
    record=activity.current_cut(db,cut)
    if not binding or not record or binding['domain']!=record['domain']:
        return result('activity_qualification_scope_changed',tenant=tenant)
    sample=row(db,'SELECT ids FROM activity_reports WHERE cut=? AND source=?',cut,binding['source'])
    if not sample: return result('activity_sample_pending',tenant=tenant)
    if row(db,'SELECT 1 FROM activity_qualifications WHERE qualification=?',qualification):
        return result('activity_qualification_bound',qualification=qualification)
    population=len(json.loads(row(db,'SELECT universe FROM activity_domains WHERE domain=?',binding['domain'])[0]))
    k=json.loads(record['sizes'])[binding['source']]
    upper=hypergeom_upper(population,k,len(json.loads(sample['ids'])),record['risk_num'],record['risk_den'])
    eligible=upper<=binding['max_active']
    db.execute('INSERT INTO activity_qualifications VALUES(?,?,?,?,?,?)',(qualification,tenant,cut,binding['source'],upper,eligible))
    return result('activity_qualified' if eligible else 'activity_gate_pending',qualification=qualification,upper_bound=upper)

def permits(db, tenant, qualification):
    binding=row(db,'SELECT * FROM activity_bindings WHERE tenant=?',tenant)
    if not binding: return True
    if qualification is None: return False
    q=row(db,'SELECT * FROM activity_qualifications WHERE qualification=? AND tenant=?',qualification,tenant)
    return bool(q and q['eligible'] and q['source']==binding['source'] and activity.current_cut(db,q['cut']) is not None)
