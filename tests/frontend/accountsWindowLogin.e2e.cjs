// Run with: NODE_PATH=<path containing playwright> node --test tests/frontend/accountsWindowLogin.e2e.cjs
// Vite serves the real component; every API request is fulfilled locally in Playwright.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const path = require('node:path');
const fs = require('node:fs');
const { chromium } = require('playwright');

const frontend = path.resolve(__dirname, '../../web/frontend');
const base = 'http://127.0.0.1:4179';
const fixture = `accounts-e2e-${process.pid}.tsx`;
const fixturePath = path.join(frontend, 'src', fixture);
const html = `<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head><body><div id="root"></div><script type="module">import RefreshRuntime from "/@react-refresh"; RefreshRuntime.injectIntoGlobalHook(window); window.$RefreshReg$ = () => {}; window.$RefreshSig$ = () => type => type; window.__vite_plugin_react_preamble_installed__ = true;</script><script type="module" src="/@vite/client"></script><script type="module" src="/src/${fixture}"></script></body></html>`;

test('account window login can recover from failure and refresh identity on mobile', async () => {
  fs.writeFileSync(fixturePath, "import React from 'react'; import { createRoot } from 'react-dom/client'; import AccountsPage from './components/AccountsPage'; import './index.css'; createRoot(document.getElementById('root')!).render(<AccountsPage />);");
  const server = spawn(process.execPath, ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', '4179', '--strictPort'], { cwd: frontend, stdio: 'ignore' });
  let browser;
  try {
    for (let i = 0; ; i++) {
      try { await fetch(base); break; } catch (e) { if (i === 100 || server.exitCode !== null) throw e; await new Promise(r => setTimeout(r, 100)); }
    }
    browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' });
    const context = await browser.newContext({ viewport: { width: 375, height: 812 } });
    const page = await context.newPage();
    page.on('pageerror', error => console.error(error));
    page.setDefaultTimeout(5000);
    const starts = {}; const identities = {}; const polls = {}; const requests = [];
    const accounts = ['xiaohongshu', 'wechat-oa'].map(platform => ({ platform, name: platform === 'xiaohongshu' ? '小红书' : '微信公众号', backend: platform === 'xiaohongshu' ? 'xhs' : 'wechat-oa', supported: true, loggedIn: false, note: '' }));
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== base) return route.abort();
      if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
      if (!url.pathname.startsWith('/api/')) return route.continue();
      requests.push(`${route.request().method()} ${url.pathname}`);
      let value; let status = 200;
      if (url.pathname === '/api/accounts') value = accounts;
      else if (url.pathname.includes('/whoami')) {
        const platform = url.pathname.split('/')[3];
        identities[platform] = (identities[platform] || 0) + 1;
        value = { loggedIn: !!starts[platform] && starts[platform] > 1, name: platform + '-identity', avatar: '' };
      } else {
        const platform = url.pathname.includes('xiaohongshu') ? 'xiaohongshu' : 'wechat-oa';
        const startPath = platform === 'xiaohongshu' ? '/api/login/xiaohongshu' : '/api/accounts/wechat-oa/mp-login';
        if (url.pathname === startPath && route.request().method() === 'POST') {
          starts[platform] = (starts[platform] || 0) + 1;
          if (starts[platform] === 1) { status = 500; value = { detail: '模拟启动失败' }; }
          else value = { mode: 'window', state: 'window_login', message: '请在官方窗口登录', qr: '' };
        } else if (url.pathname === startPath + '/status') {
          polls[platform] = (polls[platform] || 0) + 1;
          value = starts[platform] > 1 ? (polls[platform] < 5 ? { mode: 'window', state: 'window_login', message: '请在官方窗口登录', qr: '' } : { mode: 'window', state: 'success', message: '登录成功', qr: '' }) : { mode: 'window', state: 'unknown', message: '', qr: '' };
        } else { status = 404; value = { detail: 'unexpected API call' }; }
      }
      await route.fulfill({ status, json: value });
    });
    await page.goto(base);
    for (const platform of ['xiaohongshu', 'wechat-oa']) {
      const name = platform === 'xiaohongshu' ? '小红书' : '微信公众号';
      const card = page.locator('.account-card').filter({ hasText: name });
      await card.getByRole('button', { name: '登录', exact: true }).focus();
      await page.keyboard.press('Enter');
      await page.getByText('模拟启动失败').first().waitFor();
      await card.getByRole('button', { name: '重试登录' }).evaluate(button => { button.click(); button.click(); });
      await card.getByText('请在官方窗口登录').waitFor();
      assert.equal(starts[platform], 2, 'duplicate clicks must not start another login');
      await page.reload();
      await card.getByText('请在官方窗口登录').waitFor();
      assert.equal(starts[platform], 2, 'returning must resume without starting another login');
      assert.equal(await page.locator('img[alt="登录二维码"]').count(), 0);
      await card.getByText(platform + '-identity').waitFor({ timeout: 5000 });
      assert.ok(identities[platform] >= 2, 'successful login must refresh identity');
    }
    assert.ok(requests.includes('POST /api/login/xiaohongshu'));
    assert.ok(requests.includes('POST /api/accounts/wechat-oa/mp-login'));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await context.close();
  } finally {
    if (browser) await browser.close();
    server.kill('SIGTERM');
    fs.rmSync(fixturePath, { force: true });
  }
});
