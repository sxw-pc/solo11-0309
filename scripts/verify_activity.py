"""Run unit coverage and independent activity/admission CLI fixtures."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
subprocess.run([sys.executable,'-B','-m','unittest','discover','-s','tests','-v'],cwd=ROOT,check=True)
with TemporaryDirectory(prefix='activity-cli-validation-') as temporary:
    database=str(Path(temporary)/'validation.sqlite')
    stages=[('grant','fixtures/grant-normal.jsonl'),('activity','fixtures/activity-normal.jsonl'),
            ('admission','fixtures/admission-normal.jsonl'),('reserve','fixtures/activity-reserve.jsonl')]
    statuses=[]
    for group,fixture in stages:
        raw=subprocess.check_output([sys.executable,'-B','-m','tenantquota','--db',database,group,fixture],cwd=ROOT,text=True)
        statuses.append(json.loads(raw)[-1]['status'])
    raw=subprocess.check_output([sys.executable,'-B','-m','tenantquota','--db',database,'audit'],cwd=ROOT,text=True)
    audit=json.loads(raw)
    if statuses[-1]!='reserved' or not audit.get('verified'):
        raise SystemExit('Activity integration validation failed')
    print(json.dumps({'stage_statuses':statuses,'audit':audit},sort_keys=True))
