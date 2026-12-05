import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import { test } from 'node:test';

const require = createRequire(new URL('../../web/frontend/package.json', import.meta.url));
const ts = require('typescript');
const source = readFileSync(new URL('../../web/frontend/src/components/AccountsPage.tsx', import.meta.url), 'utf8');
const parsed = ts.createSourceFile('AccountsPage.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const component = parsed.statements.find(node =>
  ts.isFunctionDeclaration(node) && node.name?.text === 'AccountsPage');
const names = ['closeQr', 'handleLogin'];
const statements = component.body.statements.filter(node =>
  ts.isVariableStatement(node) && node.declarationList.declarations.some(declaration =>
    names.includes(declaration.name.getText(parsed))));
assert.equal(statements.length, names.length);
const { outputText } = ts.transpileModule(
  statements.map(node => node.getText(parsed)).join('\n') + '\n({ closeQr, handleLogin });',
  { compilerOptions: { target: ts.ScriptTarget.ES2022 } });

test('a failed old avatar does not prevent a newly verified avatar from rendering', () => {
  const avatar = parsed.statements.find(node =>
    ts.isFunctionDeclaration(node) && node.name?.text === 'Avatar');
  const { outputText: compiled } = ts.transpileModule(
    avatar.getText(parsed) + '\nAvatar;',
    { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX } },
  );
  let broken = '';
  const render = runInNewContext(compiled, {
    exports: {},
    useState: () => [broken, value => { broken = value; }],
    require: () => ({ jsx: (type, props) => ({ type, props }) }),
  });
  const old = render({ url: 'https://self.test/old', name: 'Me' });
  assert.equal(old.type, 'img');
  old.props.onError();
  assert.equal(render({ url: 'https://self.test/old', name: 'Me' }).type, 'div');
  const current = render({ url: 'https://self.test/current', name: 'Me' });
  assert.equal(current.type, 'img');
  assert.equal(current.props.src, 'https://self.test/current');
});

test('manual account verification updates the card and identity from the same result', async () => {
  const declaration = component.body.statements.find(node =>
    ts.isVariableStatement(node) && node.declarationList.declarations.some(variable =>
      variable.name.getText(parsed) === 'runWhoami'));
  const { outputText: compiled } = ts.transpileModule(
    declaration.getText(parsed) + '\nrunWhoami;',
    { compilerOptions: { target: ts.ScriptTarget.ES2022 } },
  );
  let accounts = [{ platform: 'wechat-oa', loggedIn: true }];
  let identity = {};
  const verify = runInNewContext(compiled, {
    useCallback: callback => callback,
    whoamiRequests: { current: {} },
    aliveRef: { current: true },
    setWhoami: callback => { identity = callback(identity); },
    setWhoamiErrors: () => {},
    setAccounts: callback => { accounts = callback(accounts); },
    setWhoamiCache: () => {},
    accountWhoami: async (platform, force) => {
      assert.equal(platform, 'wechat-oa');
      assert.equal(force, true);
      return { loggedIn: false, name: '', avatar: '' };
    },
  });
  verify('wechat-oa');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(accounts[0].loggedIn, false);
  assert.equal(identity['wechat-oa'].loggedIn, false);
});

test('failed account verification preserves the last verified nickname and avatar', async () => {
  const declaration = component.body.statements.find(node =>
    ts.isVariableStatement(node) && node.declarationList.declarations.some(variable =>
      variable.name.getText(parsed) === 'runWhoami'));
  const { outputText: compiled } = ts.transpileModule(
    declaration.getText(parsed) + '\nrunWhoami;',
    { compilerOptions: { target: ts.ScriptTarget.ES2022 } },
  );
  const cached = { loggedIn: true, name: 'Own channel', avatar: 'https://self.test/channel.png' };
  let identity = { 'weixin-channels': cached };
  const verify = runInNewContext(compiled, {
    useCallback: callback => callback,
    whoamiRequests: { current: {} },
    aliveRef: { current: true },
    setWhoami: callback => { identity = callback(identity); },
    setWhoamiErrors: () => {},
    getWhoamiCache: () => ({ 'weixin-channels': cached }),
    setAccounts: () => assert.fail('unknown identity cannot update login state'),
    setWhoamiCache: () => assert.fail('unknown identity cannot be cached'),
    accountWhoami: async () => { throw new Error('identity endpoint not ready'); },
  });
  verify('weixin-channels');
  assert.equal(identity['weixin-channels'], 'loading');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(identity['weixin-channels'], cached);
});

function setup() {
  const state = { qr: null, busy: '', err: '', intervals: [], verifies: [], accounts: [] };
  const pending = [];
  const qrRequest = { current: 0 };
  const pollRef = { current: null };
  const aliveRef = { current: true };
  let status = { state: 'qr_ready', message: '', qr: '_login/test.png', qrTs: 123 };
  let statusRequest = async () => status;
  const start = () => new Promise((resolve, reject) => pending.push({ resolve, reject }));
  const change = key => value => {
    state[key] = typeof value === 'function' ? value(state[key]) : value;
  };
  const handlers = runInNewContext(outputText, {
    Error,
    useCallback: callback => callback,
    qrRequest, aliveRef, pollRef,
    whoamiRequests: { current: {} }, qrPlatformRef: { current: '' },
    setQr: change('qr'), setBusy: change('busy'), setErr: change('err'),
    setAccounts: change('accounts'), setWhoami: () => {},
    setSmsCode: () => {}, setSmsErr: () => {}, setSmsBusy: () => {},
    setTerminalMsg: change('terminalMsg'), setQrNonce: () => {},
    setWhoamiCache: () => {}, openCred: () => { state.credentials = true; },
    load: () => {}, runWhoami: platform => state.verifies.push(platform),
    stopPoll: () => { pollRef.current = null; },
    startLogin: start,
    loginStatus: () => statusRequest(),
    setInterval: (callback, delay) => {
      const interval = { callback, delay };
      state.intervals.push(interval);
      return interval;
    },
  });
  return { handlers, state, pending, aliveRef, setStatus: value => { status = value; },
    setStatusRequest: callback => { statusRequest = callback; } };
}

{
  const handler = 'handleLogin';
  test(`${handler} serializes polling and never overwrites terminal success`, async () => {
    const view = setup();
    const operation = view.handlers[handler]({ platform: 'weixin-channels', name: '视频号', supported: true });
    view.pending[0].resolve({ mode: 'qr', state: 'starting' });
    await operation;
    let resolve;
    let calls = 0;
    view.setStatusRequest(() => {
      calls += 1;
      return new Promise(done => { resolve = done; });
    });
    const poll = view.state.intervals[0].callback;
    const first = poll();
    await poll();
    assert.equal(calls, 1);
    resolve({ state: 'success', message: '登录成功', qr: '' });
    await first;
    await poll();
    assert.equal(calls, 1);
    assert.equal(view.state.qr.state, 'success');
    assert.deepEqual(view.state.verifies, ['weixin-channels']);
  });

  test(`${handler} surfaces persistent polling failures instead of spinning forever`, async () => {
    const view = setup();
    const operation = view.handlers[handler]({ platform: 'weixin-channels', name: '视频号', supported: true });
    view.pending[0].resolve({ mode: 'qr', state: 'starting' });
    await operation;
    view.setStatusRequest(async () => { throw new Error('network'); });
    for (let attempt = 0; attempt < 5; attempt += 1) await view.state.intervals[0].callback();
    assert.equal(view.state.qr.state, 'error');
    assert.match(view.state.qr.message, /连接中断/);
    assert.equal(view.state.qr.qr, '');
  });

  test(`${handler} opens the login modal before its start request resolves`, async () => {
    const view = setup();
    const operation = view.handlers[handler]({ platform: 'weixin-channels', name: '视频号', supported: true });
    assert.equal(view.state.qr.state, 'starting');
    assert.equal(view.state.qr.qr, '');
    assert.equal(view.pending.length, 1);
    view.pending[0].resolve({ mode: 'qr', state: 'starting', qr: '' });
    await operation;
    assert.equal(view.state.intervals[0].delay, 1000);
    await view.state.intervals[0].callback();
    assert.equal(view.state.qr.state, 'qr_ready');
    assert.equal(view.state.qr.qrTs, 123);
  });

  test(`${handler} keeps a closed modal closed when its start response arrives`, async () => {
    const view = setup();
    const operation = view.handlers[handler]({ platform: 'weixin-channels', name: '视频号', supported: true });
    view.handlers.closeQr();
    view.pending[0].resolve({ mode: 'qr', state: 'qr_ready', qr: 'old.png' });
    await operation;
    assert.equal(view.state.qr, null);
    assert.equal(view.state.busy, '');
    assert.equal(view.state.intervals.length, 0);
  });

  test(`${handler} shows startup failures inside the open modal`, async () => {
    const view = setup();
    const operation = view.handlers[handler]({ platform: 'weixin-channels', name: '视频号', supported: true });
    view.pending[0].reject(new Error('启动失败'));
    await operation;
    assert.equal(view.state.qr.state, 'error');
    assert.equal(view.state.qr.message, '启动失败');
    assert.equal(view.state.busy, '');
  });

  test(`${handler} discards polling responses from a previous login`, async () => {
    const view = setup();
    const account = { platform: 'weixin-channels', name: '视频号', supported: true };
    const first = view.handlers[handler](account);
    view.pending[0].resolve({ mode: 'qr', state: 'starting' });
    await first;
    const oldPoll = view.state.intervals[0].callback;
    const second = view.handlers[handler]({ ...account, platform: 'zhihu', name: '知乎' });
    view.setStatus({ state: 'success', message: '', qr: '' });
    await oldPoll();
    assert.equal(view.state.qr.platform, 'zhihu');
    assert.equal(view.state.qr.state, 'starting');
    assert.equal(view.state.verifies.length, 0);
    view.pending[1].resolve({ mode: 'qr', state: 'starting' });
    await second;
  });
}

test('the rendered Heybox button starts only the official window flow and verifies identity', async () => {
  const { outputText: compiled } = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  });
  let cursor = 0;
  const slots = [];
  const effects = [];
  const timers = new Map();
  const listeners = new Map();
  const events = {
    addEventListener(key, callback) {
      if (!listeners.has(key)) listeners.set(key, new Set());
      listeners.get(key).add(callback);
    },
    removeEventListener: (key, callback) => listeners.get(key)?.delete(callback),
  };
  const changed = (previous, next) => !previous || next.some((value, i) => !Object.is(value, previous[i]));
  const react = {
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [slots[index], update => { slots[index] = typeof update === 'function' ? update(slots[index]) : update; }];
    },
    useRef(initial) {
      const index = cursor++;
      return slots[index] ??= { current: initial };
    },
    useCallback(callback, deps) {
      const index = cursor++;
      if (changed(slots[index]?.deps, deps)) slots[index] = { callback, deps };
      return slots[index].callback;
    },
    useEffect(callback, deps) {
      const index = cursor++;
      if (!changed(slots[index]?.deps, deps)) return;
      effects.push(() => {
        slots[index]?.cleanup?.();
        slots[index] = { deps, cleanup: callback() };
      });
    },
  };
  const element = (type, props) => ({ type, props });
  const account = { platform: 'heybox', backend: 'heybox', name: '小黑盒', supported: true, loggedIn: false };
  let status = { state: 'unknown', message: '' };
  let start;
  let attempts = 0;
  let verified = 0;
  const modules = {
    react,
    'react/jsx-runtime': { jsx: element, jsxs: element },
    '../lib/api': {
      fetchAccounts: async () => [account],
      loginStatus: async platform => platform === 'heybox' ? status : { state: 'unknown' },
      mpLoginStatus: async () => ({ state: 'unknown' }),
      startLogin: platform => {
        assert.equal(platform, 'heybox');
        attempts += 1;
        return new Promise((resolve, reject) => { start = { resolve, reject }; });
      },
      accountWhoami: async (platform, force) => {
        assert.equal(platform, 'heybox');
        assert.equal(force, true);
        verified += 1;
        return { loggedIn: true, name: '真实作者', accountId: '47', avatar: '' };
      },
    },
    '../lib/whoami': { getWhoamiCache: () => ({}), setWhoamiCache() {}, verifyStale() {} },
    './icons': { IconRefresh() {} },
  };
  const exports = {};
  runInNewContext(compiled, {
    exports, require: name => modules[name], Error,
    window: events, document: { ...events, visibilityState: 'visible' },
    setTimeout: callback => {
      const id = Symbol();
      timers.set(id, callback);
      return id;
    },
    clearTimeout: id => timers.delete(id),
  });
  const render = () => {
    cursor = 0;
    const tree = exports.default();
    effects.splice(0).forEach(effect => effect());
    return tree;
  };
  function* elements(node) {
    if (Array.isArray(node)) {
      for (const child of node) yield* elements(child);
    } else if (node?.props) {
      yield node;
      yield* elements(node.props.children);
    }
  }
  const button = (tree, label) => {
    const match = [...elements(tree)].find(({ type, props }) => type === 'button' && props.children === label);
    assert.ok(match, label);
    return match.props;
  };
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const noModal = tree => assert.ok(![...elements(tree)].some(({ props }) => props.className === 'overlay'));
  render();
  await settle();
  assert.equal(attempts, 0);
  const login = button(render(), '登录');
  const first = login.onClick();
  await login.onClick();
  assert.equal(attempts, 1);
  noModal(render());
  assert.equal(button(render(), '启动中…').disabled, true);
  start.reject(new Error('启动失败'));
  await first;

  const failed = render();
  noModal(failed);
  assert.ok([...elements(failed)].some(({ props }) => props.role === 'status' && props.children === '启动失败'));
  const retry = button(failed, '重试登录').onClick();
  status = { state: 'window_login', message: '请在小黑盒官方窗口完成登录' };
  start.resolve({ mode: 'window', ...status });
  await retry;
  noModal(render());
  await settle();
  assert.equal(button(render(), '请在浏览器窗口登录').disabled, true);
  assert.equal(verified, 0);

  // Leaving the account page releases client polling. Returning follows the existing runner.
  for (const slot of slots) slot?.cleanup?.();
  slots.length = 0;
  assert.equal(timers.size, 0);
  render();
  await settle();
  assert.equal(button(render(), '请在浏览器窗口登录').disabled, true);
  assert.equal(attempts, 2);
  await settle();
  status = { state: 'success', message: '' };
  for (const listener of listeners.get('focus')) listener();
  await settle();
  const completed = render();
  noModal(completed);
  assert.equal(verified, 1);
  assert.ok([...elements(completed)].some(({ props }) => props.children === '真实作者'));
  assert.ok(button(completed, '校验账号'));
});
