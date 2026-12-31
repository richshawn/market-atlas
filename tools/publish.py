"""Update an allowlisted BLS/BEA schedule and render the public snapshot."""
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit, urljoin
import datetime as dt
import html
import json
import re
import sys

import requests
import refresh_official_schedules as producer

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_FILES = {'.nojekyll', 'index.html', 'official-schedule.json'}
REPO_FILES = {'.github/workflows/update.yml', 'README.md', 'requirements.txt',
              'tools/refresh_official_schedules.py', 'tools/publish.py', 'tools/test_publish.py'} | {
              'public/'+name for name in PUBLIC_FILES}
UID = re.compile(r'(bls|bea):([a-z_]+):(?:(advance|second|third):)?(20\d\d-(?:0[1-9]|1[0-2]))')
SERIES = {'cpi':'CPI','ppi':'PPI','employment':'非農就業','eci':'ECI','jolts':'JOLTS',
          'real_earnings':'實質薪資','import_export':'進出口物價','pce':'PCE','gdp':'GDP'}
STATES = {'official_bls_published_schedule_verified':'官方已驗證',
          'official_schedule_cancelled':'官方已取消','official_feed_proposed':'候選待核',
          'identity_conflict_recheck':'身分衝突待核','reference_period_recheck':'參考期間待核',
          'official_schedule_missing_recheck':'來源未列，待核','source_failed':'來源失效，待核'}
SOURCE_STATES = {'ok','partial','failed'}


def url(value, owner=None):
    parts = urlsplit(value)
    for agency, suffix, prefix in [('BLS','bls.gov','/schedule/'),('BEA','bea.gov','/news/schedule/')]:
        if ((owner is None or owner == agency) and parts.netloc in {suffix,'www.'+suffix}
            and parts.scheme == 'https' and not parts.query and not parts.fragment
            and parts.path.startswith(prefix) and re.fullmatch(r'/[A-Za-z0-9/_.-]+', parts.path)
            and not any(segment in {'.','..'} for segment in parts.path.split('/'))):
            return value
    raise ValueError('URL outside official schedule allowlist')


def fetch(location):
    agency = 'BLS' if urlsplit(url(location)).hostname.endswith('bls.gov') else 'BEA'
    for _ in range(4):
        with requests.get(url(location, agency), headers=producer.UA, timeout=24,
                          allow_redirects=False, stream=True) as response:
            if response.is_redirect:
                location = urljoin(location,response.headers['Location'])
                continue
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError('Unexpected official response')
            body = bytearray()
            for chunk in response.iter_content(65536):
                body.extend(chunk)
                if len(body) > 7_000_000:
                    raise ValueError('Feed exceeds size limit')
            return bytes(body)
    raise ValueError('Official redirect limit exceeded')


def event(raw, nested=False):
    match = UID.fullmatch(raw['uid'])
    owner = raw['source']
    kind = match[2] if match else None
    if (not match or kind not in SERIES or match[1].upper() != owner
        or (owner == 'BLS') != (kind not in {'pce','gdp'})
        or bool(match[3]) != (kind == 'gdp')):
        raise ValueError('Invalid official schedule UID')
    day = dt.date.fromisoformat(raw['date']).isoformat()
    time = dt.time.fromisoformat(raw['timeTW']).isoformat(timespec='minutes')
    if (day != raw['date'] or not day.startswith(match[4]+'-') or time != raw['timeTW']
        or not re.fullmatch(r'[0-2]\d:[0-5]\d',time) or not 2027 <= int(day[:4]) <= 2035
        or raw['status'] not in STATES
        or (owner == 'BEA' and raw['status'] != 'official_feed_proposed')):
        raise ValueError('Invalid official schedule fields')
    result = dict(uid=raw['uid'],source=owner,sourceUrl=url(raw['sourceUrl'], owner),
                  title=SERIES[kind],date=day,timeTW=time,status=raw['status'])
    for k in ('referencePeriod','officialReferencePeriod','expectedReferencePeriod','previousReferencePeriod'):
        v = raw.get(k)
        if v is not None:
            if not re.fullmatch(r'20\d\d-(?:0[1-9]|1[0-2]|Q[1-4])',v):
                raise ValueError('Invalid reference period')
            result[k] = v
    identity = raw.get('identity')
    if (owner == 'BLS' and kind in {'cpi','ppi'} and isinstance(identity,dict)
        and identity.get('releaseType') == 'monthly_first_release'
        and identity.get('referencePeriod') == result.get('referencePeriod') and result.get('referencePeriod')):
        result['identity'] = dict(officialPublisher='BLS',series=kind.upper(),
                                  referencePeriod=result['referencePeriod'],releaseType='monthly_first_release')
    if re.fullmatch(r'[0-9a-f]{64}',raw.get('sourceEventUid') or ''):
        result['sourceEventUid'] = raw['sourceEventUid']
    if raw.get('sourceEventStatus') in {'CANCELLED','CONFIRMED','TENTATIVE'}:
        result['sourceEventStatus'] = raw['sourceEventStatus']
    if not nested:
        for k in ('conflict','reappearanceForReview'):
            if isinstance(raw.get(k),dict):result[k] = event(raw[k],nested=True)
    return result


def project(raw):
    stamp = dt.datetime.fromisoformat(raw['generatedAt'])
    if stamp.utcoffset() != dt.timedelta(0) or raw['refreshState'] not in SOURCE_STATES:
        raise ValueError('Invalid refresh status or timestamp')
    releases = [event(e) for e in raw['events']]
    if not releases or len({e['uid'] for e in releases}) != len(releases):
        raise ValueError('Empty schedule or repeated UID')
    sources = {}
    for source in raw['sources']:
        agency, state = source['name'], source['state']
        if agency not in {'BLS','BEA'} or agency in sources or state not in SOURCE_STATES:
            raise ValueError('Invalid agency state')
        sources[agency] = {'name':agency, 'state':state, 'url':url(source['url'],agency)}
    if set(sources) != {'BLS','BEA'}:
        raise ValueError('Incomplete agency status')
    return dict(generatedAt=stamp.isoformat(),refreshState=raw['refreshState'],
                events=sorted(releases,key=lambda r:(r['date'],r['timeTW'],r['uid'])),
                sources=[sources[k] for k in ('BLS','BEA')])


def render(data):
    esc = html.escape
    view = []
    for e in data['events']:
        alternatives = [e[k] for k in ('conflict','reappearanceForReview') if k in e]
        note = '；'.join(f"{alt['date']} {alt['timeTW']}" for alt in alternatives)
        view.append('<tr>' + ''.join(f'<td>{esc(s)}</td>' for s in (
            e['date'],e['timeTW'],e['title'],e.get('officialReferencePeriod',''),
            STATES[e['status']] + ('（另一筆：'+note+'）' if note else ''))) +
            f'<td><a href="{esc(e["sourceUrl"])}">{e["source"]}</a></td></tr>')
    statuses = {'ok':'已完成','partial':'部分來源未成功','failed':'來源失效，保留先前候選供查核'}
    summary = '、'.join(f"{e['name']} {statuses[e['state']]}" for e in data['sources'])
    heading = f'{esc(statuses[data["refreshState"]])}｜{esc(summary)}｜{len(view)} 筆'
    return ('<!doctype html><html lang="zh-Hant"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Market Atlas 官方排程驗證</title><style>body{font:1rem system-ui;max-width:62rem;'
            'margin:2rem auto;padding:0 1rem}table{border-collapse:collapse}td,th{padding:.45rem;'
            'border-bottom:1px solid #ccc;text-align:left}</style><h1>Market Atlas 官方排程驗證</h1>'
            f'<p role="status">{heading}</p><p>最近檢查（UTC）{esc(data["generatedAt"])}</p>'
            '<p><a href="official-schedule.json">查看排程 JSON</a></p><table><thead><tr><th>發布日期</th>'
            '<th>台北時間</th><th>資料</th><th>來源參考期間</th><th>狀態</th><th>來源</th></tr></thead>'
            '<tbody>'+''.join(view)+'</tbody></table></html>\n')


def files(data):
    return {'index.html':render(data).encode(),'.nojekyll':b'',
            'official-schedule.json':(json.dumps(data,ensure_ascii=False,indent=2)+'\n').encode()}


def write_public(public, data):
    expected = files(data)
    with TemporaryDirectory(dir=public.parent) as td:
        for name, body in expected.items():
            (Path(td)/name).write_bytes(body)
        for name in expected:
            (Path(td)/name).replace(public/name)


def run(public, network=fetch):
    previous = json.loads((public/'official-schedule.json').read_text(encoding='utf-8'))
    if project(previous) != previous:
        raise ValueError('Previous public snapshot fails field allowlist')
    with TemporaryDirectory() as td:
        before_target, before_fetch = producer.TARGET, producer.fetch
        try:
            producer.TARGET = Path(td)/'source-updates.json'
            producer.TARGET.write_text(json.dumps(previous),encoding='utf-8')
            producer.fetch = network
            # Raw source/exception strings never leave the temporary workspace.
            from contextlib import redirect_stdout
            from io import StringIO
            with redirect_stdout(StringIO()):
                producer.main()
            fresh = project(json.loads(producer.TARGET.read_text(encoding='utf-8')))
        finally:
            producer.TARGET, producer.fetch = before_target, before_fetch
    write_public(public,fresh)
    return fresh


def verify(public):
    if public.is_symlink() or any(p.is_symlink() or not p.is_file() for p in public.iterdir()):
        raise ValueError('Non-file artifact member')
    if {p.name for p in public.iterdir()} != PUBLIC_FILES:
        raise ValueError('Unexpected Pages artifact path')
    snapshot=json.loads((public/'official-schedule.json').read_text(encoding='utf-8'))
    if any((public/n).read_bytes()!=b for n,b in files(project(snapshot)).items()):
        raise ValueError('Pages artifact differs from allowlisted snapshot')


if __name__ == '__main__':
    public = ROOT/'public'
    if sys.argv[1:] == ['--verify']:
        verify(public)
    elif not sys.argv[1:]:
        snapshot=run(public)
        verify(public)
        print(f'{snapshot["refreshState"]}: {len(snapshot["events"])} public schedule records')
    else:
        raise SystemExit('usage: publish.py [--verify]')
