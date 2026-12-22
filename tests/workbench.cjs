// Optional end-to-end test: run against a disposable store only.
const pw = require('playwright-core'),
  assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { randomBytes } = require('node:crypto');
const path = require('node:path');
const roles = ['LAWYER', 'VIEWER', 'ADMIN'];
const keys = Object.fromEntries(roles.map((role) => [role, randomBytes(24).toString('hex')]));
const service = spawn(process.env.PYTHON || 'python', ['-B', '-m', 'app'], {
  cwd: path.resolve(__dirname, '..'),
  stdio: ['ignore', 'ignore', 'inherit'],
  env: {
    ...process.env,
    APP_HOST: '127.0.0.1',
    APP_PORT: '18849',
    APP_DATABASE_PATH: ':memory:',
    APP_ENV: 'restricted',
    APP_MODEL_PROVIDER: 'offline',
    APP_DEMO_TOKEN: '',
    APP_DEMO_TOKENS: roles.map((role) => role.toLowerCase() + ':' + keys[role]).join(','),
  },
});
async function ready() {
  for (let i = 0; i < 60; i++) {
    if (service.exitCode !== null) throw Error('Temporary service exited');
    try {
      if ((await fetch('http://127.0.0.1:18849/api/health')).ok) return;
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw Error('Temporary service did not start');
}
(async () => {
  await ready();
  const browser = await pw.chromium.launch({
    executablePath: process.env.CHROME_BIN || '/usr/bin/google-chrome',
  });
  const page = await browser.newPage({ viewport: { width: 1440, height: 975 }, locale: 'zh-CN' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  const wait = (s, o) => page.waitForSelector(s, o);
  const click = (s) => page.click(s);
  const txt = (s) => page.innerText(s);
  const shot = async (n) => {
    if (process.env.SCREENSHOT_DIR)
      await page.screenshot({ path: path.join(process.env.SCREENSHOT_DIR, `${n}.png`) });
  };
  const login = async (role) => {
    await wait('#sign-in');
    await page.fill('#token', keys[role]);
    await click('#sign-in button');
    await wait('#identity');
  };
  const logout = async () => {
    await Promise.all([page.waitForEvent('load'), click('#logout')]);
  };
  const fit = async () =>
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  const changeViewer = async (value) => {
    const [response] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/members') && r.request().method() === 'POST'),
      page.selectOption('select[data-user="demo-viewer"]', value),
    ]);
    assert.equal(response.status(), 200);
    const user = (await response.json()).members.find((m) => m.id === 'demo-viewer');
    assert.equal(user.role, value === 'remove' ? null : value);
  };
  try {
    await page.goto('http://127.0.0.1:18849/');
    await login('LAWYER');
    await click('#quick');
    await wait('.cite');
    await fit();
    await shot('workbench');
    assert.match(await txt('#flow'), /可并行/);
    await page.selectOption('#result-filter', 'law');
    await page.fill('#find', 'MF585');
    assert.equal(await page.locator('.cite').count(), 1);
    for (const fmt of ['md', 'json']) {
      const [dl] = await Promise.all([page.waitForEvent('download'), click('#export-' + fmt)]);
      const body = require('fs').readFileSync(await dl.path(), 'utf8');
      assert.ok(body.includes('0.05%'));
      assert.ok(body.includes('MF585'));
    }
    await page.selectOption('#scope', 'case-a');
    await page.check('#save');
    await click('#run');
    await wait('#meta:text("已归档")');
    await click('#clear-material');
    await click('#run');
    await wait('#flow .blocked');
    assert.equal(await page.locator('#flow .blocked').count(), 2);
    await page.setInputFiles('#file', [
      { name: '甲.txt', mimeType: 'text/plain', buffer: Buffer.from('第一条 货物应在周一交付。') },
      { name: '乙.md', mimeType: 'text/markdown', buffer: Buffer.from('第二条 按约定支付违约金。') },
    ]);
    await wait('#file-list button');
    await click('#run');
    await wait('summary:text("乙.md")');
    await page.locator('#file-list button').first().click();
    assert.equal(await page.locator('#file-list button').count(), 1);
    await click('#reset');
    await click('[data-view=cases]');
    await wait('#case-list button');
    await page.fill('#case-name', '模拟合同复核');
    await click('#new-case button');
    await wait('#members select');
    await changeViewer('viewer');
    await logout();
    await login('VIEWER');
    await wait('#runs button');
    await click('#runs button');
    await wait('#replay .cite');
    assert.equal(await page.locator('button[data-view=work]').isVisible(), false);
    await fit();
    await logout();
    await login('ADMIN');
    await click('[data-view=audit]');
    await wait('#events details');
    await shot('audit');
    await click('[data-view=cases]');
    await wait('#members select');
    await changeViewer('remove');
    await logout();
    await login('VIEWER');
    await wait('#runs .notice');
    assert.equal(await page.locator('#runs button').count(), 0);
    await logout();
    await page.setViewportSize({ width: 390, height: 844 });
    await fit();
    await login('LAWYER');
    await click('#quick');
    await wait('.cite');
    await fit();
    await shot('mobile');
    await click('#clear-material');
    await page.fill('#question', '民法典第577条');
    await page.fill('#as-of', '2020-12-31');
    await click('#run');
    await wait('#flow .no_evidence');
    await page.fill('#as-of', '2021-01-01');
    await click('#run');
    await wait('.ref:text("MF577")');
    await click('#clear-history');
    assert.equal(await page.locator('#result').isVisible(), false);
    assert.deepEqual(errors, []);
    console.log(
      'PASS desktop/mobile, report, search, export, attachments, date, archive, members, audit, logout, revocation',
    );
  } catch (e) {
    console.error(errors, e.message, await txt('#error'));
    await shot('failed');
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})()
  .catch((err) => {
    console.error(err.message);
    process.exitCode = 1;
  })
  .finally(() => service.kill());
