#!/usr/bin/env python3
"""yt_reporting.py — 우리 채널(갓선비야담·야담갓선비) 노출수·노출 CTR·유지율·트래픽 소스 자동 수집기.

출처(정리 근거, 2026-11-30 clone):
  - pauling-ai/youtube-mcp-server  src/youtube_mcp/tools/reporting.py  (jobs.create/list, reports.list, download)
                                   src/youtube_mcp/tools/analytics.py  (retention: audienceWatchRatio x elapsedVideoTimeRatio,
                                                                        traffic: insightTrafficSourceType)
  - youtube/api-samples            python/create_reporting_job.py, python/retrieve_reports.py (createdAfter·media download)
  - 공식 문서 https://developers.google.com/youtube/reporting/v1/reports/channel_reports
      channel_reach_basic_a1 = date, channel_id, video_id | video_thumbnail_impressions, video_thumbnail_impressions_ctr
      channel_reach_combined_a1 = + traffic_source_type/detail, operating_system, device_type
    https://developers.google.com/youtube/reporting/v1/reports
      job 생성 시 직전 30일 '역사 보고서'를 만들어 줌(생성 후 30일만 보관), 일반 보고서는 60일 보관. 하루 = PST 0~24시.

의존성: requests 만 (google 라이브러리 불필요 → GitHub Actions·Hark 샌드박스 어디서나 실행).
유료 API 아님: YouTube Reporting/Analytics API 는 무료(쿼터만 있음). 쓰기 동작은 jobs.create(데이터 생성 시작) 하나뿐,
영상·채널 공개 상태는 절대 건드리지 않는다(youtube.readonly / yt-analytics.readonly 스코프만 요청).

인증 — 채널마다 refresh token 1개:
  브랜드 채널은 OAuth 동의 화면의 '계정/채널 선택'에서 해당 채널을 골라야 그 채널의 토큰이 된다.
  (같은 구글 계정 chany2m4655 라도 채널을 고르는 단계가 다르면 다른 토큰. channel==MINE 이 곧 그 채널.)
  토큰 파일: <state>/tokens/<alias>.json  {"client_id","client_secret","refresh_token"}
  또는 환경변수 YT_<ALIAS>_REFRESH_TOKEN + YT_CLIENT_ID + YT_CLIENT_SECRET (GitHub Actions secrets 용)
  또는 --access-token (OAuth Playground 등에서 받은 1시간짜리 토큰; 1회성 작업용)

사용 예:
  python3 yt_reporting.py auth-url  --client-id X --redirect http://localhost:8080      # 동의 URL 출력
  python3 yt_reporting.py auth-code --alias godsunbi --client-id X --client-secret Y --code CODE --redirect ...
  python3 yt_reporting.py whoami        --alias godsunbi
  python3 yt_reporting.py ensure-jobs   --alias godsunbi          # reach_basic·reach_combined·basic·traffic job 없으면 생성
  python3 yt_reporting.py pull          --alias godsunbi          # 새 보고서만 내려받아 CSV 저장 + reach 일별 표 누적
  python3 yt_reporting.py retention     --alias godsunbi --video VIDEOID [--start 2026-11-01 --end 2026-11-29]
  python3 yt_reporting.py traffic       --alias godsunbi [--video VIDEOID]
  python3 yt_reporting.py daily         --all                     # cron 용: 모든 채널 ensure-jobs + pull + 최근 영상 유지율
"""
import argparse, csv, gzip, io, json, os, sys, time, datetime as dt
from pathlib import Path
from urllib.parse import urlencode

import requests

CHANNELS = {  # alias -> channel id (sanity check: 토큰의 채널이 맞는지 확인)
    "godsunbi": "UCP6qu5GjxdZ4tSfPizrunZA",   # 갓선비야담
    "yadamgod": "UC7R4KBuswF3AhjirZnAoZ9A",   # 야담갓선비
}
SCOPES = [
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/youtube.readonly",
]
REPORT_TYPES = [
    "channel_reach_basic_a1",      # 노출수·노출 CTR (영상×일)
    "channel_reach_combined_a1",   # 노출·CTR × 트래픽소스·기기
    "channel_basic_a3",            # 조회·시청시간·평균시청%·구독
    "channel_traffic_source_a3",   # 트래픽 소스별 조회
]
JOB_PREFIX = "hark_"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
REP = "https://youtubereporting.googleapis.com/v1"
ANA = "https://youtubeanalytics.googleapis.com/v2/reports"
DATA = "https://www.googleapis.com/youtube/v3"

STATE = Path(os.environ.get("YT_STATE_DIR", "/workspace/work/yadam/oss/ytdata"))


# ---------------------------------------------------------------- auth
def _tok_path(alias):
    return STATE / "tokens" / f"{alias}.json"


def load_creds(alias):
    p = _tok_path(alias)
    if p.exists():
        return json.loads(p.read_text())
    env = f"YT_{alias.upper()}_REFRESH_TOKEN"
    if os.environ.get(env):
        return {"client_id": os.environ["YT_CLIENT_ID"], "client_secret": os.environ["YT_CLIENT_SECRET"],
                "refresh_token": os.environ[env]}
    raise SystemExit(f"[{alias}] 토큰 없음: {p} 또는 env {env}")


class Session:
    def __init__(self, alias=None, access_token=None):
        self.alias, self._at, self._exp = alias, access_token, (time.time() + 3000 if access_token else 0)
        self.creds = None if access_token else load_creds(alias)

    def token(self):
        if self._at and time.time() < self._exp:
            return self._at
        if not self.creds:
            raise SystemExit("access token 만료, refresh token 없음")
        r = requests.post(TOKEN_URL, data={**{k: self.creds[k] for k in ("client_id", "client_secret", "refresh_token")},
                                          "grant_type": "refresh_token"}, timeout=30)
        if r.status_code != 200:
            # invalid_grant = Testing 앱 7일 만료 또는 권한 철회 → 재동의 필요
            raise SystemExit(f"[{self.alias}] 토큰 갱신 실패 {r.status_code}: {r.json().get('error')}")
        j = r.json()
        self._at, self._exp = j["access_token"], time.time() + j.get("expires_in", 3600) - 120
        return self._at

    def get(self, url, **params):
        for i in range(4):
            r = requests.get(url, params=params, headers={"Authorization": f"Bearer {self.token()}"}, timeout=60)
            if r.status_code in (429, 500, 503):
                time.sleep(2 ** i * 3); continue
            if r.status_code >= 400:
                raise RuntimeError(f"GET {url} {r.status_code}: {r.text[:300]}")
            return r
        raise RuntimeError(f"GET {url} 재시도 초과")

    def post(self, url, body):
        r = requests.post(url, json=body, headers={"Authorization": f"Bearer {self.token()}"}, timeout=60)
        if r.status_code >= 400:
            raise RuntimeError(f"POST {url} {r.status_code}: {r.text[:300]}")
        return r.json()


def cmd_auth_url(a):
    q = {"client_id": a.client_id, "redirect_uri": a.redirect, "response_type": "code",
         "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent select_account"}
    print(AUTH_URL + "?" + urlencode(q))
    print("→ 열어서 구글계정 선택 → '채널 선택'에서 대상 브랜드 채널 선택 → 허용. 리디렉트 URL의 code= 값을 auth-code 에 넘긴다.")


def cmd_auth_code(a):
    r = requests.post(TOKEN_URL, data={"code": a.code, "client_id": a.client_id, "client_secret": a.client_secret,
                                       "redirect_uri": a.redirect, "grant_type": "authorization_code"}, timeout=30)
    j = r.json()
    if "refresh_token" not in j:
        raise SystemExit(f"교환 실패: {j.get('error')} {j.get('error_description')}")
    p = _tok_path(a.alias); p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"client_id": a.client_id, "client_secret": a.client_secret,
                             "refresh_token": j["refresh_token"], "scope": j.get("scope")}))
    os.chmod(p, 0o600)
    print(f"[{a.alias}] refresh token 저장(값 출력 안 함). 스코프: {j.get('scope')}")
    cmd_whoami(a)


def sess(a):
    return Session(getattr(a, "alias", None), getattr(a, "access_token", None))


def cmd_whoami(a):
    s = sess(a)
    items = s.get(f"{DATA}/channels", part="snippet", mine="true").json().get("items", [])
    for it in items:
        ok = CHANNELS.get(a.alias) == it["id"]
        print(f"{it['id']}  {it['snippet']['title']}  {'OK' if ok else '<< alias 채널과 다름!'}")
    return items[0]["id"] if items else None


# ---------------------------------------------------------------- reporting
def list_jobs(s):
    return s.get(f"{REP}/jobs").json().get("jobs", [])


def cmd_ensure_jobs(a):
    s = sess(a)
    have = {j["reportTypeId"]: j for j in list_jobs(s)}
    out = {}
    for rt in REPORT_TYPES:
        if rt in have:
            out[rt] = {"id": have[rt]["id"], "created": have[rt].get("createTime"), "new": False}
        else:
            j = s.post(f"{REP}/jobs", {"reportTypeId": rt, "name": JOB_PREFIX + rt})
            out[rt] = {"id": j["id"], "created": j.get("createTime"), "new": True}
    d = STATE / (a.alias or "token"); d.mkdir(parents=True, exist_ok=True)
    (d / "jobs.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return out


def cmd_pull(a):
    """새 보고서만 받기(보고서 ID 기록, backfill 은 같은 기간 새 ID → 덮어씀)."""
    s = sess(a)
    d = STATE / a.alias; raw = d / "raw"; raw.mkdir(parents=True, exist_ok=True)
    seenf = d / "seen_reports.json"
    seen = json.loads(seenf.read_text()) if seenf.exists() else {}
    n = 0
    for job in list_jobs(s):
        rt = job["reportTypeId"]
        if rt not in REPORT_TYPES:
            continue
        params, reports = {}, []
        while True:
            j = s.get(f"{REP}/jobs/{job['id']}/reports", **params).json()
            reports += j.get("reports", [])
            if not j.get("nextPageToken"):
                break
            params["pageToken"] = j["nextPageToken"]
        for rep in reports:
            if rep["id"] in seen:
                continue
            day = rep["startTime"][:10]
            body = s.get(rep["downloadUrl"]).content
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            f = raw / rt / f"{day}.csv"; f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(body)  # 같은 날 backfill 이 오면 최신으로 덮어씀
            seen[rep["id"]] = {"type": rt, "day": day, "created": rep.get("createTime")}
            n += 1
    seenf.write_text(json.dumps(seen, ensure_ascii=False, indent=0))
    build_reach_table(a.alias)
    print(f"[{a.alias}] 새 보고서 {n}개")


def build_reach_table(alias):
    """raw/channel_reach_basic_a1/*.csv + channel_basic_a3 → reach_daily.csv (영상×일: 노출, CTR, 조회, 평균시청%)."""
    d = STATE / alias
    rows = {}
    for f in sorted((d / "raw" / "channel_reach_basic_a1").glob("*.csv")):
        for r in csv.DictReader(io.StringIO(f.read_text())):
            k = (r["date"], r["video_id"])
            rows.setdefault(k, {})
            rows[k]["impressions"] = r.get("video_thumbnail_impressions", "")
            rows[k]["ctr"] = r.get("video_thumbnail_impressions_ctr", "")
    agg = {}
    for f in sorted((d / "raw" / "channel_basic_a3").glob("*.csv")):
        for r in csv.DictReader(io.StringIO(f.read_text())):
            k = (r["date"], r["video_id"])
            a = agg.setdefault(k, [0.0, 0.0])  # views, watch_min (국가·구독 상태별로 쪼개져 있어 합산)
            a[0] += float(r.get("views") or 0); a[1] += float(r.get("watch_time_minutes") or 0)
    for k, (v, w) in agg.items():
        rows.setdefault(k, {}).update(views=int(v), watch_min=round(w, 1))
    out = d / "reach_daily.csv"
    with out.open("w", newline="") as fh:
        wr = csv.writer(fh); wr.writerow(["date", "video_id", "impressions", "ctr", "views", "watch_min"])
        for (day, vid), r in sorted(rows.items()):
            wr.writerow([day, vid, r.get("impressions", ""), r.get("ctr", ""), r.get("views", ""), r.get("watch_min", "")])
    return out


# ---------------------------------------------------------------- analytics (targeted queries)
def analytics(s, metrics, dims="", start=None, end=None, filters=None, sort=None, maxr=None):
    end = end or (dt.date.today() - dt.timedelta(days=1)).isoformat()
    start = start or (dt.date.fromisoformat(end) - dt.timedelta(days=27)).isoformat()
    p = {"ids": "channel==MINE", "startDate": start, "endDate": end, "metrics": metrics}
    if dims: p["dimensions"] = dims
    if filters: p["filters"] = filters
    if sort: p["sort"] = sort
    if maxr: p["maxResults"] = maxr
    j = s.get(ANA, **p).json()
    cols = [h["name"] for h in j.get("columnHeaders", [])]
    return [dict(zip(cols, r)) for r in j.get("rows", [])]


def cmd_retention(a):
    s = sess(a)
    rows = analytics(s, "audienceWatchRatio,relativeRetentionPerformance", "elapsedVideoTimeRatio",
                     a.start, a.end, f"video=={a.video}", "elapsedVideoTimeRatio")
    _dump(a, f"retention_{a.video}", rows)


def cmd_traffic(a):
    s = sess(a)
    f = f"video=={a.video}" if a.video else None
    rows = analytics(s, "views,estimatedMinutesWatched", "insightTrafficSourceType", a.start, a.end, f, "-views")
    _dump(a, f"traffic_{a.video or 'channel'}", rows)


def cmd_videos(a):
    """영상별 조회·평균시청%(Analytics). 노출·CTR 은 여기 없음 → Reporting reach 보고서."""
    s = sess(a)
    rows = analytics(s, "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained",
                     "video", a.start, a.end, None, "-views", 200)
    _dump(a, "videos", rows)


def _dump(a, name, rows):
    d = STATE / (a.alias or "token") / "analytics" / dt.date.today().isoformat(); d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=0))
    print(json.dumps(rows[:10], ensure_ascii=False))
    print(f"... {len(rows)}행 → {d / (name + '.json')}")


def cmd_daily(a):
    aliases = list(CHANNELS) if a.all else [a.alias]
    auth_fail = []
    for al in aliases:
        ns = argparse.Namespace(alias=al, access_token=None, start=None, end=None, video=None)
        try:
            cmd_ensure_jobs(ns); cmd_pull(ns); cmd_videos(ns)
            # 최근 28일 조회 상위 10편 유지율 곡선
            vids = json.loads((STATE / al / "analytics" / dt.date.today().isoformat() / "videos.json").read_text())
            for v in vids[:10]:
                ns.video = v["video"]; cmd_retention(ns)
            ns.video = None; cmd_traffic(ns)
        except SystemExit as e:
            print(f"[{al}] 중단: {e}", file=sys.stderr)
            if "토큰" in str(e) or "invalid_grant" in str(e):
                auth_fail.append(al)
        except Exception as e:
            print(f"[{al}] 오류: {e}", file=sys.stderr)
    # 2026-12-20: 토큰 거부를 삼키지 않는다 — 커밋 단계 뒤 워크플로가 실패로 끝나도록 표시 파일을 남김
    flag = os.environ.get("YT_AUTH_FAIL_FILE")
    if auth_fail and flag:
        Path(flag).write_text(" ".join(auth_fail))
        print(f"::error::YouTube 토큰 거부(invalid_grant): {', '.join(auth_fail)} — refresh token 재발급 필요", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, alias=True):
        p = sp.add_parser(name); p.set_defaults(fn=fn)
        if alias:
            p.add_argument("--alias", choices=list(CHANNELS))
            p.add_argument("--access-token", help="1회용 access token (Playground 등)")
        return p

    p = add("auth-url", cmd_auth_url, False); p.add_argument("--client-id", required=True); p.add_argument("--redirect", default="http://localhost:8080")
    p = add("auth-code", cmd_auth_code); p.add_argument("--client-id", required=True); p.add_argument("--client-secret", required=True)
    p.add_argument("--code", required=True); p.add_argument("--redirect", default="http://localhost:8080")
    add("whoami", cmd_whoami); add("ensure-jobs", cmd_ensure_jobs); add("pull", cmd_pull); add("videos", cmd_videos)
    for n, fn in (("retention", cmd_retention), ("traffic", cmd_traffic)):
        p = add(n, fn); p.add_argument("--video", required=(n == "retention")); p.add_argument("--start"); p.add_argument("--end")
    for p in sp.choices.values():
        if p.get_default("fn") in (cmd_videos,):
            p.add_argument("--start"); p.add_argument("--end")
    p = add("daily", cmd_daily); p.add_argument("--all", action="store_true")
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
