# 원본 흥행작 무인 수집 (토큰·LLM 0)
# 대본: Cloudflare 워커(godsunbi-subs, ANDROID/IOS 플레이어 → 한국어 자막 json3) → 실패 시 Invidious 공개 인스턴스 VTT
# 메타·댓글: YouTube Data API v3 무료 쿼터(videos/channels/commentThreads) → 댓글 실패 시 youtube-comment-downloader
# 장면: storyboard(i.ytimg.com/sb, 영상 다운로드 없음) 10·30·50·75·95% 지점 → f1~f5.jpg, 썸네일 thumb.jpg
# 사용: python3 origsubs.py <id목록파일> <완료폴더(orig-out 체크아웃)> <N>
import sys, os, json, re, time, io, html
import requests
LIST, DONE, N = sys.argv[1], sys.argv[2], int(sys.argv[3])
W = os.environ.get('SUBS_WORKER', 'https://godsunbi-subs.chany2m4655.workers.dev')
KEY = os.environ.get('YT_API_KEY', '')
INV = ['yt.chocolatemoo53.com', 'inv.nadeko.net']
OUT = 'out'; os.makedirs(OUT + '/_state', exist_ok=True)
S = requests.Session(); S.headers['user-agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/142 Safari/537.36'
failp = DONE + '/_state/failed.json'
failed = json.load(open(failp)) if os.path.exists(failp) else {}
ids = []
for l in open(LIST):
    v = l.strip().split()[0] if l.strip() else ''
    if not re.fullmatch(r'[\w-]{11}', v) or v in ids: continue
    if os.path.exists('%s/%s/transcript.ko.txt' % (DONE, v)) or os.path.exists('%s/%s/nosubs.json' % (DONE, v)): continue
    if failed.get(v, {}).get('n', 0) >= 3: continue
    ids.append(v)
ids = ids[:N]
print('이번 대상 %d편' % len(ids), flush=True)

def ts(ms):
    s = int(ms) // 1000; return '%02d:%02d:%02d' % (s // 3600, s // 60 % 60, s % 60)
def from_json3(body):
    j = json.loads(body); rows = []
    for e in j.get('events', []):
        t = ''.join(s.get('utf8', '') for s in (e.get('segs') or [])).replace('\n', ' ').strip()
        if t: rows.append((e.get('tStartMs', 0), t))
    return rows
def from_vtt(body):
    # 유튜브 자동자막 VTT 는 롤업 형식: 각 큐의 마지막 줄이 새 말, 10ms 짜리 큐는 직전 줄 고정용(건너뜀).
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
def transcript(v):
    log = []
    for a in range(int(os.environ.get('WORKER_TRIES', '3'))):
        try:
            r = S.get(W, params={'v': v, 'tries': 2}, timeout=60); d = r.json()
            if d.get('ok'):
                return from_json3(d['body']), {'via': 'cf-worker', 'client': d.get('client'), 'lang': d.get('lang'), 'kind': d.get('kind'), 'calls': a + 1}, d
            if d.get('nosubs'): return None, {'nosubs': True, 'langs': d.get('langs')}, d
            log.append(d.get('log', ['?'])[-1])
        except Exception as e: log.append('worker:' + str(e)[:80])
        time.sleep(2 + a)
    for h in INV:
        try:
            r = S.get('https://%s/api/v1/captions/%s' % (h, v), timeout=30)
            caps = r.json().get('captions', [])
            ko = [c for c in caps if c.get('languageCode', '').startswith('ko')]
            if not ko: log.append('%s:ko없음(%d)' % (h, len(caps))); continue
            c = sorted(ko, key=lambda c: 'auto' in c.get('label', ''))[0]
            b = S.get('https://%s%s' % (h, c['url']), timeout=60).text
            rows = from_vtt(b)
            if len(rows) > 5: return rows, {'via': 'invidious:' + h, 'lang': 'ko', 'kind': 'asr' if 'auto' in c.get('label', '') else 'manual'}, None
            log.append(h + ':빈자막')
        except Exception as e: log.append(h + ':' + str(e)[:60])
    return None, {'error': log}, None
def dataapi_meta(v):
    if not KEY: return None
    r = S.get('https://www.googleapis.com/youtube/v3/videos', params={'part': 'snippet,statistics,contentDetails', 'id': v, 'key': KEY}, timeout=30).json()
    it = (r.get('items') or [None])[0]
    if not it: return None
    sn, st, cd = it['snippet'], it.get('statistics', {}), it['contentDetails']
    m = re.fullmatch(r'P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?', cd['duration']) or [0] * 5
    dur = sum(int(x or 0) * k for x, k in zip(m.groups(), [86400, 3600, 60, 1])) if hasattr(m, 'groups') else None
    meta = {'id': v, 'title': sn['title'], 'channel': sn['channelTitle'], 'channel_id': sn['channelId'], 'upload_date': sn['publishedAt'],
            'duration': dur, 'view_count': int(st.get('viewCount', 0)), 'like_count': int(st['likeCount']) if 'likeCount' in st else None,
            'comment_count': int(st['commentCount']) if 'commentCount' in st else None, 'description': sn.get('description', ''), 'tags': sn.get('tags', []),
            'thumbnail': (sn.get('thumbnails', {}).get('maxres') or sn.get('thumbnails', {}).get('high') or {}).get('url'), 'source': 'youtube-data-api'}
    c = S.get('https://www.googleapis.com/youtube/v3/channels', params={'part': 'statistics', 'id': sn['channelId'], 'key': KEY}, timeout=30).json()
    ci = (c.get('items') or [{}])[0].get('statistics', {})
    meta['channel_subscribers'] = int(ci['subscriberCount']) if ci.get('subscriberCount') else None
    return meta
def comments(v):
    if KEY:
        r = S.get('https://www.googleapis.com/youtube/v3/commentThreads', params={'part': 'snippet', 'videoId': v, 'order': 'relevance', 'maxResults': 100, 'textFormat': 'plainText', 'key': KEY}, timeout=30)
        if r.status_code == 200:
            return [{'text': t['snippet']['topLevelComment']['snippet']['textDisplay'], 'likes': t['snippet']['topLevelComment']['snippet'].get('likeCount', 0),
                     'replies': t['snippet'].get('totalReplyCount', 0), 'published': t['snippet']['topLevelComment']['snippet'].get('publishedAt'),
                     'author': t['snippet']['topLevelComment']['snippet'].get('authorDisplayName')} for t in r.json().get('items', [])], 'data-api(relevance)'
    try:
        from youtube_comment_downloader import YoutubeCommentDownloader, SORT_BY_POPULAR
        cs = []
        for c in YoutubeCommentDownloader().get_comments_from_url('https://www.youtube.com/watch?v=' + v, sort_by=SORT_BY_POPULAR):
            if c.get('reply'): continue
            cs.append({'text': c['text'], 'likes': c.get('votes'), 'replies': c.get('replies'), 'published': c.get('time'), 'author': c.get('author')})
            if len(cs) >= 100: break
        return cs, 'youtube-comment-downloader(popular)'
    except Exception as e: return [], 'fail:' + str(e)[:80]
def inv_storyboard(v):
    # Invidious /api/v1/videos 의 storyboards[].templateUrl (i.ytimg.com 서명 URL, $M=페이지)
    for h in INV:
        try:
            sb = S.get('https://%s/api/v1/videos/%s' % (h, v), params={'fields': 'storyboards'}, timeout=30).json().get('storyboards') or []
            sb = [x for x in sb if x.get('templateUrl', '').startswith('https://i.ytimg.com')]
            if sb: return max(sb, key=lambda x: x.get('width', 0))
        except Exception: pass
    return None
def frames(v, spec, dur, d):
    n = 0
    try:
        from PIL import Image
        if isinstance(spec, dict):  # Invidious 형식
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
            if pg not in pages:
                u = mk(pg)
                pages[pg] = Image.open(io.BytesIO(S.get(u, timeout=30).content)).convert('RGB')
            im = pages[pg]; x, y = cell % cols * w, cell // cols * h
            im.crop((x, y, x + w, y + h)).save('%s/f%d.jpg' % (d, k), quality=92); n += 1
    except Exception as e: print('  frames 실패', e)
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
ok = 0
for v in ids:
    d = '%s/%s' % (OUT, v); os.makedirs(d, exist_ok=True); t0 = time.time()
    meta = None; apiok = False
    try: meta = dataapi_meta(v); apiok = bool(KEY)
    except Exception as e: print('  meta 실패', e)
    if apiok and not meta:
        json.dump({'gone': True, 'at': time.strftime('%Y-%m-%d')}, open(d + '/nosubs.json', 'w')); failed.pop(v, None); print('GONE %s 삭제·비공개 영상(Data API 항목 없음)' % v, flush=True); continue
    rows, info, wd = transcript(v)
    if not meta and wd and wd.get('meta'):
        m = wd['meta']; meta = {'id': v, 'title': m.get('title'), 'channel': m.get('author'), 'channel_id': m.get('channelId'), 'duration': int(m.get('lengthSeconds') or 0), 'view_count': int(m.get('viewCount') or 0), 'description': m.get('shortDescription'), 'source': 'innertube-player'}
    if meta: meta['captured_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()); json.dump(meta, open(d + '/meta.json', 'w'), ensure_ascii=False, indent=1)
    cs, csrc = comments(v)
    json.dump({'source': csrc, 'count': len(cs), 'items': cs}, open(d + '/comments.json', 'w'), ensure_ascii=False, indent=1)
    try:
        r = S.get('https://i.ytimg.com/vi/%s/maxresdefault.jpg' % v, timeout=30)
        if r.status_code != 200: r = S.get('https://i.ytimg.com/vi/%s/hqdefault.jpg' % v, timeout=30)
        open(d + '/thumb.jpg', 'wb').write(r.content)
    except Exception: pass
    dur = (meta or {}).get('duration') or 0
    spec = (wd or {}).get('storyboard') or inv_storyboard(v)
    nf = frames(v, spec, dur, d) if spec and dur else 0
    if rows:
        with open(d + '/transcript.ko.txt', 'w') as f:
            f.write('# %s | %s | 자막:%s(%s) via %s\n' % (v, (meta or {}).get('title', ''), info.get('lang'), info.get('kind'), info.get('via')))
            for ms, t in rows: f.write('[%s] %s\n' % (ts(ms), t))
        json.dump({**rule_stats(rows, dur), 'transcript_source': info, 'frames': nf}, open(d + '/stats.json', 'w'), ensure_ascii=False, indent=1)
        failed.pop(v, None); ok += 1
        print('OK   %s 줄%d 자막=%s 댓글=%d(%s) 장면=%d %.0fs' % (v, len(rows), info.get('via'), len(cs), csrc, nf, time.time() - t0), flush=True)
    elif info.get('nosubs'):
        json.dump(info, open(d + '/nosubs.json', 'w'), ensure_ascii=False); print('NOSUB %s 한국어 자막 없음 %s' % (v, info.get('langs')), flush=True)
    else:
        f = failed.setdefault(v, {'n': 0}); f['n'] += 1; f['last'] = info.get('error'); f['at'] = time.strftime('%Y-%m-%d %H:%M')
        print('FAIL %s %s' % (v, info.get('error')), flush=True)
json.dump(failed, open(OUT + '/_state/failed.json', 'w'), ensure_ascii=False, indent=1)
print('\n=== 결과: 성공 %d / 대상 %d ===' % (ok, len(ids)))
