// The README's and the website's pictures, taken from the demo board, so they are made the same way every time.
//
//   total-recall demo --fresh --port 7410 --no-browser   (or: python tools/memory_explorer.py --db demo.db --port 7410)
//   PLAYWRIGHT=/path/to/node_modules/playwright node scripts/readme-pictures.cjs docs/img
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
