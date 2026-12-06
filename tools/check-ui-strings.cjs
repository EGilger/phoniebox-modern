// Quick guard that the transport/skip/shuffle/repeat wiring is still in app.js.
// The real UI tests are in tests/test_web_ui.py; this catches a lost edit.
const fs = require('fs');
const src = fs.readFileSync(require('path').join(__dirname, '..', 'web', 'app.js'), 'utf8');
const checks = {
  'pause icon while playing': "toggle.textContent = playing ? '⏸' : '▶'",
  'initial icon from state': "playing ? '⏸' : '▶'",
  'next endpoint': "'/api/player/next'",
  'previous endpoint': "'/api/player/previous'",
  'shuffle endpoint': "'/api/player/shuffle'",
  'repeat endpoint': "'/api/player/repeat'",
  'shuffle pressed state': "$('#shuffle-toggle')",
  'repeat pressed state': "$('#repeat-toggle')",
  'previous-track second swipe': "previous_track: 'Previous track'",
  'next track action card': "next_track: 'Next track'",
};
let bad = 0;
for (const [name, needle] of Object.entries(checks)) {
  const ok = src.includes(needle);
  if (!ok) bad++;
  console.log((ok ? 'ok   ' : 'MISS ') + name);
}
process.exit(bad ? 1 : 0);
