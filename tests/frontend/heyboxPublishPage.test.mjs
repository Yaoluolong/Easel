import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const require = createRequire(new URL('../../web/frontend/package.json', import.meta.url));
const ts = require('typescript');

function compile(path, modules, globals = {}) {
  const source = readFileSync(new URL(`../../web/frontend/src/${path}`, import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
  } });
  const exports = {};
  runInNewContext(outputText, { exports, require: name => modules[name], URL, ...globals });
  return exports;
}

const identity = { loggedIn: true, accountId: 'account-a', name: '测试账号' };
const draft = { draftId: 'draft-a', title: '标题', body: '正文', media: ['second.webp', 'first.png'], tags: '', persona: '' };
const ready = { state: 'preview_ready', previewUrl: 'https://www.xiaoheihe.cn/creator/draft/1', iframe: 'unknown' };
const deferred = () => {
  let resolve;
  const pending = new Promise(done => { resolve = done; });
  return { pending, resolve };
};

function setup({ account = async () => identity, preview = async () => ready,
  publish = async () => ({ state: 'published', stage: 'publish', retryable: false }) } = {}) {
  const slots = [];
  const calls = [];
  let cursor;
  let effects;
  let dirty;
  let props = { draft, adapting: false, active: true };
  const element = (type, props) => ({ type, props });
  const wrap = (label, handler) => (...args) => {
    calls.push([label, ...args]);
    return handler(...args);
  };
  const component = compile('components/HeyboxPublishControls.tsx', {
    react: {
      useState(initial) {
        const index = cursor++;
        slots[index] ??= { value: initial };
        return [slots[index].value, value => {
          const next = typeof value === 'function' ? value(slots[index].value) : value;
          dirty ||= next !== slots[index].value;
          slots[index].value = next;
        }];
      },
      useRef(value) { return slots[cursor++] ??= { current: value }; },
      useLayoutEffect(callback, deps) {
        const index = cursor++;
        if (deps.some((dep, position) => dep !== slots[index]?.deps[position])) {
          effects.push(() => {
            slots[index]?.cleanup?.();
            slots[index] = { deps, cleanup: callback() };
          });
        }
      },
    },
    'react/jsx-runtime': { jsx: element, jsxs: element },
    '../lib/api': {
      accountWhoami: wrap('account', account),
      previewHeybox: wrap('preview', preview),
      publishHeybox: wrap('publish', publish),
      ApiError: class extends Error {},
    },
  }).default;

  function render(next) {
    props = { ...props, ...next };
    let tree;
    do {
      cursor = 0;
      effects = [];
      dirty = false;
      tree = component(props);
      effects.forEach(effect => effect());
    } while (dirty);
    return tree;
  }

  function nodes(tree) {
    if (Array.isArray(tree)) return tree.flatMap(nodes);
    return !tree || typeof tree !== 'object' ? [] : [tree, ...nodes(tree.props.children)];
  }

  function button(label) {
    const node = nodes(render()).find(node => node.type === 'button' && node.props.children === label);
    assert.ok(node, `Missing button: ${label}`);
    return node.props;
  }

  return {
    render, button, calls,
    iframe: () => nodes(render()).find(node => node.type === 'iframe'),
    review: () => nodes(render()).find(node => node.type === 'input').props.onChange({ target: { checked: true } }),
    text: () => JSON.stringify(render()),
    async click(label) {
      const control = button(label);
      assert.equal(control.disabled, false);
      control.onClick();
      await new Promise(resolve => setImmediate(resolve));
    },
  };
}

const previewLabel = '预览小黑盒草稿';
const publishLabel = '发布到小黑盒';

test('migrates legacy local drafts and preserves identity and image order on reload', () => {
  const values = new Map([['postcraft_publish_draft', JSON.stringify({ title: '旧标题', body: '旧正文' })]]);
  const store = compile('lib/store.ts', {}, { localStorage: {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  } });
  const migrated = store.loadPublishDraft();
  assert.equal(migrated.title, '旧标题');
  assert.equal(migrated.body, '旧正文');
  assert.match(migrated.draftId, /^[A-Za-z0-9_-]+$/);
  assert.equal(migrated.media.length, 0);
  store.savePublishDraft({ ...migrated, media: draft.media });
  const reloaded = store.loadPublishDraft();
  assert.equal(reloaded.draftId, migrated.draftId);
  assert.deepEqual(Array.from(reloaded.media), draft.media);
});

test('preview requires explicit action and a fresh account check, followed by explicit review', async () => {
  const app = setup();
  app.render({ active: false });
  app.render({ active: true });
  assert.deepEqual(app.calls, []);
  await app.click(previewLabel);
  assert.deepEqual(app.calls[0], ['account', 'heybox', true]);
  assert.equal(app.calls[1][1].accountId, identity.accountId);
  assert.deepEqual(app.calls[1][1].media, draft.media);
  assert.equal(app.iframe().props.src, ready.previewUrl);
  assert.equal(app.iframe().props.onLoad, undefined);
  assert.equal(app.button(publishLabel).disabled, true);
  app.review();
  const click = app.button(publishLabel).onClick;
  click();
  click();
  await new Promise(resolve => setImmediate(resolve));
  const submissions = app.calls.filter(([action]) => action === 'publish');
  assert.equal(submissions.length, 1);
  assert.equal(submissions[0][1].reviewed, true);
  assert.equal(submissions[0][1].body, draft.body);
  assert.match(app.text(), /已发布/);
  assert.equal(app.button(publishLabel).disabled, true);
});

test('discard in-flight previews after editing, clearing the draft, or switching channels', async () => {
  for (const next of [{ draft: { ...draft, body: '改写正文' } },
    { draft: { ...draft, draftId: 'draft-b' } }, { active: false }]) {
    const response = deferred();
    const app = setup({ preview: () => response.pending });
    await app.click(previewLabel);
    assert.match(app.text(), /正在检查授权并同步草稿/);
    app.render(next);
    response.resolve(ready);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(app.iframe(), undefined);
  }
});

test('prevents sending reviewed content after the authorized account changes', async () => {
  let current = identity;
  const app = setup({ account: async () => current });
  await app.click(previewLabel);
  app.review();
  current = { ...identity, accountId: 'account-b' };
  await app.click(publishLabel);
  assert.equal(app.iframe(), undefined);
  assert.match(app.text(), /授权账号已切换/);
  assert.equal(app.calls.some(([action]) => action === 'publish'), false);
});

test('shows login, request errors, and official browser fallback', async () => {
  const guest = setup({ account: async () => ({ loggedIn: false }) });
  await guest.click(previewLabel);
  assert.match(guest.text(), /尚未登录/);
  assert.equal(guest.calls.length, 1);
  const failure = setup({ preview: async () => { throw new Error('请求失败'); } });
  await failure.click(previewLabel);
  assert.match(failure.text(), /请求失败/);
  assert.equal(failure.button(previewLabel).disabled, false);
  const blocked = setup({ preview: async () => ({ ...ready, iframe: 'blocked' }) });
  await blocked.click(previewLabel);
  assert.match(blocked.text(), /在浏览器打开官方草稿/);
  assert.match(blocked.text(), /登录同一小黑盒账号/);
  assert.equal(blocked.iframe(), undefined);
  const unsafe = setup({ preview: async () => ({ ...ready, previewUrl: 'https://xiaoheihe.cn.example.com/draft' }) });
  await unsafe.click(previewLabel);
  assert.equal(unsafe.iframe(), undefined);
  assert.match(unsafe.text(), /未收到有效/);
});

test('shows pending review, allows retryable failure, and locks unknown outcomes', async () => {
  for (const [state, message, retryable] of [
    ['pending_review', /等待小黑盒审核/, false],
    ['failed', /小黑盒操作失败/, true],
    ['unknown', /结果未确认/, false],
  ]) {
    const app = setup({ publish: async () => ({ state, retryable, stage: 'publish' }) });
    await app.click(previewLabel);
    app.review();
    await app.click(publishLabel);
    assert.match(app.text(), message);
    assert.equal(app.button(publishLabel).disabled, !retryable);
  }
});
