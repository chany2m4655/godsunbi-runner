// youtubei.js 자막 공급자: node ytjs_tr.mjs <ID> → 마지막 줄 JSON {ok, rows:[[ms,text]], kind} | {ok:false, err}
import { Innertube } from 'youtubei.js';
const v = process.argv[2];
const out = o => console.log(JSON.stringify(o));
try {
  const yt = await Innertube.create({ lang: 'ko', location: 'KR', retrieve_player: false });
  const info = await yt.getInfo(v);
  let err = 'status=' + info.playability_status?.status;
  try {
    const t = await info.getTranscript();
    const segs = t?.transcript?.content?.body?.initial_segments || [];
    const rows = segs.map(s => [Number(s.start_ms || 0), String(s.snippet?.text || '')]).filter(r => r[1]);
    if (rows.length > 5) { out({ ok: true, rows, kind: '?' }); process.exit(0); }
    err += ' transcript=' + rows.length;
  } catch (e) { err += ' getTranscript:' + String(e.message || e).slice(0, 80); }
  const tr = (info.captions?.caption_tracks || []).filter(c => (c.language_code || '').startsWith('ko'));
  if (tr.length) {
    const c = tr.find(x => x.kind !== 'asr') || tr[0];
    const r = await fetch(c.base_url.replace(/&fmt=[^&]*/, '') + '&fmt=json3');
    const b = await r.text();
    if (b.length > 100) {
      const rows = (JSON.parse(b).events || []).map(e => [e.tStartMs || 0, (e.segs || []).map(s => s.utf8 || '').join('').replace(/\n/g, ' ').trim()]).filter(r => r[1]);
      if (rows.length > 5) { out({ ok: true, rows, kind: c.kind || 'manual' }); process.exit(0); }
    }
    err += ' baseUrl 빈자막';
  } else err += ' 트랙0';
  out({ ok: false, err });
} catch (e) { out({ ok: false, err: String(e.message || e).slice(0, 150) }); }
