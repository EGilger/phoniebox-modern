// Guards the web UI wiring: strings that a rename quietly breaks.
// The real UI tests are in tests/test_web_ui.py; this catches a lost edit.
const fs = require('fs');
const path = require('path');

const root = path.resolve(__dirname, '..');
const js = fs.readFileSync(path.join(root, 'web', 'app.js'), 'utf8');
const html = fs.readFileSync(path.join(root, 'web', 'index.html'), 'utf8');

let failed = 0;
function check(name, ok) {
  if (ok) {
    console.log(`ok   ${name}`);
  } else {
    console.error(`FAIL ${name}`);
    failed += 1;
  }
}

// Transport and card controls
check('pause icon while playing', /playing \? '⏸' : '▶'/.test(js));
check('initial icon from state', /playing \? '⏸' : '▶'/.test(js));
check('next endpoint', js.includes("'/api/player/next'"));
check('previous endpoint', js.includes("'/api/player/previous'"));
check('shuffle endpoint', js.includes("'/api/player/shuffle'"));
check('repeat endpoint', js.includes("'/api/player/repeat'"));
check('shuffle pressed state', js.includes("'#shuffle-toggle'"));
check('repeat pressed state', js.includes("'#repeat-toggle'"));
check('previous-track second swipe', js.includes('previous_track'));
check('next track action card', js.includes('next_track'));

// The music page is the child's page: one gear, no permanent tab bar.
check('gear button in the page', html.includes('id="gear"'));
check('gear wired to the parent screens', js.includes("$('#gear')?.addEventListener('click', openParentScreens)"));
check('gear only on the music page', /gear\.hidden = state\.view !== 'kid'/.test(js));
check('parent bar hidden until asked for', /nav\.hidden = !parentNav/.test(js));
check('music page has no card settings', !js.includes("'How a card behaves'"));
check('music page has no parent-area link', !js.includes("href: '#login', text:"));
check('test mode screen is gone', !js.includes('renderTest') && !js.includes("'/api/test/card'"));
check('test mode is not in the bar', !/\[\s*'test',/.test(js));

if (failed) {
  console.error(`\n${failed} check(s) failed`);
  process.exit(1);
}
