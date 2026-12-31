#!/usr/bin/env python3
"""Build BLS/BEA official release-date candidates. Does NOT overwrite accepted/user events.

Network runs on GitHub Actions; not browser side. If feeds fail or block access,
keep previously generated candidates and report the error instead of fabricating dates.
"""
from __future__ import annotations
import datetime as dt
import json
from hashlib import sha256
import re
from tempfile import NamedTemporaryFile
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup
# iCalendar parser imported lazily; HTML fallback can work if ICS is blocked.

ROOT=Path(__file__).resolve().parents[1]
TARGET=ROOT/'data/source-updates.json'
UA={'User-Agent':'MarketAtlasResearchCalendar/0.4 (personal research schedule check; no scraping of copyrighted articles)'}
ET=ZoneInfo('America/New_York')
TW=ZoneInfo('Asia/Taipei')
NOW=dt.datetime.now(dt.timezone.utc)
VERIFIED = 'official_bls_published_schedule_verified'
CANCELLED = 'official_schedule_cancelled'
REFERENCE_RECHECK = 'reference_period_recheck'


class UnresolvedBLSCancellation(ValueError):
    pass


def fetch(url):
 r=requests.get(url,headers=UA,timeout=24);r.raise_for_status()
 if len(r.content)>7_000_000:raise ValueError('Feed exceeds size limit')
 return r.content


def ics_events(data,owner,link,previous=()):
 from icalendar import Calendar
 cal=Calendar.from_ical(data)
 method_cancel = str(cal.get('method', '')).strip().upper() == 'CANCEL'
 previous_by_uid = {}
 for event in previous:
  provider_uid = event.get('sourceEventUid')
  if event.get('source') == 'BLS' and provider_uid:
   previous_by_uid.setdefault(provider_uid, []).append(event)
 for e in cal.walk('VEVENT'):
  provider_uid = str(e.get('uid', '')).strip()
  if provider_uid:
   provider_uid = sha256(provider_uid.encode('utf-8')).hexdigest()
  source_status = str(e.get('status', '')).strip().upper()
  cancelled = owner == 'BLS' and (method_cancel or source_status == 'CANCELLED')
  try:
   if cancelled:
    matches = previous_by_uid.get(provider_uid, [])
    if len(matches) == 1:
     yield {**matches[0], 'status': CANCELLED, 'sourceEventStatus': 'CANCELLED',
            'cancellationSourceUrl': link, 'checkedAt': NOW.date().isoformat()}
     continue
    if not e.get('dtstart') or not e.get('summary'):
     raise UnresolvedBLSCancellation('BLS cancellation lacks a unique UID match or a dated release title')
   title=str(e.get('summary','')).strip()
   start=e.get('dtstart')
   if not start:continue
   start=start.dt
   if not isinstance(start,dt.datetime):
    if cancelled:raise UnresolvedBLSCancellation('BLS cancellation has no usable DTSTART time')
    continue
   if start.tzinfo is None:
    tzid=str(e.get('dtstart').params.get('TZID',''))
    if tzid in ['America/New_York','US/Eastern']:start=start.replace(tzinfo=ET)
    else:
     if cancelled:raise UnresolvedBLSCancellation('BLS cancellation has an unknown time zone')
     continue # Never assume New York for an unknown zone
   local=start.astimezone(TW)
   if local.year<2027 or local.year>2035:continue
   lower=title.lower()
   eventType=None
   if owner=='BLS':
    if 'consumer price index' in lower: eventType='cpi'
    elif 'employment situation' in lower: eventType='employment'
    elif 'producer price index' in lower: eventType='ppi'
    elif 'real earnings' in lower: eventType='real_earnings'
    elif 'employment cost index' in lower: eventType='eci'
    elif 'import and export price' in lower or 'export and import price' in lower: eventType='import_export'
    elif 'job openings and labor turnover' in lower: eventType='jolts'
   elif owner=='BEA':
    if 'personal income' in lower and 'outlays' in lower: eventType='pce'
    elif 'gross domestic product' in lower and ('advance' in lower or 'second' in lower or 'third' in lower):eventType='gdp'
   if not eventType:continue
   
   variant=''
   if eventType=='gdp':
    variant='advance' if 'advance' in lower else 'second' if 'second' in lower else 'third'
   # Monthly BLS identifiers already used by the 2027 snapshot have no empty
   # variant segment. Keep that contract so the first live refresh updates them.
   parts=[owner.lower(),eventType]
   if variant:parts.append(variant)
   parts.append(local.strftime('%Y-%m'))
   key=':'.join(parts)
   
   translated={'cpi':'美國CPI','employment':'美國非農就業報告','ppi':'美國PPI','real_earnings':'美國實質薪資','eci':'美國雇用成本指數ECI','import_export':'美國進出口物價指數','jolts':'美國JOLTS職缺與離職調查','pce':'美國個人所得與PCE','gdp':'美國GDP'}[eventType]
   sourceUrl=link
   # Entries often have per-event URL; use only official domains
   itemurl=str(e.get('url') or '')
   if itemurl.startswith('https://') and urlparse(itemurl).hostname in ('www.bls.gov','bls.gov','www.bea.gov','bea.gov'):sourceUrl=itemurl
   item={'uid':key,'title':f'{translated}（官方排程）','date':local.strftime('%Y-%m-%d'),'timeTW':local.strftime('%H:%M'),'source':owner,'sourceUrl':sourceUrl,'checkedAt':NOW.date().isoformat(),'status':'official_bls_published_schedule_verified' if owner=='BLS' else 'official_feed_proposed','market':'US','group':'us','theme':'jobs' if eventType in ('employment','eci','jolts') else 'inflation' if eventType in ('cpi','ppi','pce','real_earnings','import_export') else 'activity','themeName':'就業' if eventType in ('employment','eci','jolts') else '通膨' if eventType in ('cpi','ppi','pce','real_earnings','import_export') else '景氣'}
   # An ICS summary without an explicit reference period cannot establish the
   # data month. In particular, a delayed release may cross a month boundary.
   if owner == 'BLS':
    if provider_uid:
     item['sourceEventUid'] = provider_uid
    if source_status:
     item['sourceEventStatus'] = source_status
    if cancelled:
     item.update(status=CANCELLED, sourceEventStatus='CANCELLED', cancellationSourceUrl=link)
   yield item
  except UnresolvedBLSCancellation:
   raise
  except Exception:
   if cancelled:
    raise UnresolvedBLSCancellation('BLS cancellation could not be parsed safely') from None
   continue


def _kind_bls(text):
 lower=text.lower()
 if 'consumer price index' in lower: return 'cpi'
 if 'employment situation' in lower: return 'employment'
 if 'producer price index' in lower: return 'ppi'
 if 'real earnings' in lower: return 'real_earnings'
 if 'employment cost index' in lower: return 'eci'
 if 'import and export price' in lower or 'export and import price' in lower:return 'import_export'
 if 'job openings and labor turnover' in lower:return 'jolts'
 return None


def _from_schedule(kind: str, release_date: dt.date, release_time: str, source_url: str, name: str | None = None):
    # BLS page explicitly states Eastern Time. DST conversion must use date-aware IANA TZ.
    t=dt.datetime.strptime(release_time.replace(' ',''),'%I:%M%p').time()
    est=dt.datetime.combine(release_date,t,tzinfo=ET)
    tai=est.astimezone(TW)
    translated={'cpi':'美國CPI','employment':'美國非農就業報告','ppi':'美國PPI','real_earnings':'美國實質薪資','eci':'美國雇用成本指數ECI','import_export':'美國進出口物價指數','jolts':'美國JOLTS職缺與離職調查'}[kind]
    period=(release_date.replace(day=1)-dt.timedelta(days=1))
    title=f'{translated}（{period.year}年{period.month}月資料）' if kind not in ('eci','jolts') else f'{translated}（官方排程）'
    event={'uid':f'bls:{kind}:{tai:%Y-%m}', 'title':title,'date':f'{tai:%Y-%m-%d}',
       'timeTW':f'{tai:%H:%M}','source':'BLS','sourceUrl':source_url,'checkedAt':NOW.date().isoformat(),
       'status':'official_bls_published_schedule_verified','market':'US','group':'us',
       'theme':'jobs' if kind in ('employment','eci','jolts') else 'inflation',
       'themeName':'就業' if kind in ('employment','eci','jolts') else '通膨',
       'sourceTimeZone':'America/New_York','sourceReleaseTimeET':release_time}
    if kind in ('cpi','ppi'):
        reference_period=f'{period.year}-{period.month:02d}'
        event['referencePeriod']=reference_period
        event['identity']={'officialPublisher':'BLS','series':'CPI' if kind=='cpi' else 'PPI',
            'referencePeriod':reference_period,'releaseType':'monthly_first_release'}
    return event


MONTHS = 'January February March April May June July August September October November December'.split()
MONTH_NUMBER = {label.lower(): n for n, month in enumerate(MONTHS, 1) for label in (month, month[:3])}
QUARTERS = {'first': 1, 'second': 2, 'third': 3, 'fourth': 4}
REFERENCE_HEADER = {'reference month', 'reference quarter', 'reference period'}


def html_reference_period(text):
    """Read a period consisting only of a month or quarter and its year."""
    text = text.strip()
    month = re.fullmatch(r'([A-Za-z]+)\.?\s+(20\d{2})', text)
    if month and (n := MONTH_NUMBER.get(month[1].lower())):
        return f'{month[2]}-{n:02d}'
    quarter = re.fullmatch(r'(First|Second|Third|Fourth)\s+Quarter\s+(20\d{2})', text, re.I)
    if quarter:
        return f'{quarter[2]}-Q{QUARTERS[quarter[1].lower()]}'
    return None


def expected_html_period(kind, date):
    # These are reconciliation guards, never a replacement for the published period.
    if kind == 'eci':
        q = (date.month - 1) // 3
        return f'{date.year if q else date.year - 1}-Q{q or 4}'
    month = date.replace(day=1) - dt.timedelta(days=1)
    if kind == 'jolts':
        month = month.replace(day=1) - dt.timedelta(days=1)
    return f'{month:%Y-%m}'


def html_candidate(kind, date, time, url, reference_text):
    event = _from_schedule(kind, date, time, url)
    reference = html_reference_period(reference_text)
    expected = expected_html_period(kind, date)
    event['referencePeriod'] = reference
    event['officialReferencePeriod'] = reference
    event['officialReferenceText'] = reference_text or None
    event['expectedReferencePeriod'] = expected
    # No inferred identity from the legacy fixture-oriented _from_schedule helper.
    event['identity'] = None
    name = event['title'].split('（', 1)[0]
    event['title'] = f'{name}（{reference_text}）' if reference else f'{name}（參考期間待核）'
    if reference != expected:
        event['status'] = REFERENCE_RECHECK
        event['referencePeriodIssue'] = 'mismatch' if reference else 'missing'
    elif kind in ('cpi', 'ppi'):
        event['identity'] = {'officialPublisher': 'BLS', 'series': kind.upper(),
                             'referencePeriod': reference, 'releaseType': 'monthly_first_release'}
    return event


def combine_source_candidates(first, second):
    """Keep one candidate per public UID and show disagreements for human review."""
    if first['status'] == CANCELLED or second['status'] == CANCELLED:
        return first if first['status'] == CANCELLED else second
    if (first['date'], first['timeTW']) != (second['date'], second['timeTW']):
        return {**first, 'status': 'identity_conflict_recheck', 'conflict': second}
    first_period, second_period = (r.get('officialReferencePeriod') for r in (first, second))
    if first_period and second_period and first_period != second_period:
        return {**first, 'status': REFERENCE_RECHECK, 'referencePeriodIssue': 'conflicting_sources',
                'conflict': second}
    if first.get('conflict'):
        return first
    if second.get('conflict'):
        return second
    if second_period and not first_period:
        return second
    return first


def parse_bls_table(html:bytes|str,url:str,series_kind:str|None=None):
    """Parse BLS reference columns or the explicit 'for <period>' in month lists."""
    soup = BeautifulSoup(html, 'html.parser')
    out = {}
    reference_columns = {}
    for tr in soup.find_all('tr'):
        cols = [c.get_text(' ', strip=True) for c in tr.find_all(['td', 'th'], recursive=False)]
        if not cols:
            continue
        table_key = id(tr.find_parent('table'))
        for i, col in enumerate(cols):
            if col.casefold() in REFERENCE_HEADER:
                reference_columns[table_key] = i
        # BLS uses a surrounding layout table. Its cells contain whole rendered
        # schedules and must never supply a borrowed date/time for a release.
        dates = [m for col in cols if (m := re.fullmatch(
            r'(?:[A-Za-z]+,\s+)?([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(20\d{2})', col))]
        times = [m for col in cols if (m := re.fullmatch(r'(\d{1,2}:\d{2}\s*[AP]M)', col, re.I))]
        kind = series_kind or _kind_bls(cols[-1])
        if len(dates) != 1 or len(times) != 1 or not kind:
            continue
        date_match, tt = dates[0], times[0]
        try:
            date = dt.date(int(date_match[3]), MONTH_NUMBER[date_match[1].lower()], int(date_match[2]))
            if not 2027 <= date.year <= 2035:
                continue
            column = reference_columns.get(table_key)
            if column is not None:
                reference_text = cols[column] if column < len(cols) else ''
            else:
                periods = [c for c in cols if html_reference_period(c)]
                embedded = re.search(r'\bfor\s+(.+)$', cols[-1], re.I)
                reference_text = embedded[1].strip() if embedded else periods[0] if len(periods) == 1 else ''
            ev = html_candidate(kind, date, tt[1].upper().replace(' ', ''), url, reference_text)
            uid = ev['uid']
            out[uid] = combine_source_candidates(out[uid], ev) if uid in out else ev
        except (ValueError, KeyError):
            continue
    return list(out.values())


def fallback_bls_html():
    results={};errors=[]
    def add(events):
        for event in events:
            uid=event['uid']
            previous=results.get(uid)
            results[uid]=combine_source_candidates(previous,event) if previous else event
    # BLS official per-series schedules published for current and next year.
    urlkind=[('https://www.bls.gov/schedule/news_release/empsit.htm','employment'),
       ('https://www.bls.gov/schedule/news_release/cpi.htm','cpi'),
       ('https://www.bls.gov/schedule/news_release/ppi.htm','ppi')]
    for link,kind in urlkind:
        try:
            arr=parse_bls_table(fetch(link),link,kind)
            if not arr:raise ValueError('no valid dated release table rows')
            add(arr)
        except Exception as e:errors.append(f'{kind}: {type(e).__name__} {str(e)[:80]}')
    # Extra BLS releases are published in official monthly list views.
    today=NOW.astimezone(TW)
    years=[y for y in [today.year,today.year+1] if 2027<=y<=2035]
    if 2027 not in years:years=[2027]+years
    for y in years[:2]:
        # Limited lookup, prefer main window plus 2 forward months; avoid rate-limit loops.
        months=[1,2,3] if y==2027 else sorted({today.month, min(today.month+1,12)})
        for mm in months:
            link=f'https://www.bls.gov/schedule/{y}/{mm:02d}_sched_list.htm'
            try:
                arr=parse_bls_table(fetch(link),link)
                add(arr)
            except Exception as e:errors.append(f'{y}-{mm:02d}: {type(e).__name__} {str(e)[:80]}')
    if not results:raise RuntimeError('BLS official ICS and HTML fallback both unavailable: '+';'.join(errors[:5]))
    return list(results.values()),errors


def discover_bea_ics():
 page='https://www.bea.gov/news/schedule/icalendar'
 html=fetch(page).decode('utf-8','ignore');soup=BeautifulSoup(html,'html.parser')
 for a in soup.find_all('a',href=True):
  href=a['href'];label=a.get_text(' ',strip=True).lower()
  if href.lower().startswith('webcal://'): href='https://'+href[len('webcal://'):]
  full=urljoin(page,href)
  if urlparse(full).hostname not in ('www.bea.gov','bea.gov'):continue
  if '.ics' in full.lower() or ('ical' in label and 'subscribe' in label):
   return full
 raise ValueError('BEA頁面未找到機器可讀的ICS網址，需人工查核')


def canonical_uid(uid):
 """Migrate the old empty-variant ICS form without changing published IDs."""
 return re.sub(r'^(bls:[a-z_]+)::(?=\d{4}-\d{2}$)',r'\1:',uid)


def reconcile(previous, fresh, sourceinfo, today):
 """Update qualified events, retaining uncertain entries as review candidates.

 Absence from an incomplete calendar is not evidence of cancellation. A failed
 feed cannot keep future dates automatically verified by an older snapshot.
 """
 old={}
 for event in previous:
  if not isinstance(event,dict) or not event.get('uid'):continue
  uid=canonical_uid(event['uid'])
  item={**event,'uid':uid}
  old[uid]=combine_source_candidates(old[uid],item) if uid in old else item
 states={s['name']:s['state'] for s in sourceinfo}
 incoming={}
 for event in fresh:
  uid=canonical_uid(event['uid'])
  item={**event,'uid':uid}
  incoming[uid]=combine_source_candidates(incoming[uid],item) if uid in incoming else item
 # A cross-month move without a published reference period cannot safely be
 # distinguished from a new monthly release by its inferred month alone.
 for uid,old_item in old.items():
  if uid in incoming or old_item.get('source')!='BLS' or old_item.get('date','')<today:continue
  old_series=uid.split(':')[1] if uid.startswith('bls:') else ''
  if old_series not in ('cpi','ppi','employment','real_earnings','eci','import_export','jolts'):continue
  for fresh_uid,item in incoming.items():
   if fresh_uid in old or not fresh_uid.startswith(f'bls:{old_series}:'):continue
   try:
    distance=abs((dt.date.fromisoformat(item['date'])-dt.date.fromisoformat(old_item['date'])).days)
   except (KeyError,ValueError):continue
   if distance<=35 and item['status'] != CANCELLED:
    if item['status'] != REFERENCE_RECHECK:
     item['status']='identity_conflict_recheck'
    item['conflictWith']=uid
 merged={}
 for uid,old_item in old.items():
  incoming_item=incoming.pop(uid,None)
  if incoming_item:
   old_identity=old_item.get('identity')
   new_identity=incoming_item.get('identity')
   old_period = (old_item.get('previousReferencePeriod') or old_item.get('officialReferencePeriod')
                 or old_item.get('referencePeriod'))
   new_period = incoming_item.get('officialReferencePeriod')
   reinstated = (incoming_item.get('sourceEventStatus') == 'CONFIRMED'
                 and bool(old_item.get('sourceEventUid'))
                 and old_item['sourceEventUid'] == incoming_item.get('sourceEventUid'))
   if incoming_item['status'] == CANCELLED:
    merged[uid]={**old_item,**incoming_item}
   elif old_item['status'] == CANCELLED and not reinstated:
    merged[uid]={**old_item,'reappearanceForReview':incoming_item}
   elif new_period and old_period and new_period != old_period:
    merged[uid]={**old_item,**incoming_item,'status':REFERENCE_RECHECK,
                 'referencePeriodIssue':'prior_reference_conflict','previousReferencePeriod':old_period,
                 'conflict':old_item}
   elif incoming_item['status'] == REFERENCE_RECHECK:
    merged[uid]={**old_item,**incoming_item,'previousReferencePeriod':old_period}
   elif old_item['status'] == REFERENCE_RECHECK and not new_period:
    merged[uid]={**old_item,'reappearanceForReview':incoming_item}
   elif old_identity and new_identity and old_identity!=new_identity:
    merged[uid]={**old_item,'status':'identity_conflict_recheck','conflict':incoming_item}
   else:
    merged[uid]={**old_item,**incoming_item}
    if reinstated:
     merged[uid].pop('reappearanceForReview',None)
     merged[uid].pop('cancellationSourceUrl',None)
    if new_period and incoming_item['status'] == VERIFIED:
     for key in ('referencePeriodIssue','previousReferencePeriod','conflict','reappearanceForReview'):
      merged[uid].pop(key,None)
   continue
  # Historical records remain historical. Future dates require current evidence.
  if old_item.get('source')=='BLS' and old_item['status'] != CANCELLED and old_item.get('date','')>=today:
   old_item={**old_item,'status':'official_schedule_missing_recheck' if states.get('BLS') in ('ok','partial') else 'source_failed'}
  merged[uid]=old_item
 merged.update(incoming)
 return merged


def load_previous():
 if not TARGET.exists():
  return []
 try:
  payload=json.loads(TARGET.read_text(encoding='utf-8-sig'))
  events=payload['events']
  if (not isinstance(events,list)
      or any(not isinstance(e,dict) or not all(isinstance(e.get(k),str) and e[k]
                  for k in ('uid','date','timeTW','status','source')) for e in events)):
   raise ValueError('invalid candidate records')
  return events
 except (OSError, ValueError, KeyError, TypeError) as exc:
  raise SystemExit(f'排程更新失敗：無法讀取既有快照，JSON 與 JS 均保留原檔 ({exc})') from exc


def write_snapshot(generated):
 # Prepare both UTF-8 files before replacing either existing snapshot.
 mirror=TARGET.with_suffix('.js')
 outputs=(
  (TARGET,json.dumps(generated,ensure_ascii=False,indent=2)+'\n'),
  (mirror,'window.MARKET_ATLAS_SOURCE_PROPOSALS='+json.dumps(generated,ensure_ascii=False,separators=(',',':'))+';\n'),
 )
 staged=[]
 try:
  for path,content in outputs:
   with NamedTemporaryFile(mode='w',encoding='utf-8',newline='\n',dir=path.parent,delete=False) as stream:
    temp=Path(stream.name)
    staged.append((path,temp))
    stream.write(content)
  # Replacing the browser mirror last leaves a previous readable mirror on failure.
  for path,temp in staged:
   temp.replace(path)
 finally:
  for _,temp in staged:
   temp.unlink(missing_ok=True)


def main():
 old=load_previous()
 results=[]
 errors=[]
 sourceinfo=[]
 def get_source(owner,url):
  try:
   data=fetch(url)
   if not data.lstrip().startswith(b'BEGIN:VCALENDAR'):raise ValueError('來源沒有回傳ICS格式')
   arr=list(ics_events(data,owner,url));results.extend(arr)
   sourceinfo.append({'name':owner,'url':url,'checkedAt':NOW.isoformat(),'state':'ok','count':len(arr)})
  except Exception as ex:
   errors.append(f'{owner}: {type(ex).__name__}: {str(ex)[:150]}')
   sourceinfo.append({'name':owner,'url':url,'checkedAt':NOW.isoformat(),'state':'failed'})
 try:
  data=fetch('https://www.bls.gov/schedule/news_release/bls.ics')
  if not data.lstrip().startswith(b'BEGIN:VCALENDAR'):raise ValueError('BLS did not return iCalendar')
  arr=list(ics_events(data,'BLS','https://www.bls.gov/schedule/news_release/bls.ics',old))
  if not arr:raise ValueError('BLS ICS contained no applicable 2027+ releases')
  results.extend(arr)
  sourceinfo.append({'name':'BLS','url':'https://www.bls.gov/schedule/news_release/bls.ics','checkedAt':NOW.isoformat(),'state':'ok','count':len(arr),'method':'ICS'})
 except UnresolvedBLSCancellation as error:
  errors.append(f'BLS cancellation requires review: {error}')
  sourceinfo.append({'name':'BLS','url':'https://www.bls.gov/schedule/news_release/bls.ics','checkedAt':NOW.isoformat(),'state':'failed'})
 except Exception as error:
  try:
   arr,warnings=fallback_bls_html()
   results.extend(arr)
   sourceinfo.append({'name':'BLS','url':'https://www.bls.gov/schedule/2027/home.htm','checkedAt':NOW.isoformat(),'state':'partial' if warnings else 'ok','count':len(arr),'method':'official HTML fallback','icsFallbackReason':f'{type(error).__name__}: {str(error)[:100]}','warnings':warnings[:5]})
  except Exception as fallback_error:
   errors.append(f'BLS unavailable: ICS {type(error).__name__}; HTML {type(fallback_error).__name__}: {str(fallback_error)[:150]}')
   sourceinfo.append({'name':'BLS','url':'https://www.bls.gov/schedule/news_release/bls.ics','checkedAt':NOW.isoformat(),'state':'failed'})
 try:
  bea=discover_bea_ics()
  get_source('BEA',bea)
 except Exception as ex:
  errors.append(f'BEA discovery: {type(ex).__name__}: {str(ex)[:150]}')
  sourceinfo.append({'name':'BEA','url':'https://www.bea.gov/news/schedule/icalendar','checkedAt':NOW.isoformat(),'state':'failed'})
 # User-accepted events live in browser storage and are never changed here.
 merged=reconcile(old,results,sourceinfo,NOW.astimezone(TW).date().isoformat())
 states=[s['state'] for s in sourceinfo]
 refresh_state='failed' if all(state=='failed' for state in states) else 'partial' if any(state!='ok' for state in states) else 'ok'
 status={'failed':'本次官方排程更新失敗，保留先前候選供重新核對。',
         'partial':'本次僅取得部分官方排程，來源失敗的舊候選保留供重新核對。',
         'ok':'本次官方排程抓取完成，依個別事件驗證狀態顯示。'}[refresh_state]
 generated={'schema':'official_schedule_candidates_v1','generatedAt':NOW.isoformat(),
            'refreshState':refresh_state,'status':status,
            'events':sorted(merged.values(),key=lambda e:(e.get('date',''),e.get('timeTW',''),e.get('title',''))),
            'sources':sourceinfo,'errors':errors}
 write_snapshot(generated)
 print(f'BLS/BEA fetched candidates: {len(results)}; kept previous: {len(old)}; merged: {len(merged)}; errors: {len(errors)}')
 for e in errors:print('  WARN:',e)

if __name__=='__main__': main()
