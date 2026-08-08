const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

async function main() {
  const baseUrl = process.argv[2] || 'http://127.0.0.1:8781';
  const outputDir = path.resolve(process.argv[3] || '.');
  fs.mkdirSync(outputDir, { recursive: true });
  const browser = await chromium.launch({ headless: true });
  const evidence = { status: 'PASS', base_url: baseUrl, external_submit: false, checks: {} };
  try {
    for (const profile of [
      { name: 'desktop', viewport: { width: 1440, height: 1000 } },
      { name: 'mobile', viewport: { width: 390, height: 844 } },
    ]) {
      const context = await browser.newContext({ viewport: profile.viewport, locale: 'ja-JP' });
      const page = await context.newPage();
      const errors = [];
      page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
      page.on('pageerror', error => errors.push(String(error)));
      const response = await page.goto(`${baseUrl}/pageflowai/apply`, { waitUntil: 'networkidle' });
      if (!response || response.status() !== 200) throw new Error(`${profile.name} page status`);
      await page.getByRole('heading', { name: '導入相談' }).waitFor();
      await page.getByText('送信だけでは契約・課金・アカウント発行は始まりません。').waitFor();
      const submit = page.getByRole('button', { name: '安全に相談を送る' });
      if (!(await submit.isVisible())) throw new Error(`${profile.name} submit button hidden`);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      if (overflow) throw new Error(`${profile.name} horizontal overflow`);
      const html = await page.content();
      if (html.includes('PAGEFLOWAI_CUSTOMER_CORE_INTAKE_SECRET')) throw new Error('secret name exposed');
      if (errors.length) throw new Error(`${profile.name} console errors: ${errors.join(' | ')}`);
      const screenshot = path.join(outputDir, `pageflow-application-${profile.name}.png`);
      await page.screenshot({ path: screenshot, fullPage: true });
      evidence.checks[profile.name] = { status: 'PASS', screenshot, console_errors: 0, horizontal_overflow: false };
      await context.close();
    }
    const request = await browser.newContext();
    const challenge = await request.request.get(`${baseUrl}/api/public/pageflowai/application-challenge`);
    const challengeBody = await challenge.json();
    if (challenge.status() !== 200 || challengeBody.ok !== true || String(challengeBody.challenge_token || '').length < 100) {
      throw new Error('challenge endpoint');
    }
    evidence.checks.challenge = { status: 'PASS', cache_control: challenge.headers()['cache-control'] || '' };
    await request.close();
  } finally {
    await browser.close();
  }
  fs.writeFileSync(path.join(outputDir, 'pageflow-application-ui-e2e.json'), `${JSON.stringify(evidence, null, 2)}\n`, 'utf8');
  process.stdout.write(`${JSON.stringify(evidence)}\n`);
}

main().catch(error => {
  process.stderr.write(`${error.stack || error}\n`);
  process.exit(1);
});
