# 원본 흥행작 무인 수집 v2 — 여러 도구 '순환 체인' (토큰·LLM 0, 유료 API 0)
# 대본 공급자(편마다 시작 공급자를 돌려 한 곳에 몰리지 않게):
#   워커 3개(godsunbi-subs/-subs2/-subs3, Cloudflare 출구 IP) × 클라이언트(ANDROID·IOS·TV/임베드/MWEB/VR)
#   Invidious 공개 인스턴스(api.invidious.io 건강순 자동 갱신) — 러너 직접 / 워커 경유
#   Piped 공개 API · yt-dlp(+bgutil PO 토큰) · youtube-transcript-api · youtubei.js
# 댓글 공급자: Data API(무료 쿼터) · youtube-comment-downloader · Invidious comments(직접/워커 경유)
# 공급자별 누적 성공률·연속실패는 orig-out/_state/provider_stats.json, 이번 실행에서 연속 3회 실패하면 그 실행 동안 건너뜀(다음 실행 때 다시 시험)
# 메타: Data API → 워커 player 메타 / 장면: storyboard(f1~f5) / 편 사이 무작위 1~4초, 실패 편은 실행 끝에 재시도 큐로 한 번 더
# 사용: python3 origsubs.py <id목록파일> <완료폴더(orig-out 체크아웃)> <N|auto> [비공개 저장소 체크아웃 폴더]
import sys, os, json, re, time, io, html, random, subprocess, glob, traceback
import requests
os.environ['TZ'] = 'Asia/Seoul'; time.tzset()   # 기록 시각은 KST
LIST, DONE, NARG = sys.argv[1], sys.argv[2], sys.argv[3]
PRIV = sys.argv[4] if len(sys.argv) > 4 else 'priv'
N = random.randint(40, 100) if NARG in ('', 'auto', '0') else int(NARG)
KEY = os.environ.get('YT_API_KEY', '')
WKEY = os.environ.get('SUBS_KEY', '')
WORKERS = [w for w in os.environ.get('SUBS_WORKERS', 'https://godsunbi-subs.chany2m4655.workers.dev,https://godsunbi-subs2.chany2m4655.workers.dev,https://godsunbi-subs3.chany2m4655.workers.dev').split(',') if w]
RUN = os.environ.get('GITHUB_RUN_ID', 'local')
OUT = 'out'; os.makedirs(OUT + '/_state/runs', exist_ok=True)
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/142 Safari/537.36'
S = requests.Session(); S.headers['user-agent'] = UA
WH = {'x-key': WKEY} if WKEY else {}
def jload(p, d):
    try: return json.load(open(p))
    except Exception: return d
failed = jload(DONE + '/_state/failed.json', {})
pstats = jload(DONE + '/_state/provider_stats.json', {})

# ---------- 대상 목록: ids.txt → (소진되면) 흥행 계보 hits 큐 ----------
def done_or_skip(v):
    return (os.path.exists('%s/%s/transcript.ko.txt' % (DONE, v)) or os.path.exists('%s/%s/nosubs.json' % (DONE, v))
            or failed.get(v, {}).get('n', 0) >= 3)
def hits_queue():
    c = []
    try:
        lj = json.load(open(PRIV + '/hot/lineage.json'))
        for l in lj.get('lines', []):
            for t in l.get('top') or []: c.append((t.get('v') or 0, t['id'], 'lineage:' + l.get('key', '')))
    except Exception as e: print('lineage 읽기 실패', e)
    try:
        nj = json.load(open(PRIV + '/newhit/data.json'))
        for r in nj.get('rows', []): c.append((r.get('v') or 0, r['id'], 'newhit'))
    except Exception as e: print('newhit 읽기 실패', e)
    c.sort(key=lambda x: -x[0]); return c
ids, src = [], {}
for l in open(LIST):
    v = l.strip().split()[0] if l.strip() else ''
    if re.fullmatch(r'[\w-]{11}', v) and v not in src and not done_or_skip(v): ids.append(v); src[v] = 'ids.txt'
left_main = len(ids)
if len(ids) < N:
    for _, v, s in hits_queue():
        if re.fullmatch(r'[\w-]{11}', v) and v not in src and not done_or_skip(v): ids.append(v); src[v] = s
left_all = len(ids)
ids = ids[:N]
print('이번 대상 %d편 (목록 남은 %d · hits 큐 포함 %d)' % (len(ids), left_main, left_all), flush=True)

# ---------- 자막 파서 ----------
def ts(ms):
    s = int(ms) // 1000; return '%02d:%02d:%02d' % (s // 3600, s // 60 % 60, s % 60)
def from_json3(body):
    j = json.loads(body) if isinstance(body, str) else body; rows = []
    for e in j.get('events', []):
        t = ''.join(s.get('utf8', '') for s in (e.get('segs') or [])).replace('\n', ' ').strip()
        if t: rows.append((e.get('tStartMs', 0), t))
    return rows
def from_vtt(body):
    roll = '<c>' in body; rows = []
    for blk in body.split('\n\n'):
        m = re.search(r'(\d+):(\d+):(\d+)\.(\d+) --> (\d+):(\d+):(\d+)\.(\d+)', blk)
        if not m: continue
        g = [int(x) for x in m.groups()]
        ms = ((g[0] * 60 + g[1]) * 60 + g[2]) * 1000 + g[3]; me = ((g[4] * 60 + g[5]) * 60 + g[6]) * 1000 + g[7]
        lines = [html.unescape(re.sub(r'<[^>]+>', '', x)).strip() for x in blk.split('\n')[1:]]
        lines = [x for x in lines if x]
        if not lines: continue
        if roll:
            if me - ms <= 20: continue
            t = lines[-1]
        else: t = ' '.join(lines)
        if not rows or t != rows[-1][1]: rows.append((ms, t))
    return rows
def from_ttml(body):
    rows = []
    for m in re.finditer(r'<p[^>]*begin="([\d:.]+)"[^>]*>(.*?)</p>', body, re.S):
        h, mi, s = (['0', '0'] + m.group(1).split(':'))[-3:]
        ms = int((int(h) * 3600 + int(mi) * 60 + float(s)) * 1000)
        t = html.unescape(re.sub(r'<[^>]+>', ' ', m.group(2))).strip()
        if t: rows.append((ms, re.sub(r'\s+', ' ', t)))
    return rows
def parse_any(b):
    b = b.lstrip('\ufeff')
    if b.startswith('{'): return from_json3(b)
    if 'WEBVTT' in b[:20]: return from_vtt(b)
    if '<tt' in b[:300] or '<p ' in b: return from_ttml(b)
    return []

class NoSubs(Exception): pass
class Gone(Exception): pass
class LoginReq(Exception): pass   # 이 편만 로그인 요구(비공개·연령제한 의심) — 공급자 탓으로 세지 않음

# ---------- 공급자 ----------
def w_url(i): return WORKERS[i % len(WORKERS)]
def prov_worker(wi, clients):
    def f(v, ctx):
        r = S.get(w_url(wi), params={'v': v, 'c': clients, 'tries': 1}, headers=WH, timeout=45)
        if r.status_code == 403 and r.text.startswith('forbidden'): raise Exception('워커 키 거절')
        d = r.json()
        if d.get('meta') and not ctx.get('wmeta'): ctx['wmeta'] = d['meta']
        if d.get('storyboard') and not ctx.get('sb'): ctx['sb'] = d['storyboard']
        if d.get('ok'): return from_json3(d['body']), {'client': d.get('client'), 'lang': d.get('lang'), 'kind': d.get('kind'), 'colo': d.get('colo')}
        if d.get('nosubs'): raise NoSubs(str(d.get('langs')))
        sts = d.get('sts') or []
        if sts and all(x.get('status') == 'ERROR' for x in sts) and re.search(r'삭제|없는|존재하지|unavailable|removed|terminated|비공개|private', ' '.join(x.get('reason', '') for x in sts)):
            raise Gone(sts[0].get('reason'))
        if sts and all(x.get('status') == 'LOGIN_REQUIRED' for x in sts): raise LoginReq('LOGIN_REQUIRED ' + (sts[0].get('reason') or '')[:40])
        raise Exception(str((d.get('log') or ['?'])[-1])[:120])
    return f
def inv_get(host, path, via, params=None, timeout=25):
    u = 'https://%s%s' % (host, path)
    if params: u += ('&' if '?' in u else '?') + '&'.join('%s=%s' % kv for kv in params.items())
    if via is None: return S.get(u, timeout=timeout)
    return S.get(w_url(via) + '/proxy', params={'u': u}, headers=WH, timeout=timeout + 10)
def prov_inv(host, via=None):
    def f(v, ctx):
        r = inv_get(host, '/api/v1/captions/' + v, via)
        if r.status_code != 200: raise Exception('HTTP %d' % r.status_code)
        caps = r.json().get('captions', [])
        ko = [c for c in caps if c.get('languageCode', '').startswith('ko')]
        if not ko:
            if caps: raise NoSubs('ko없음 %d트랙' % len(caps))
            raise Exception('트랙 0')
        c = sorted(ko, key=lambda c: 'auto' in c.get('label', ''))[0]
        b = inv_get(host, c['url'], via, timeout=40).text
        rows = from_vtt(b)
        if len(rows) <= 5: raise Exception('빈자막')
        return rows, {'lang': 'ko', 'kind': 'asr' if 'auto' in c.get('label', '') else 'manual'}
    return f
def prov_piped(api):
    def f(v, ctx):
        r = S.get(api.rstrip('/') + '/streams/' + v, timeout=25)
        if r.status_code != 200: raise Exception('HTTP %d' % r.status_code)
        d = r.json()
        if d.get('error'): raise Exception(str(d.get('error'))[:80])
        subs = [s for s in d.get('subtitles') or [] if (s.get('code') or '').startswith('ko')]
        if not subs:
            if d.get('subtitles'): raise NoSubs('ko없음')
            raise Exception('자막목록 0')
        s = sorted(subs, key=lambda s: bool(s.get('autoGenerated')))[0]
        rows = parse_any(S.get(s['url'], timeout=40).text)
        if len(rows) <= 5: raise Exception('빈자막')
        return rows, {'lang': 'ko', 'kind': 'asr' if s.get('autoGenerated') else 'manual'}
    return f
def prov_ytdlp(v, ctx):
    od = '/tmp/yd'; os.makedirs(od, exist_ok=True)
    for p in glob.glob(od + '/%s*' % v): os.remove(p)
    p = subprocess.run(['yt-dlp', '--no-warnings', '--skip-download', '--write-subs', '--write-auto-subs', '--sub-langs', 'ko.*,ko',
                        '--sub-format', 'json3', '-o', od + '/%(id)s.%(ext)s', 'https://www.youtube.com/watch?v=' + v], capture_output=True, text=True, timeout=90)
    fs = sorted(glob.glob(od + '/%s*.json3' % v), key=lambda x: ('orig' in x, len(x)))
    if not fs:
        err = (p.stderr or p.stdout).strip().splitlines()
        if p.returncode == 0: raise NoSubs('yt-dlp 자막 없음')
        raise Exception((err[-1] if err else 'rc%d' % p.returncode)[:120])
    return from_json3(open(fs[0]).read()), {'lang': 'ko', 'kind': 'asr' if 'orig' in fs[0] or '-' not in os.path.basename(fs[0]) else '?'}
def prov_yta(v, ctx):
    from youtube_transcript_api import YouTubeTranscriptApi
    tr = YouTubeTranscriptApi().fetch(v, languages=['ko'])
    rows = [(int(s.start * 1000), s.text.replace('\n', ' ')) for s in tr]
    if len(rows) <= 5: raise Exception('빈자막')
    return rows, {'lang': 'ko', 'kind': 'asr' if getattr(tr, 'is_generated', False) else 'manual'}
def prov_ytjs(v, ctx):
    p = subprocess.run(['node', os.environ.get('YTJS_SCRIPT', os.path.dirname(os.path.abspath(__file__)) + '/ytjs_tr.mjs'), v], capture_output=True, text=True, timeout=60,
                       cwd=os.environ.get('YTJS_DIR', '.'))
    try: d = json.loads(p.stdout.strip().splitlines()[-1])
    except Exception: raise Exception(((p.stderr or p.stdout) or 'no output').strip()[-120:])
    if d.get('ok'): return [tuple(x) for x in d['rows']], {'lang': 'ko', 'kind': d.get('kind')}
    raise Exception(str(d.get('err'))[:120])

def inv_hosts():
    hs = []
    try:
        r = S.get('https://api.invidious.io/instances.json', params={'sort_by': 'health'}, timeout=20).json()
        for name, m in r:
            if m.get('type') == 'https' and m.get('api') is not False and not re.search(r'ygg|onion|i2p|\.loki$', name):
                hs.append(name)
    except Exception as e: print('Invidious 목록 갱신 실패', str(e)[:80])
    for h in ['yt.chocolatemoo53.com', 'inv.nadeko.net']:
        if h not in hs: hs.append(h)
    # 누적 성적 좋은 순 + 목록 순
    hs = hs[:8]
    hs.sort(key=lambda h: -(pstats.get('inv:' + h, {}).get('ok', 0) + 1) / (pstats.get('inv:' + h, {}).get('ok', 0) + pstats.get('inv:' + h, {}).get('fail', 0) + 2))
    return hs[:5]
def piped_apis():
    a = []
    try:
        for x in S.get('https://piped-instances.kavin.rocks/', timeout=20).json():
            if x.get('api_url') and x.get('uptime_24h', 100) > 50: a.append(x['api_url'])
    except Exception as e: print('Piped 목록 갱신 실패', str(e)[:80])
    for u in ['https://pipedapi.kavin.rocks']:
        if u not in a: a.append(u)
    return a[:2]

INV = inv_hosts(); PIP = piped_apis()
print('Invidious:', INV, '/ Piped:', PIP, '/ 워커', len(WORKERS), '개', flush=True)
# 실행 위치(러너 직접 ↔ Cloudflare 워커)가 번갈아 오도록 섞어 배치
TP = [('w1:ANDROID', prov_worker(0, 'ANDROID')), ('inv:' + INV[0], prov_inv(INV[0])), ('w2:IOS', prov_worker(1, 'IOS')),
      ('yt-dlp+bgutil', prov_ytdlp), ('w3:ANDROID,IOS', prov_worker(2, 'ANDROID,IOS'))]
if len(INV) > 1: TP.append(('invw2:' + INV[1], prov_inv(INV[1], via=1)))
TP.append(('youtube-transcript-api', prov_yta))
TP.append(('w2:TV/EMBED/MWEB/VR', prov_worker(1, 'TVHTML5,WEB_EMBEDDED_PLAYER,MWEB,ANDROID_VR')))
for h in INV[1:]: TP.append(('inv:' + h, prov_inv(h)))
TP.append(('youtubei.js', prov_ytjs))
TP.append(('invw3:' + INV[0], prov_inv(INV[0], via=2)))
for a in PIP: TP.append(('piped:' + re.sub(r'^https?://', '', a), prov_piped(a)))
TP.append(('w3:IOS', prov_worker(2, 'IOS')))
TP.append(('w1:ANDROID_VR', prov_worker(0, 'ANDROID_VR')))
print('자막 공급자 %d개:' % len(TP), ' → '.join(n for n, _ in TP), flush=True)

# ---------- 공급자 성적 ----------
run_stat = {}   # 이번 실행: name -> {ok, fail, nosub, consec, skipped, sec}
def rs(name): return run_stat.setdefault(name, {'ok': 0, 'fail': 0, 'nosub': 0, 'login': 0, 'consec': 0, 'skipped': 0, 'sec': 0.0, 'last_err': ''})
def mark(name, kind, sec, err=''):
    r = rs(name); r['sec'] += sec
    p = pstats.setdefault(name, {'ok': 0, 'fail': 0, 'nosub': 0, 'consec_fail': 0})
    if kind == 'ok': r['ok'] += 1; r['consec'] = 0; p['ok'] += 1; p['consec_fail'] = 0; p['last_ok'] = time.strftime('%Y-%m-%d %H:%M')
    elif kind == 'login': r['login'] += 1; p['login'] = p.get('login', 0) + 1
    elif kind == 'nosub': r['nosub'] += 1; r['consec'] = 0; p['nosub'] = p.get('nosub', 0) + 1; p['consec_fail'] = 0
    else:
        r['fail'] += 1; r['consec'] += 1; r['last_err'] = err; p['fail'] += 1; p['consec_fail'] = p.get('consec_fail', 0) + 1
        p['last_fail'] = time.strftime('%Y-%m-%d %H:%M'); p['last_err'] = err[:150]
def alive(name): return rs(name)['consec'] < 3

def run_chain(chain, k, v, ctx):
    order = chain[k % len(chain):] + chain[:k % len(chain)]
    errs = []; logins = 0
    for name, fn in order:
        if not alive(name): rs(name)['skipped'] += 1; continue
        if logins >= 2 and name.startswith('w'): continue   # 워커 2곳이 같은 편에 로그인 요구 → 남은 워커는 이 편 생략
        t0 = time.time()
        try:
            res = fn(v, ctx); mark(name, 'ok', time.time() - t0); return res, name, errs
        except NoSubs as e:
            mark(name, 'nosub', time.time() - t0); return None, name, errs + ['%s:nosubs:%s' % (name, e)]
        except LoginReq as e:
            mark(name, 'login', time.time() - t0); logins += 1; errs.append('%s:login:%s' % (name, e)); continue
        except Gone as e:
            mark(name, 'nosub', time.time() - t0); return None, name, errs + ['%s:gone:%s' % (name, e)]
        except Exception as e:
            msg = (type(e).__name__ + ':' + str(e))[:150]; mark(name, 'fail', time.time() - t0, msg); errs.append('%s:%s' % (name, msg))
    return None, None, errs

# ---------- 메타 / 댓글 ----------
QUOTA = {'dead': False}
# Data API 일일 사용 상한(우리 수집기 몫): 쿼터 날짜는 태평양시 자정(=KST 17:00)에 바뀜
CAP = int(os.environ.get('DATAAPI_CAP', '3000'))
def _ptday(): return time.strftime('%Y-%m-%d', time.gmtime(time.time() - 8 * 3600))
usage = jload(DONE + '/_state/dataapi_usage.json', {})
if usage.get('day') != _ptday(): usage = {'day': _ptday(), 'units': 0, 'cap': CAP}
def spend(u):
    if QUOTA['dead']: raise Exception('DataAPI 쿼터 소진(이번 실행 중지)')
    if usage['units'] + u > CAP: raise Exception('DataAPI 일일 상한 %d유닛 도달 — 건너뜀' % CAP)
    usage['units'] += u
def dataapi_meta(v):
    spend(1)
    r = S.get('https://www.googleapis.com/youtube/v3/videos', params={'part': 'snippet,statistics,contentDetails', 'id': v, 'key': KEY}, timeout=30).json()
    if 'error' in r:
        if 'quota' in json.dumps(r['error']).lower(): QUOTA['dead'] = True; print('  Data API 쿼터 소진 — 이번 실행은 워커 메타로 대체', flush=True)
        raise Exception('DataAPI ' + str(r['error'].get('message'))[:80])
    if not isinstance(r.get('items'), list): raise Exception('DataAPI items 없음(응답 이상)')
    it = (r.get('items') or [None])[0]
    if not it: return None
    sn, st, cd = it['snippet'], it.get('statistics', {}), it['contentDetails']
    m = re.fullmatch(r'P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?', cd['duration'])
    dur = sum(int(x or 0) * k for x, k in zip(m.groups(), [86400, 3600, 60, 1])) if m else None
    meta = {'id': v, 'title': sn['title'], 'channel': sn['channelTitle'], 'channel_id': sn['channelId'], 'upload_date': sn['publishedAt'],
            'duration': dur, 'view_count': int(st.get('viewCount', 0)), 'like_count': int(st['likeCount']) if 'likeCount' in st else None,
            'comment_count': int(st['commentCount']) if 'commentCount' in st else None, 'description': sn.get('description', ''), 'tags': sn.get('tags', []),
            'thumbnail': (sn.get('thumbnails', {}).get('maxres') or sn.get('thumbnails', {}).get('high') or {}).get('url'), 'source': 'youtube-data-api'}
    try:
        spend(1)
        c = S.get('https://www.googleapis.com/youtube/v3/channels', params={'part': 'statistics', 'id': sn['channelId'], 'key': KEY}, timeout=30).json()
        ci = (c.get('items') or [{}])[0].get('statistics', {})
        meta['channel_subscribers'] = int(ci['subscriberCount']) if ci.get('subscriberCount') else None
    except Exception: pass
    return meta
IMETA = {'consec': 0}
def inv_meta(v):
    # Invidious /api/v1/videos — 업로드일·좋아요·태그·구독자 문구 (Data API 대신). 연속 4회 실패하면 이번 실행에선 그만.
    if IMETA['consec'] >= 4: return None
    for h, via in ((INV[0], None), (INV[0], 1), (INV[-1], None)):
        try:
            r = inv_get(h, '/api/v1/videos/%s?fields=title,author,authorId,published,lengthSeconds,viewCount,likeCount,keywords,subCountText,description,storyboards' % v, via, timeout=15)
            if r.status_code != 200: continue
            d = r.json()
            if d.get('title'): IMETA['consec'] = 0; d['_host'] = h; return d
        except Exception: pass
    IMETA['consec'] += 1
    return None
def build_meta(v, ctx):
    # 1순위 워커 player 응답, 2순위 Invidious, 마지막 Data API(상한 안에서)
    m = ctx.get('wmeta'); im = inv_meta(v)
    if m or im:
        meta = {'id': v, 'title': (m or {}).get('title') or (im or {}).get('title'), 'channel': (m or {}).get('author') or (im or {}).get('author'),
                'channel_id': (m or {}).get('channelId') or (im or {}).get('authorId'), 'duration': int((m or {}).get('lengthSeconds') or (im or {}).get('lengthSeconds') or 0),
                'view_count': int((m or {}).get('viewCount') or (im or {}).get('viewCount') or 0), 'description': (m or {}).get('shortDescription') or (im or {}).get('description'),
                'source': '+'.join(x for x, y in (('innertube-player', m), ('invidious', im)) if y)}
        if im:
            meta.update({'upload_date': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(im['published'])) if im.get('published') else None,
                         'like_count': im.get('likeCount'), 'tags': im.get('keywords') or [], 'channel_subscribers_text': im.get('subCountText')})
            if not ctx.get('sb'):
                sb = [x for x in im.get('storyboards') or [] if x.get('templateUrl', '').startswith('https://i.ytimg.com')]
                if sb: ctx['sb'] = max(sb, key=lambda x: x.get('width', 0))
        return meta
    if KEY:
        try: return dataapi_meta(v)
        except Exception as e: print('  meta(Data API) 실패', str(e)[:80])
    return None
def c_dataapi(v, ctx):
    if not KEY: raise Exception('키 없음')
    spend(1)
    r = S.get('https://www.googleapis.com/youtube/v3/commentThreads', params={'part': 'snippet', 'videoId': v, 'order': 'relevance', 'maxResults': 100, 'textFormat': 'plainText', 'key': KEY}, timeout=30)
    if r.status_code == 403 and 'commentsDisabled' in r.text: raise NoSubs('댓글 막힘')
    if r.status_code != 200:
        if 'quota' in r.text.lower(): QUOTA['dead'] = True
        raise Exception('HTTP %d %s' % (r.status_code, r.text[:80]))
    return [{'text': t['snippet']['topLevelComment']['snippet']['textDisplay'], 'likes': t['snippet']['topLevelComment']['snippet'].get('likeCount', 0),
             'replies': t['snippet'].get('totalReplyCount', 0), 'published': t['snippet']['topLevelComment']['snippet'].get('publishedAt'),
             'author': t['snippet']['topLevelComment']['snippet'].get('authorDisplayName')} for t in r.json().get('items', [])], 'data-api(relevance)'
def c_ycd(v, ctx):
    from youtube_comment_downloader import YoutubeCommentDownloader, SORT_BY_POPULAR
    cs = []
    for c in YoutubeCommentDownloader().get_comments_from_url('https://www.youtube.com/watch?v=' + v, sort_by=SORT_BY_POPULAR):
        if c.get('reply'): continue
        cs.append({'text': c['text'], 'likes': c.get('votes'), 'replies': c.get('replies'), 'published': c.get('time'), 'author': c.get('author')})
        if len(cs) >= 100: break
    if not cs: raise Exception('0개')
    return cs, 'youtube-comment-downloader(popular)'
def c_inv(host, via=None):
    def f(v, ctx):
        cs, cont = [], None
        for _ in range(6):
            r = inv_get(host, '/api/v1/comments/' + v + '?sort_by=top' + ('&continuation=' + cont if cont else ''), via)
            if r.status_code != 200: raise Exception('HTTP %d' % r.status_code)
            d = r.json()
            for c in d.get('comments', []):
                cs.append({'text': c.get('content'), 'likes': c.get('likeCount'), 'replies': (c.get('replies') or {}).get('replyCount', 0), 'published': c.get('published'), 'author': c.get('author')})
            cont = d.get('continuation')
            if len(cs) >= 100 or not cont: break
        if not cs: raise Exception('0개')
        return cs[:100], 'invidious(top):' + host
    return f
CP = [('c:youtube-comment-downloader', c_ycd), ('c:inv:' + INV[0], c_inv(INV[0])), ('c:invw:' + INV[0], c_inv(INV[0], via=1))]
if len(INV) > 1: CP.append(('c:inv:' + INV[1], c_inv(INV[1])))
CP.append(('c:data-api', c_dataapi))   # 마지막 폴백(일일 상한 안에서)
print('댓글 공급자 %d개:' % len(CP), ' → '.join(n for n, _ in CP), flush=True)

# ---------- 장면·규칙 통계 ----------
def inv_storyboard(v):
    for h in INV[:2]:
        try:
            sb = inv_get(h, '/api/v1/videos/%s?fields=storyboards' % v, None).json().get('storyboards') or []
            sb = [x for x in sb if x.get('templateUrl', '').startswith('https://i.ytimg.com')]
            if sb: return max(sb, key=lambda x: x.get('width', 0))
        except Exception: pass
    return None
def frames(v, spec, dur, d):
    n = 0
    try:
        from PIL import Image
        if isinstance(spec, dict):
            tpl = spec['templateUrl']; w, h, cnt, cols, rows, iv = (int(spec[k]) for k in ('width', 'height', 'count', 'storyboardWidth', 'storyboardHeight', 'interval'))
            mk = lambda pg: tpl.replace('$M', str(pg))
        else:
            p = spec.split('|'); base = p[0]; L = len(p) - 2
            w, h, cnt, cols, rows, iv, name, sigh = p[-1].split('#'); w, h, cnt, cols, rows, iv = map(int, (w, h, cnt, cols, rows, iv))
            mk = lambda pg: base.replace('$L', str(L)).replace('$N', name.replace('$M', str(pg))) + '&sigh=' + sigh
        per = cols * rows; pages = {}
        for k, f in enumerate([.1, .3, .5, .75, .95], 1):
            idx = min(cnt - 1, int(dur * f * 1000 / iv)) if iv else int(cnt * f)
            pg, cell = divmod(idx, per)
            if pg not in pages: pages[pg] = Image.open(io.BytesIO(S.get(mk(pg), timeout=30).content)).convert('RGB')
            im = pages[pg]; x, y = cell % cols * w, cell // cols * h
            im.crop((x, y, x + w, y + h)).save('%s/f%d.jpg' % (d, k), quality=92); n += 1
    except Exception as e: print('  frames 실패', str(e)[:80])
    return n
SENT = re.compile(r'(?<=[다요죠까네오냐지라군])[.?!]?\s+')
NARR = re.compile(r'(니다|니까)[?!.]?$')
def rule_stats(rows, dur):
    text = ' '.join(t for _, t in rows)
    sents = [s for s in SENT.split(text) if s.strip()]
    hook = ' '.join(t for ms, t in rows if ms < 60000)
    return {'chars': len(text.replace(' ', '')), 'segments': len(rows), 'sentences_est': len(sents),
            'chars_per_min': round(len(text.replace(' ', '')) / (dur / 60), 1) if dur else None,
            'hook60s_chars': len(hook.replace(' ', '')), 'hook60s_text': hook[:400],
            'dialogue_ratio_est': round(1 - sum(bool(NARR.search(s.strip())) for s in sents) / max(1, len(sents)), 3),
            'note': '규칙 기반 추정(LLM 없음). 자동자막엔 따옴표·문장부호가 거의 없어 문장 수는 어미 기준 추정. dialogue_ratio_est = 해설 어미(-니다/-니까)로 끝나지 않는 문장 비율(대사 비율 대리값, 거침).'}

# ---------- 한 편 처리 ----------
def process(v, k):
    d = '%s/%s' % (OUT, v); os.makedirs(d, exist_ok=True); t0 = time.time(); ctx = {}
    res, pname, errs = run_chain(TP, k, v, ctx)
    meta = build_meta(v, ctx) if (res is not None or (errs and ':nosubs:' in errs[-1])) else None
    if res is None and pname and errs and ':gone:' in errs[-1]:
        json.dump({'gone': True, 'by': pname, 'reason': errs[-1], 'at': time.strftime('%Y-%m-%d')}, open(d + '/nosubs.json', 'w'), ensure_ascii=False); failed.pop(v, None)
        print('GONE  %s (%s)' % (v, errs[-1][:80]), flush=True); return 'gone'
    if res is None and pname and any(':nosubs:' in e for e in errs[-1:]):
        json.dump({'nosubs': True, 'by': pname, 'detail': errs[-1]}, open(d + '/nosubs.json', 'w'), ensure_ascii=False)
        if meta: json.dump(meta, open(d + '/meta.json', 'w'), ensure_ascii=False, indent=1)
        print('NOSUB %s (%s)' % (v, errs[-1][:100]), flush=True); failed.pop(v, None); return 'nosub'
    if res is None and KEY and any(':login:' in e for e in errs):
        # 로그인 요구만 나온 편: Data API 1유닛으로 삭제·비공개 확인(상한 안에서)
        try:
            spend(1)
            r = S.get('https://www.googleapis.com/youtube/v3/videos', params={'part': 'id', 'id': v, 'key': KEY}, timeout=30).json()
            if 'error' in r:
                if 'quota' in json.dumps(r['error']).lower(): QUOTA['dead'] = True
            elif not r.get('items'):
                json.dump({'gone': True, 'by': 'data-api(비공개·삭제 확인)', 'reason': errs[-1], 'at': time.strftime('%Y-%m-%d')}, open(d + '/nosubs.json', 'w'), ensure_ascii=False); failed.pop(v, None)
                print('GONE  %s (로그인 요구 + Data API 항목 없음 → 비공개·삭제)' % v, flush=True); return 'gone'
        except Exception as e: errs.append('gonecheck:' + str(e)[:60])
    if res is None:
        import shutil; shutil.rmtree(d, ignore_errors=True)
        print('FAIL  %s 공급자 %d곳 실패: %s' % (v, len(errs), ' | '.join(e[:60] for e in errs[:4])), flush=True)
        return ('fail', errs)
    rows, info = res; info['via'] = pname
    if meta: meta['captured_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()); meta['queue'] = src.get(v); json.dump(meta, open(d + '/meta.json', 'w'), ensure_ascii=False, indent=1)
    cres, cname, cerrs = run_chain(CP, 0, v, ctx)   # 댓글은 고정 우선순위(ycd → Invidious → Data API)
    cs, csrc = (cres if cres else ([], 'fail:' + ' | '.join(e[:50] for e in cerrs[:3])))
    json.dump({'source': csrc, 'provider': cname, 'count': len(cs), 'items': cs}, open(d + '/comments.json', 'w'), ensure_ascii=False, indent=1)
    try:
        r = S.get('https://i.ytimg.com/vi/%s/maxresdefault.jpg' % v, timeout=30)
        if r.status_code != 200: r = S.get('https://i.ytimg.com/vi/%s/hqdefault.jpg' % v, timeout=30)
        open(d + '/thumb.jpg', 'wb').write(r.content)
    except Exception: pass
    dur = (meta or {}).get('duration') or 0
    spec = ctx.get('sb') or inv_storyboard(v)
    nf = frames(v, spec, dur, d) if spec and dur else 0
    with open(d + '/transcript.ko.txt', 'w') as f:
        f.write('# %s | %s | 자막:%s(%s) via %s\n' % (v, (meta or {}).get('title', ''), info.get('lang'), info.get('kind'), pname))
        for ms, t in rows: f.write('[%s] %s\n' % (ts(ms), t))
    json.dump({**rule_stats(rows, dur), 'transcript_source': info, 'tried_before': errs, 'frames': nf}, open(d + '/stats.json', 'w'), ensure_ascii=False, indent=1)
    failed.pop(v, None)
    print('OK    %s 줄%d 자막=%s 댓글=%d(%s) 장면=%d %.0fs' % (v, len(rows), pname, len(cs), cname, nf, time.time() - t0), flush=True)
    return 'ok'

res_count = {'ok': 0, 'nosub': 0, 'gone': 0, 'fail': 0}
retry = []
T_START = time.time(); BUDGET = float(os.environ.get('TIME_BUDGET', '5000'))
for k, v in enumerate(ids):
    if time.time() - T_START > BUDGET: print('시간 예산 초과 — 여기서 멈춤'); break
    try: r = process(v, k)
    except Exception as e: r = ('fail', ['crash:' + str(e)[:100]]); traceback.print_exc()
    if isinstance(r, tuple): retry.append((v, r[1]))
    else: res_count[r] += 1
    time.sleep(random.uniform(1, 4))
# 재시도 큐: 실패 편을 한 번 더(공급자 연속실패 카운터는 그대로 — 아직 살아있는 공급자만)
if retry:
    print('\n--- 재시도 큐 %d편 ---' % len(retry), flush=True)
    for j, (v, errs0) in enumerate(retry):
        time.sleep(random.uniform(2, 5))
        try: r = process(v, j + 7)
        except Exception as e: r = ('fail', ['crash:' + str(e)[:100]])
        if isinstance(r, tuple):
            f = failed.setdefault(v, {'n': 0}); f['n'] += 1; f['last'] = (r[1] or errs0)[-6:]; f['at'] = time.strftime('%Y-%m-%d %H:%M'); res_count['fail'] += 1
        else: res_count[r] += 1

# ---------- 저장·표 ----------
for n, p in pstats.items():
    t = p.get('ok', 0) + p.get('fail', 0); p['rate'] = round(p.get('ok', 0) / t, 3) if t else None
json.dump(failed, open(OUT + '/_state/failed.json', 'w'), ensure_ascii=False, indent=1)
json.dump(pstats, open(OUT + '/_state/provider_stats.json', 'w'), ensure_ascii=False, indent=1)
json.dump(usage, open(OUT + '/_state/dataapi_usage.json', 'w'), ensure_ascii=False, indent=1)
print('Data API 사용(쿼터일 %s): %d / 상한 %d 유닛' % (usage['day'], usage['units'], CAP))
summary = {'run': RUN, 'dataapi_units_today': usage['units'], 'at': time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime()), 'n_target': len(ids), 'result': res_count,
           'left_main_before': left_main, 'left_with_hits_before': left_all, 'providers': run_stat, 'order_transcript': [n for n, _ in TP], 'order_comments': [n for n, _ in CP],
           'elapsed_s': round(time.time() - T_START)}
json.dump(summary, open(OUT + '/_state/runs/%s.json' % RUN, 'w'), ensure_ascii=False, indent=1)
print('\n=== 결과: %s / 대상 %d편, %.0f초 ===' % (res_count, len(ids), time.time() - T_START))
print('%-34s %4s %4s %5s %5s %5s %6s  %s' % ('공급자', '성공', '실패', '자막X', '로그인', '건너뜀', '평균초', '마지막 오류'))
for n, r in run_stat.items():
    tot = r['ok'] + r['fail'] + r['nosub'] + r['login']
    print('%-34s %4d %4d %5d %5d %5d %6.1f  %s' % (n, r['ok'], r['fail'], r['nosub'], r['login'], r['skipped'], r['sec'] / tot if tot else 0, r['last_err'][:70]))
