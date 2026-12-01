# 자막·메타·댓글 무료 수집 방식 비교 시험 (토큰·LLM 없음). 결과: out/probe.json + 표 출력
import sys, os, json, re, subprocess, time, glob, traceback
import requests
IDS = sys.argv[1].split(',')
os.makedirs('out', exist_ok=True)
R = []
def rec(m, v, ok, note):
    note = re.sub(r'\s+', ' ', str(note))[:220]
    R.append({'method': m, 'id': v, 'ok': ok, 'note': note}); print(('OK  ' if ok else 'FAIL'), m, v, note, flush=True)
def sh(c, t=180):
    try: return subprocess.run(c, capture_output=True, text=True, timeout=t)
    except Exception as e: return subprocess.CompletedProcess(c, 1, '', str(e))
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36'
CL = {
 'WEB': ('1', '2.20251127.01.00', UA, {}),
 'ANDROID': ('3', '20.10.38', 'com.google.android.youtube/20.10.38 (Linux; U; Android 11) gzip', {'androidSdkVersion': 30}),
 'IOS': ('5', '20.10.4', 'com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3 like Mac OS X)', {'deviceModel': 'iPhone16,2'}),
 'TVHTML5_SIMPLY_EMBEDDED_PLAYER': ('85', '2.0', UA, {}),
 'ANDROID_VR': ('28', '1.62.27', 'com.google.android.apps.youtube.vr.oculus/1.62.27 (Linux; U; Android 12L; eureka-user Build/SQ3A.220605.009.A1) gzip', {'androidSdkVersion': 32, 'deviceModel': 'Quest 3'}),
}
def it(ep, c, body):
    n, ver, ua, extra = CL[c]
    b = {'context': {'client': {'clientName': c, 'clientVersion': ver, 'hl': 'ko', 'gl': 'KR', **extra}}, **body}
    return requests.post('https://www.youtube.com/youtubei/v1/%s?prettyPrint=false' % ep, json=b,
                         headers={'user-agent': ua, 'x-youtube-client-name': n, 'x-youtube-client-version': ver, 'origin': 'https://www.youtube.com'}, timeout=30)
for v in IDS:
    u = 'https://www.youtube.com/watch?v=' + v
    # 1) yt-dlp 기본 + 클라이언트별
    for c in ['default', 'tv_simply', 'web_embedded', 'android_vr', 'mweb', 'web_safari', 'tv']:
        a = ['yt-dlp', '--no-warnings', '--skip-download', '--write-auto-subs', '--write-subs', '--sub-langs', 'ko.*,ko', '--sub-format', 'json3/vtt/best', '-o', 'out/ytdlp_%s/%%(id)s.%%(ext)s' % c, '--print', 'after_move:%(view_count)s|%(like_count)s|%(comment_count)s', u]
        if c != 'default': a[1:1] = ['--extractor-args', 'youtube:player_client=' + c]
        p = sh(a); subs = glob.glob('out/ytdlp_%s/%s*' % (c, v))
        rec('yt-dlp:' + c, v, bool(subs), ('subs=%d ' % len(subs)) + (p.stdout.strip()[-80:] if subs else p.stderr.strip()[-200:]))
    # 2) youtube-transcript-api
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        t = YouTubeTranscriptApi().fetch(v, languages=['ko'])
        rec('youtube-transcript-api', v, True, 'snippets=%d first=%s' % (len(t.snippets), t.snippets[0].text[:20]))
    except Exception as e: rec('youtube-transcript-api', v, False, type(e).__name__ + ' ' + str(e).split('\n')[1:3].__str__())
    # 3) innertube player → captionTracks baseUrl (클라이언트별)
    for c in CL:
        try:
            r = it('player', c, {'videoId': v}); j = r.json() if r.headers.get('content-type', '').startswith('application/json') else {}
            st = (j.get('playabilityStatus') or {}); tr = (((j.get('captions') or {}).get('playerCaptionsTracklistRenderer') or {}).get('captionTracks') or [])
            ko = [x for x in tr if x.get('languageCode', '').startswith('ko')]
            txt = ''
            if ko:
                cr = requests.get(ko[0]['baseUrl'] + '&fmt=json3', headers={'user-agent': CL[c][2]}, timeout=30)
                try: txt = ''.join(s.get('utf8', '') for e in cr.json().get('events', []) for s in e.get('segs', []) or [])
                except Exception: txt = ''
            sb = ((j.get('storyboards') or {}).get('playerStoryboardSpecRenderer') or {}).get('spec', '')
            rec('innertube-player:' + c, v, len(txt) > 50, 'http=%s status=%s %s tracks=%d ko=%d textlen=%d storyboard=%s' % (r.status_code, st.get('status'), (st.get('reason') or '')[:60], len(tr), len(ko), len(txt), bool(sb)))
            if sb and not os.path.exists('out/sb_%s.txt' % v): open('out/sb_%s.txt' % v, 'w').write(sb)
        except Exception as e: rec('innertube-player:' + c, v, False, 'http? ' + str(e)[:150])
    # 4) innertube next → get_transcript (WEB)
    try:
        r = it('next', 'WEB', {'videoId': v}); s = r.text
        m = re.search(r'"getTranscriptEndpoint":\{"params":"([^"]+)"', s)
        if not m: rec('innertube-get_transcript', v, False, 'http=%s no params' % r.status_code)
        else:
            r2 = it('get_transcript', 'WEB', {'params': m.group(1)})
            segs = re.findall(r'"transcriptSegmentRenderer":\{"startMs":"(\d+)".*?"snippet":\{"runs":\[\{"text":"(.*?)"\}', r2.text)
            rec('innertube-get_transcript', v, len(segs) > 5, 'http=%s segs=%d %s' % (r2.status_code, len(segs), r2.text[:100] if not segs else ''))
    except Exception as e: rec('innertube-get_transcript', v, False, str(e)[:150])
    # 5) youtube-comment-downloader
    try:
        from youtube_comment_downloader import YoutubeCommentDownloader, SORT_BY_POPULAR
        cs = []
        for cm in YoutubeCommentDownloader().get_comments_from_url(u, sort_by=SORT_BY_POPULAR):
            cs.append(cm)
            if len(cs) >= 100: break
        rec('youtube-comment-downloader', v, len(cs) > 0, 'comments=%d' % len(cs))
    except Exception as e: rec('youtube-comment-downloader', v, False, type(e).__name__ + ' ' + str(e)[:150])
    # 6) YouTube Data API (무료 쿼터)
    k = os.environ.get('YT_API_KEY')
    if k:
        r = requests.get('https://www.googleapis.com/youtube/v3/videos', params={'part': 'snippet,statistics,contentDetails', 'id': v, 'key': k}, timeout=30)
        it_ = (r.json().get('items') or [{}])[0]
        rec('dataapi-videos', v, bool(it_), 'http=%s views=%s' % (r.status_code, (it_.get('statistics') or {}).get('viewCount')))
        r = requests.get('https://www.googleapis.com/youtube/v3/commentThreads', params={'part': 'snippet', 'videoId': v, 'order': 'relevance', 'maxResults': 100, 'textFormat': 'plainText', 'key': k}, timeout=30)
        rec('dataapi-comments', v, r.status_code == 200, 'http=%s n=%d' % (r.status_code, len(r.json().get('items') or [])))
    # 7) Invidious 공개 인스턴스
    for h in ['inv.nadeko.net', 'yewtu.be', 'invidious.nerdvpn.de', 'yt.chocolatemoo53.com']:
        try:
            r = requests.get('https://%s/api/v1/captions/%s' % (h, v), timeout=20, headers={'user-agent': UA})
            rec('invidious:' + h, v, r.status_code == 200 and 'captions' in r.text, 'http=%s %s' % (r.status_code, r.text[:80]))
        except Exception as e: rec('invidious:' + h, v, False, str(e)[:100])
    time.sleep(2)
json.dump(R, open('out/probe.json', 'w'), ensure_ascii=False, indent=1)
# 요약
from collections import defaultdict
agg = defaultdict(lambda: [0, 0])
for x in R: agg[x['method']][0] += x['ok']; agg[x['method']][1] += 1
print('\n=== SUMMARY ===')
for m, (a, b) in agg.items(): print('%-40s %d/%d' % (m, a, b))
