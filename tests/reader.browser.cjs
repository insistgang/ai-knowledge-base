// Optional browser regression. Run after generating the real static dashboard.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { pathToFileURL } = require('node:url');
const { resolve } = require('node:path');

const dashboard = pathToFileURL(resolve(__dirname, '../reports/index.html')).href;

for (const width of [390, 1280]) {
  test('offline reading, filtering and persistence at ' + width + 'px', async t => {
    const browser = await chromium.launch({ channel:process.env.BROWSER_CHANNEL || undefined });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport:{width, height:860}, offline:true });
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(dashboard);
    const total = () => page.locator('#metricTotal').innerText().then(Number);
    const data = await page.locator('#dashboard-data').textContent().then(JSON.parse);
    assert.equal(await total(), data.articles.length);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));

    // Tag counts use unique projects regardless of the source's casing.
    if (await page.isHidden('#topics')) await page.click('#toggleFilters');
    const tag = page.locator('#topics button').first();
    const label = await tag.getAttribute('data-tag');
    const count = Number(await tag.locator('span').innerText());
    const exact = data.articles.filter(row =>
      row.tags.some(value => value.trim().normalize('NFKC').toLowerCase() === label));
    assert.equal(count, exact.length);
    await tag.click();
    assert.equal(await total(), count);
    await page.locator('.title').first().click();
    await page.click('#reader .save');
    assert.equal(await page.innerText('#savedCount'), '1');
    await page.goBack();
    await page.waitForSelector('#reader', { state:'hidden' });
    assert.equal(await total(), count);
    await page.reload();
    await page.click('#saved');
    assert.equal(await total(), 1);
    const item = page.locator('.project .title').first();
    assert.equal(await item.getAttribute('data-id'), exact[0].id);
    await page.click('.project .save');
    assert.equal(await total(), 0);
    await page.click('#restore');
    assert.equal(await total(), data.articles.length);

    await page.click('#bars button:last-child');
    assert.equal(await total(), data.stats.latest_count);
    await page.click('#clear');
    if (data.articles.length > 12) {
      await page.click('#more');
      assert.equal(await page.locator('.project').count(), Math.min(24,data.articles.length));
    }
    // Simulate a private browser that denies storage access.
    await page.addInitScript(() => {
      Object.defineProperty(window, 'localStorage', {
        get() { throw new DOMException('Denied', 'SecurityError'); }
      });
    });
    await page.reload();
    await page.locator('.project .save').first().click();
    assert.match(await page.innerText('#notice'), /仅本次有效/);
    await page.click('#saved');
    assert.equal(await total(), 1);
    assert.deepEqual(errors, []);
  });
}
