"""Committed collector snapshots and one coordinated finite-population sample draw."""
import json
import hashlib
from .domain import Invalid, identity, integer, result, row
from .store import encode

SCHEMA = """
CREATE TABLE IF NOT EXISTS activity_domains(
 domain TEXT PRIMARY KEY, owner TEXT NOT NULL, sampler TEXT NOT NULL, universe TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS activity_sources(
 domain TEXT NOT NULL REFERENCES activity_domains(domain), source TEXT NOT NULL,
 operator TEXT NOT NULL, PRIMARY KEY(domain,source));
CREATE TABLE IF NOT EXISTS activity_commits(
 domain TEXT NOT NULL, source TEXT NOT NULL, version INTEGER NOT NULL, commitment TEXT NOT NULL,
 PRIMARY KEY(domain,source,version), UNIQUE(domain,source,commitment),
 FOREIGN KEY(domain,source) REFERENCES activity_sources(domain,source));
CREATE TABLE IF NOT EXISTS activity_cuts(
 cut TEXT PRIMARY KEY, domain TEXT NOT NULL REFERENCES activity_domains(domain),
 versions TEXT NOT NULL, sizes TEXT NOT NULL, draw TEXT NOT NULL,
 risk_num INTEGER NOT NULL, risk_den INTEGER NOT NULL, UNIQUE(domain,versions));
CREATE TABLE IF NOT EXISTS activity_reports(
 cut TEXT NOT NULL REFERENCES activity_cuts(cut), source TEXT NOT NULL, ids TEXT NOT NULL,
 proof TEXT NOT NULL UNIQUE, PRIMARY KEY(cut,source));
"""

def ids(values):
    if not isinstance(values,list) or len(values)>128:
        raise Invalid('identity list must contain at most 128 items')
    values=[identity(v) for v in values]
    if len(set(values)) != len(values):
        raise Invalid('duplicate activity identity')
    return values

def domain(db, domain, owner, sampler, universe):
    for v in (domain,owner,sampler): identity(v)
    values=sorted(ids(universe))
    if not values or owner==sampler: raise Invalid('nonempty universe and independent sampler required')
    if row(db,'SELECT 1 FROM activity_domains WHERE domain=?',domain):
        return result('activity_domain_bound',domain=domain)
    db.execute('INSERT INTO activity_domains VALUES(?,?,?,?)',(domain,owner,sampler,encode(values)))
    return result('activity_domain_registered',domain=domain,size=len(values))

def enroll(db, domain, owner, source, operator):
    for v in (domain,owner,source,operator): identity(v)
    basis=row(db,'SELECT * FROM activity_domains WHERE domain=?',domain)
    if not basis or basis['owner']!=owner or operator in (basis['owner'],basis['sampler']):
        return result('activity_owner_required',domain=domain)
    if row(db,'SELECT 1 FROM activity_sources WHERE domain=? AND source=?',domain,source):
        return result('activity_source_bound',source=source)
    db.execute('INSERT INTO activity_sources VALUES(?,?,?)',(domain,source,operator))
    return result('activity_source_registered',source=source)

def commit(db, domain, source, operator, version, commitment):
    for v in (domain,source,operator,commitment): identity(v)
    integer(version,'version',1)
    if len(commitment)!=64 or any(c not in '0123456789abcdef' for c in commitment):
        raise Invalid('canonical snapshot SHA256 required')
    basis=row(db,'SELECT * FROM activity_sources WHERE domain=? AND source=?',domain,source)
    if not basis or basis['operator']!=operator: return result('activity_operator_required',source=source)
    previous=row(db,'SELECT MAX(version) FROM activity_commits WHERE domain=? AND source=?',domain,source)[0]
    if version != (previous or 0)+1: return result('activity_version_fenced',source=source)
    if row(db,'SELECT 1 FROM activity_commits WHERE domain=? AND source=? AND commitment=?',domain,source,commitment):
        return result('activity_snapshot_already_committed',source=source)
    db.execute('INSERT INTO activity_commits VALUES(?,?,?,?)',(domain,source,version,commitment))
    return result('activity_snapshot_committed',source=source,version=version)

def versions(db, domain):
    answer={}
    for src in db.execute('SELECT source FROM activity_sources WHERE domain=? ORDER BY source',(domain,)):
        latest=row(db,'SELECT version,commitment FROM activity_commits WHERE domain=? AND source=? ORDER BY version DESC',domain,src['source'])
        if latest is None: return None
        answer[src['source']]=dict(latest)
    return answer or None

def cut(db, cut, domain, sampler, sizes, draw, risk_num, risk_den):
    for v in (cut,domain,sampler): identity(v)
    integer(risk_num,'risk_num',1); integer(risk_den,'risk_den',2)
    basis=row(db,'SELECT * FROM activity_domains WHERE domain=?',domain)
    if not basis or basis['sampler']!=sampler: return result('activity_sampler_required',domain=domain)
    roster=versions(db,domain)
    if not roster: return result('activity_commits_pending',domain=domain)
    if len(roster)!=1: return result('activity_joint_scope_not_supported',domain=domain)
    universe=json.loads(basis['universe']); draw=ids(draw)
    if set(draw)!=set(universe) or not isinstance(sizes,dict) or set(sizes)!=set(roster) or risk_num>=risk_den:
        raise Invalid('complete committed source roster, universe permutation and proper risk required')
    for n in sizes.values(): integer(n,'sample_size',1,len(universe))
    stamp=encode(roster)
    if row(db,'SELECT 1 FROM activity_cuts WHERE cut=? OR (domain=? AND versions=?)',cut,domain,stamp):
        return result('activity_draw_already_frozen',domain=domain)
    db.execute('INSERT INTO activity_cuts VALUES(?,?,?,?,?,?,?)',(cut,domain,stamp,encode(sizes),encode(draw),risk_num,risk_den))
    return result('activity_draw_frozen',cut=cut,sizes=sizes)

def current_cut(db, cut):
    record=row(db,'SELECT * FROM activity_cuts WHERE cut=?',cut)
    if not record or encode(versions(db,record['domain']))!=record['versions']: return None
    return record

def report(db, cut, source, operator, selected, proof):
    for v in (cut,source,operator,proof): identity(v)
    record=current_cut(db,cut)
    if record is None: return result('activity_population_changed',cut=cut)
    owner=row(db,'SELECT operator FROM activity_sources WHERE domain=? AND source=?',record['domain'],source)
    if not owner or owner['operator']!=operator: return result('activity_operator_required',source=source)
    selected=sorted(ids(selected)); sizes=json.loads(record['sizes'])
    allowed=set(json.loads(record['draw'])[:sizes[source]])
    if set(selected)-allowed: return result('activity_sample_outside_draw',source=source)
    expected=json.loads(record['versions'])[source]['commitment']
    if sizes[source]==len(json.loads(record['draw'])) and hashlib.sha256(encode(selected).encode()).hexdigest()!=expected:
        return result('activity_census_commitment_mismatch',source=source)
    if row(db,'SELECT 1 FROM activity_reports WHERE (cut=? AND source=?) OR proof=?',cut,source,proof):
        return result('activity_report_bound',source=source)
    db.execute('INSERT INTO activity_reports VALUES(?,?,?,?)',(cut,source,encode(selected),proof))
    return result('activity_sample_recorded',source=source,observed=len(selected))
