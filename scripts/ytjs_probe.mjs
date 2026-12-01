// youtubei.js getTranscript 시험
import { Innertube } from 'youtubei.js';
const ids = process.argv[2].split(',');
const yt = await Innertube.create({ lang: 'ko', location: 'KR', retrieve_player: false });
for (const v of ids) {
  try {
    const info = await yt.getInfo(v);
    let n = 0, first = '';
    try { const t = await info.getTranscript(); const segs = t?.transcript?.content?.body?.initial_segments || []; n = segs.length; first = segs[0]?.snippet?.text || ''; }
    catch (e) { console.log('FAIL youtubei.js:getTranscript', v, String(e.message || e).slice(0, 200)); }
    if (n) console.log('OK   youtubei.js:getTranscript', v, 'segs=' + n, first.slice(0, 20));
    console.log((info.basic_info?.view_count ? 'OK  ' : 'FAIL'), 'youtubei.js:getInfo', v, 'views=' + info.basic_info?.view_count, 'status=' + info.playability_status?.status, 'sb=' + !!info.storyboards);
  } catch (e) { console.log('FAIL youtubei.js:getInfo', v, String(e.message || e).slice(0, 200)); }
}
