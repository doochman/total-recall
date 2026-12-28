// The README's and the website's pictures, taken from the demo board, so they are made the same way every time.
//
//   total-recall demo --fresh --port 7410 --no-browser   (or: python tools/memory_explorer.py --db demo.db --port 7410)
//   PLAYWRIGHT=/path/to/node_modules/playwright node scripts/readme-pictures.cjs docs/img
//   The team picture wants people on the board: total-recall demo seeds none, so add three made-up ones first, e.g.
//     python -c "from total_recall import people as p; p.add_person(DB,'Maya Chen','maintainer',['web-app']); ..."
//     (Priya Raman: viewer of api and web-app; Sam Okafor: guest of api), and start the board with TR_BOARD_DESK_NAME=Alex.
//   then, for the GIF: ffmpeg -i docs/img/*.webm -vf "mpdecimate,fps=8,scale=820:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle" docs/img/demo.gif
//
// Seed a fresh demo before each run: the GIF answers the top decision. Never use a real board: its cards are private.
// The first look shows what needs you and the agents at work, nothing else: the side panels below are for later.
const { chromium } = require(process.env.PLAYWRIGHT || 'playwright');
const OUT = process.argv[2] || 'docs/img';
const URL = process.env.BOARD || 'http://127.0.0.1:7410/board';
(async () => {
  const b = await chromium.launch();
  const shot = async (name, { w, h, dark = false, mode = 'inbox', scale = 2, prep }) => {
    const ctx = await b.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: scale, colorScheme: dark ? 'dark' : 'light', isMobile: w < 500, hasTouch: w < 500 });
    const p = await ctx.newPage();
    await p.addInitScript(([m, d]) => { localStorage.setItem('tr-mode', m); localStorage.setItem('tr-project', 'all'); localStorage.setItem('tr-theme', d ? 'dark' : 'light'); }, [mode, dark]);
    await p.goto(URL, { waitUntil: 'networkidle' }); await p.waitForTimeout(800);
    const clip = prep ? await prep(p) : undefined;
    await p.screenshot({ path: `${OUT}/${name}.png`, clip });
    await ctx.close();
  };
  await shot('inbox', { w: 1440, h: 1000, prep: async (p) => {
    await p.addStyleTag({ content: '.side > section:not(:first-child) { display: none !important; }' });
    const r = await p.evaluate(() => document.querySelectorAll('.ix')[1].getBoundingClientRect().bottom);
    return { x: 0, y: 0, width: 1440, height: Math.round(r + 6) };
  } });
  await shot('inbox-phone', { w: 390, h: 844, dark: true, scale: 3 });
  await shot('board', { w: 1440, h: 900, mode: 'board' });
  // A decision card through a lens: its title, the reasoning, the UX opinion the grooming agent left, and the timeline. The
  // field grid and the answer form are hidden: the inbox picture already shows the answer.
  await shot('drawer-lenses', { w: 1440, h: 2400, prep: async (p) => {
    const id = await p.evaluate(() => S.tasks.find((t) => /imports over 50/i.test(t.title)).id);
    await p.evaluate((i) => openDrawer(i), id); await p.waitForTimeout(700);
    await p.evaluate(() => {
      const keep = /^(Second opinions|Timeline)$/;
      document.activeElement?.blur(); document.querySelector('.drawer .fwrap')?.remove(); document.querySelector('#d-decide')?.remove();
      document.querySelectorAll('.drawer__body > .sec').forEach((sec) => {
        const h = sec.querySelector('h3')?.firstChild?.textContent.trim() || '';
        if (!keep.test(h) && !sec.querySelector('#d-md')) sec.remove();
      });
      document.querySelectorAll('.drawer__foot, .drawer > footer').forEach((f) => f.remove());
      const d = document.querySelector('.drawer'); d.style.width = '880px'; d.style.height = 'auto'; d.style.bottom = 'auto';
      document.querySelector('.drawer__body').style.overflow = 'visible';
    });
    await p.waitForTimeout(300);
    const r = await p.evaluate(() => { const b = document.querySelector('.drawer').getBoundingClientRect(); return { x: b.x, y: b.y, width: b.width, height: b.height }; });
    return { x: Math.round(r.x), y: 0, width: Math.round(r.width), height: Math.round(r.y + r.height) };
  } });
  // The leaderboard and the roadmap: the demo's own people and dates. The leaderboard goes from the top to the end of the podium.
  await shot('leaderboard', { w: 1360, h: 1900, prep: async (p) => {
    await p.goto(URL + '?view=leaderboard&period=month', { waitUntil: 'networkidle' }); await p.waitForTimeout(1500);
    const r = await p.evaluate(() => document.querySelector('.wk__podium').getBoundingClientRect().bottom);
    return { x: 0, y: 0, width: 1360, height: Math.round(r + 16) };
  } });
  await shot('merge-queue', { w: 1360, h: 860, prep: async (p) => { await p.locator('[data-queue]').click(); await p.waitForTimeout(700); } });
  await shot('roadmap', { w: 1360, h: 860, prep: async (p) => { await p.goto(URL + '?view=roadmap', { waitUntil: 'networkidle' }); await p.waitForTimeout(1000); } });
  // Settings, People: who sees which board, and what each role can do.
  await shot('settings-team', { w: 1360, h: 820, prep: async (p) => { await p.evaluate(() => openSettings('team')); await p.waitForTimeout(800); } });
  // The GIF: decide the top card (its recommendation is picked), Undo shows, the count drops, then the board.
  const ctx = await b.newContext({ viewport: { width: 1280, height: 760 }, recordVideo: { dir: OUT, size: { width: 1280, height: 760 } } });
  const p = await ctx.newPage();
  await p.addInitScript(() => { localStorage.setItem('tr-mode', 'inbox'); localStorage.setItem('tr-project', 'all'); localStorage.setItem('tr-theme', 'light'); });
  await p.goto(URL, { waitUntil: 'networkidle' }); await p.waitForTimeout(1800);
  const first = p.locator('[data-decide]').first();
  await first.hover(); await p.waitForTimeout(500);
  await first.click(); await p.waitForTimeout(2600);
  await p.keyboard.press('b'); await p.waitForTimeout(3200);
  await ctx.close(); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
