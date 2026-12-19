// Opens career sites that only work in a real browser and saves what they show.
// Output: browser_raw.json (parsed by fetch_jobs.py). Uses your installed Chrome.
import puppeteer from 'puppeteer-core';
import fs from 'fs';

const SITES = [
  { name: 'hydro', url: 'https://www.hydro.mb.ca/careers/search/' },
  { name: 'citywpg', url: 'https://careers.winnipeg.ca/psc/cgext/EMPLOYEE/HRMS/c/HRS_HRAM_FL.HRS_CG_SEARCH_FL.GBL?FOCUS=Applicant', click: 'View All Jobs' },
  { name: 'um', url: 'https://viprecprod.ad.umanitoba.ca/default', pages: 25, next: '.pagingNav img.tgt-26:not([disabled])' },
  { name: 'cn_wpg', url: 'https://careers.cn.ca/search/?q=&locationsearch=Winnipeg&startrow=0' },
  { name: 'cn_bdn', url: 'https://careers.cn.ca/search/?q=&locationsearch=Brandon&startrow=0' },
  { name: 'assiniboine', url: 'https://assiniboine.net/community/employment/working-assiniboine/career-opportunities' },
  { name: 'bsd', url: 'https://mb34.atrieveerp.com/postings-brandon/', pages: 5, next: 'a[title="Go to the next page"]:not(.k-state-disabled), a[aria-label="Go to the next page"]:not(.k-state-disabled)' },
  { name: 'df_price', url: 'https://jobs.dayforcehcm.com/en-US/price/CANDIDATEPORTAL', dayforce: true },
  { name: 'df_bluecross', url: 'https://jobs.dayforcehcm.com/en-US/bluerewards/CANDIDATEPORTAL', dayforce: true },
  { name: 'df_calmair', url: 'https://jobs.dayforcehcm.com/en-US/calmair/CANDIDATEPORTAL', dayforce: true },
  { name: 'df_westman', url: 'https://jobs.dayforcehcm.com/en-US/Westmancom/CANDIDATEPORTAL', dayforce: true },
  { name: 'df_citybrandon', url: 'https://jobs.dayforcehcm.com/en-US/brandon/COB', dayforce: true },
];

const sleep = ms => new Promise(r => setTimeout(r, ms));
const browser = await puppeteer.launch({
  executablePath: process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  headless: 'new', args: ['--window-size=1280,900', ...(process.platform === 'linux' ? ['--no-sandbox'] : [])] });
const out = {};

async function visit(s) {
  const page = await browser.newPage();
  await page.setViewport({ width: 1280, height: 900 });
  let dfReq = null; const dfPages = [];
  page.on('request', r => { if (r.url().includes('/jobposting/search') && r.method() === 'POST') dfReq = { url: r.url(), body: r.postData(), headers: r.headers() }; });
  page.on('response', async r => { if (r.url().includes('/jobposting/search')) { try { dfPages.push(await r.json()); } catch {} } });
  try {
    await page.goto(s.url, { waitUntil: 'networkidle2', timeout: 60000 });
    await sleep(5000);
    if (s.click) {
      await page.evaluate(t => { const e = [...document.querySelectorAll('a,button,span')].find(x => x.textContent.trim() === t); e && e.click(); }, s.click);
      await sleep(10000);
    }
    const grab = () => page.evaluate(() => [...document.querySelectorAll('tr')].map(tr => [...tr.querySelectorAll('td')].map(td => td.innerText.trim())).filter(c => c.filter(Boolean).length >= 3));
    const firstRows = await grab();
    const extraRows = [];
    for (let n = 1; n < (s.pages || 1); n++) {
      const before = JSON.stringify(await grab());
      let moved = false;
      if (s.next) { const el = await page.$(s.next); if (el) { await el.click().catch(() => {}); moved = true; } }
      else moved = await page.evaluate(() => {
        const cands = [...document.querySelectorAll('a,button,span,li,input')].filter(e => {
          const t = (e.getAttribute('title') || e.getAttribute('aria-label') || e.value || e.textContent || '').trim();
          return /^(next|next page|go to the next page|›|»|>)$/i.test(t) && !e.closest('.k-state-disabled,[aria-disabled=true],.disabled') && !e.disabled;
        });
        const e = cands[0]; if (!e) return false; e.click(); return true;
      });
      if (!moved) break;
      await sleep(4000);
      const rows = await grab();
      if (JSON.stringify(rows) === before) break;
      extraRows.push(...rows);
    }
    const r = await page.evaluate(() => ({
      url: location.href, title: document.title,
      text: document.body.innerText,
      rows: [...document.querySelectorAll('tr')].map(tr => [...tr.querySelectorAll('td')].map(td => td.innerText.trim())).filter(c => c.filter(Boolean).length >= 3),
      links: [...document.querySelectorAll('a[href]')].map(a => [a.innerText.trim(), a.href]).filter(x => x[0]) }));
    if (s.pages) r.rows = [...firstRows, ...extraRows];
    if (s.dayforce && dfReq && dfPages.length) {
      const total = dfPages[0].maxCount || 0;
      for (let start = dfPages[0].count || 25; start < total; start += 25) {
        const body = JSON.parse(dfReq.body); body.paginationStart = start;
        const more = await page.evaluate(async (u, b, h) => (await fetch(u, { method: 'POST', headers: h, body: JSON.stringify(b), credentials: 'include' })).json(), dfReq.url, body, Object.fromEntries(Object.entries(dfReq.headers).filter(([k]) => !/^(host|content-length|cookie|origin|referer|user-agent|accept-encoding|connection|sec-)/i.test(k))));
        dfPages.push(more); await sleep(800);
      }
      r.dayforce = dfPages.flatMap(p => p.jobPostings || []).map(({ jobDescription, ...rest }) => rest);
    }
    out[s.name] = r;
    console.error(`  ${s.name.padEnd(16)} ok  ${r.rows.length} rows ${r.dayforce ? r.dayforce.length + ' postings' : ''}`);
  } catch (e) {
    out[s.name] = { error: e.message };
    console.error(`  ${s.name.padEnd(16)} FAILED ${e.message}`);
  }
  await page.close().catch(() => {});
}

// a few at a time, to be gentle
for (let i = 0; i < SITES.length; i += 4) await Promise.all(SITES.slice(i, i + 4).map(visit));
await browser.close();
fs.writeFileSync(new URL('./browser_raw.json', import.meta.url), JSON.stringify(out));
