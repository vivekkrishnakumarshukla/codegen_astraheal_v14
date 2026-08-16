import { chromium, type BrowserContext, type Frame, type Page } from '@playwright/test';
import { existsSync, mkdirSync, writeFileSync } from 'fs';
import { join } from 'path';

function arg(name: string, fallback = ''): string {
  const idx = process.argv.indexOf(`--${name}`);
  return idx >= 0 && process.argv[idx + 1] ? process.argv[idx + 1] : fallback;
}

const url = arg('url', process.env.BASE_URL ?? '');
const feature = arg('feature', 'feature');
const storageState = arg('storage-state', process.env.ASTRAHEAL_STORAGE_STATE ?? process.env.PLAYWRIGHT_MCP_STORAGE_STATE ?? '');
const headed = process.argv.includes('--headed');
const reportsDir = join(process.cwd(), 'reports');
mkdirSync(reportsDir, { recursive: true });

async function prepareContext(context: BrowserContext, targetUrl: string): Promise<void> {
  const origin = new URL(targetUrl).origin;
  await context.grantPermissions(['geolocation', 'notifications'], { origin }).catch(() => undefined);
  await context.setGeolocation({ latitude: 40.7128, longitude: -74.0060 }).catch(() => undefined);
}

async function dismissCommonOverlays(page: Page): Promise<void> {
  for (const name of [/accept all/i, /agree/i, /allow all/i, /got it/i, /^ok$/i, /^close$/i]) {
    const button = page.getByRole('button', { name }).first();
    if (await button.isVisible({ timeout: 400 }).catch(() => false)) {
      await button.click({ timeout: 1200 }).catch(() => undefined);
      break;
    }
  }
}

type DomElement = {
  tag: string; text: string; attrs: Record<string, string>; visible: boolean;
  source: string; frameUrl: string; frameName: string; frameSelector: string;
  ancestor: { testid: string; id: string; role: string; text: string };
};

async function frameSelector(frame: Frame, page: Page): Promise<string> {
  if (frame === page.mainFrame()) return '';
  try {
    const handle = await frame.frameElement();
    for (const attrName of ['data-testid', 'data-test-id', 'data-test', 'data-qa', 'data-cy', 'data-automation']) {
      const value = (await handle.getAttribute(attrName) ?? '').trim();
      if (value) return `iframe[${attrName}="${value.replace(/"/g, '\\"')}"]`;
    }
    const id = (await handle.getAttribute('id') ?? '').trim();
    if (id && !/\d{5,}|[a-f0-9]{12,}/i.test(id)) return `iframe#${id.replace(/[^A-Za-z0-9_-]/g, '')}`;
    const name = (await handle.getAttribute('name') ?? '').trim();
    if (name) return `iframe[name="${name.replace(/"/g, '\\"')}"]`;
    const title = (await handle.getAttribute('title') ?? '').trim();
    if (title) return `iframe[title="${title.replace(/"/g, '\\"')}"]`;
  } catch { /* evidence only */ }
  return '';
}

async function captureFrame(frame: Frame, page: Page): Promise<DomElement[]> {
  const selector = await frameSelector(frame, page);
  const raw = await frame.evaluate(() => {
    const baseSelector = 'a,button,input,select,textarea,option,[role],h1,h2,h3,h4,img,main,section,footer,header,[aria-label],[data-testid],[data-test-id],[data-test],[data-qa],[data-cy],[data-automation],[contenteditable="true"],summary';
    const compact = (el: Element | null) => ((el as HTMLElement | null)?.innerText || el?.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 260);
    const attrs = (el: Element): Record<string, string> => {
      const out: Record<string, string> = {};
      for (const name of ['id','class','href','aria-label','aria-labelledby','role','data-test','data-test-id','data-testid','data-qa','data-cy','data-automation','name','type','value','alt','title','placeholder']) {
        const value = el.getAttribute(name); if (value) out[name] = value.slice(0, 300);
      }
      return out;
    };
    const roleFor = (el: Element) => {
      const explicit = el.getAttribute('role'); if (explicit) return explicit;
      const tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
      if (tag === 'button' || (tag === 'input' && ['button','submit','reset','image'].includes(type))) return 'button';
      if (tag === 'a') return 'link'; if (tag === 'select') return 'combobox'; if (tag === 'textarea' || tag === 'input') return 'textbox';
      if (tag === 'li') return 'listitem'; if (tag === 'tr') return 'row'; if (tag === 'article') return 'article'; if (tag === 'form') return 'form';
      return '';
    };
    const testid = (el: Element) => el.getAttribute('data-testid') || el.getAttribute('data-test-id') || el.getAttribute('data-test') || el.getAttribute('data-qa') || el.getAttribute('data-cy') || el.getAttribute('data-automation') || '';
    const ancestor = (el: Element) => {
      let cur = el.parentElement, depth = 0;
      while (cur && depth++ < 6) {
        const tid = testid(cur), id = cur.id || '', role = roleFor(cur), tag = cur.tagName.toLowerCase();
        if (tid || id || ['listitem','row','article','dialog','form','region','group'].includes(role) || ['li','tr','article','form','section'].includes(tag))
          return { testid: tid, id, role, text: compact(cur) };
        cur = cur.parentElement;
      }
      return { testid:'', id:'', role:'', text:'' };
    };
    const visible = (el: Element) => { const s=getComputedStyle(el), r=(el as HTMLElement).getBoundingClientRect(); return s.visibility !== 'hidden' && s.display !== 'none' && r.width > 1 && r.height > 1; };
    const roots: (Document | ShadowRoot)[] = [document], seen = new Set<Document | ShadowRoot>(), found: Element[] = [];
    while (roots.length && found.length < 1800) {
      const root = roots.shift()!; if (seen.has(root)) continue; seen.add(root);
      for (const el of Array.from(root.querySelectorAll('*'))) if ((el as HTMLElement).shadowRoot) roots.push((el as HTMLElement).shadowRoot!);
      for (const el of Array.from(root.querySelectorAll(baseSelector))) if (!found.includes(el)) found.push(el);
    }
    return found.slice(0,1800).map(el => ({ tag:el.tagName.toLowerCase(), text:compact(el), attrs:attrs(el), visible:visible(el), ancestor:ancestor(el) }));
  }).catch(() => [] as any[]);
  return raw.map((item: any) => ({ ...item, source: selector ? 'iframe' : 'document', frameUrl: frame.url(), frameName: frame.name(), frameSelector: selector }));
}

async function sweepFrame(frame: Frame, page: Page, merged: Map<string, DomElement>): Promise<void> {
  const capture = async () => {
    for (const item of await captureFrame(frame, page)) {
      const a = item.attrs || {};
      const key = [item.frameUrl,item.frameSelector,item.tag,a['data-testid']||a['data-test-id']||a['data-test']||a['data-qa']||a.id||a.name||a.href||'',item.text].join('|');
      merged.set(key, item);
    }
  };
  await capture();
  const state = await frame.evaluate(() => ({ y: window.scrollY, max: Math.max(0, document.documentElement.scrollHeight - window.innerHeight) })).catch(() => ({ y:0,max:0 }));
  const positions = state.max > 0 ? [0, Math.floor(state.max*.33), Math.floor(state.max*.66), state.max, Math.floor(state.max*.5), 0] : [];
  for (const y of positions) {
    await frame.evaluate(y2 => window.scrollTo(0, y2), y).catch(() => undefined);
    await page.waitForTimeout(120);
    await capture();
  }
  await frame.evaluate(() => Array.from(document.querySelectorAll<HTMLElement>('*')).filter(el => {
    const s=getComputedStyle(el); return el.scrollHeight > el.clientHeight + 80 && ['auto','scroll'].includes(s.overflowY);
  }).slice(0,4).forEach(el => { el.scrollTop = el.scrollHeight; })).catch(() => undefined);
  await page.waitForTimeout(150); await capture();
  await frame.evaluate(() => Array.from(document.querySelectorAll<HTMLElement>('*')).filter(el => el.scrollHeight > el.clientHeight + 80).slice(0,4).forEach(el => { el.scrollTop = 0; })).catch(() => undefined);
  await frame.evaluate(y2 => window.scrollTo(0, y2), state.y).catch(() => undefined);
}

if (!url) { console.error('Missing --url or BASE_URL'); process.exit(2); }

const browser = await chromium.launch({ headless: !headed });
const contextOptions: any = {
  viewport: { width: 1920, height: 1080 }, geolocation: { latitude: 40.7128, longitude: -74.0060 },
  permissions: ['geolocation', 'notifications'], ignoreHTTPSErrors: true, locale: 'en-US',
};
if (storageState && existsSync(storageState)) contextOptions.storageState = storageState;
const context = await browser.newContext(contextOptions);
await prepareContext(context, url);
const page = await context.newPage();
page.on('dialog', async dialog => dialog.accept().catch(() => undefined));
await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 });
await dismissCommonOverlays(page);

const merged = new Map<string, DomElement>();
for (const frame of page.frames()) await sweepFrame(frame, page, merged);
await dismissCommonOverlays(page);
const elements = Array.from(merged.values()).slice(0, 5000);
const links = elements.filter(e => e.tag === 'a' || e.attrs.href);
const buttons = elements.filter(e => e.tag === 'button' || e.attrs.role === 'button');
const headings = elements.filter(e => /^h[1-4]$/.test(e.tag) || e.attrs.role === 'heading');
const formControls = elements.filter(e => ['input','select','textarea'].includes(e.tag) || ['textbox','combobox'].includes(e.attrs.role || ''));
const locatorCandidates = elements.filter(e => e.visible && (e.attrs['data-testid'] || e.attrs['data-test-id'] || e.attrs['data-test'] || e.attrs['data-qa'] || e.attrs['aria-label'] || e.attrs.href || e.text)).slice(0,1200);
const data = {
  url: page.url(), title: await page.title(), crawledAt: new Date().toISOString(), storageStateUsed: Boolean(storageState && existsSync(storageState)),
  summary: { elements: elements.length, links: links.length, buttons: buttons.length, headings: headings.length, formControls: formControls.length, frames: page.frames().length, shadowAware: true, scrollSweep: 'down_up_plus_nested' },
  links, buttons, headings, formControls, locatorCandidates, elements,
};
await page.screenshot({ path: join(reportsDir, `${feature}-full-page.png`), fullPage: true }).catch(() => undefined);
writeFileSync(join(reportsDir, 'dynamic-dom-map.json'), JSON.stringify({ feature, ...data }, null, 2), 'utf-8');
await browser.close();
console.log(JSON.stringify({ ok: true, feature, url, summary: data.summary }));
