// Run in a YouTube tab after it loads an Ask YouTube answer page
// (https://www.youtube.com/results?search_query=<question>&page=ai_search, wait ~10 s).
// Returns the videos Ask YouTube suggested, in order: "id | m:ss | title channel views age".
const seen = new Set();
const cards = [...document.querySelectorAll('yt-lockup-view-model')]
  .filter(l => l.closest('yt-cluster-view-model'))
  .map(l => {
    const a = l.querySelector('h3 a[href*="watch?v="]');
    return { id: a && new URL(a.href).searchParams.get('v'), t: l.innerText.replace(/\s+/g, ' ').trim().slice(0, 100) };
  })
  .filter(c => c.id && !seen.has(c.id) && seen.add(c.id));
for (const c of cards) {
  try {
    const h = await (await fetch('/watch?v=' + c.id)).text();
    const s = +(h.match(/"lengthSeconds":"(\d+)"/) || [0, 0])[1];
    c.len = Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
  } catch (e) { c.len = '?'; }
}
cards.map(c => c.id + ' | ' + c.len + ' | ' + c.t).join(' || ');
