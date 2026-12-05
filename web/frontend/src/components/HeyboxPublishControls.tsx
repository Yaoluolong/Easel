import { useLayoutEffect, useRef, useState } from 'react';
import { accountWhoami, ApiError, previewHeybox, publishHeybox } from '../lib/api';
import type { AccountWhoami, HeyboxDraft, HeyboxResult } from '../lib/api';

type Receipt = Exclude<HeyboxResult, { state: 'preview_ready' }>;
const resultLabels = {
  published: '已发布',
  pending_review: '已提交，等待小黑盒审核',
  failed: '小黑盒操作失败',
  unknown: '小黑盒操作结果未确认',
};

function officialUrl(value?: string) {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    if (url.protocol === 'https:' && !url.username && !url.password &&
        ['xiaoheihe.cn', 'www.xiaoheihe.cn'].includes(url.host)) return url.href;
  } catch { /* malformed URL */ }
}

export default function HeyboxPublishControls({ draft, adapting, active }: { draft: HeyboxDraft; adapting: boolean; active: boolean }) {
  const snapshot = JSON.stringify(draft);
  const version = useRef(0);
  const inFlight = useRef(false);
  const [account, setAccount] = useState<AccountWhoami>();
  const [busy, setBusy] = useState<'preview' | 'publish' | 'account'>();
  const [error, setError] = useState('');
  const [preview, setPreview] = useState<{ url: string; blocked: boolean }>();
  const [reviewed, setReviewed] = useState(false);
  const [receipt, setReceipt] = useState<{ draftId: string; accountId: string; result: Receipt }>();

  useLayoutEffect(() => {
    setPreview(undefined);
    setReviewed(false);
    setError('');
    return () => { version.current += 1; };
  }, [snapshot, adapting, active]);

  const valid = draft.title.trim() && draft.body.trim() && draft.media.length >= 1 &&
    draft.media.length <= 32 && draft.media.every(path => /\.(png|jpe?g|gif|webp|bmp)$/i.test(path));
  const result = receipt?.draftId === draft.draftId && receipt.accountId === account?.accountId
    ? receipt.result : undefined;
  const locked = result && (result.state === 'published' || result.state === 'pending_review' || !result.retryable);

  const run = async (action: NonNullable<typeof busy>) => {
    if (!active || inFlight.current || (action !== 'account' && (!valid || adapting || locked)) ||
        (action === 'publish' && (!reviewed || !preview || !account?.accountId))) return;
    inFlight.current = true;
    const started = version.current;
    setBusy(action);
    setError('');
    if (action !== 'publish') {
      setPreview(undefined);
      setReviewed(false);
    }
    let submitted = false;
    try {
      const identity = await accountWhoami('heybox', true);
      if (started !== version.current) return;
      setAccount(identity);
      if (!identity.loggedIn || !identity.accountId) {
        setPreview(undefined);
        setReviewed(false);
        return;
      }
      if (action === 'account') return;
      if (action === 'publish' && identity.accountId !== account?.accountId) {
        setPreview(undefined);
        setReviewed(false);
        setError('小黑盒授权账号已切换，请重新预览并确认。');
        return;
      }
      // A blocked result belongs to the identity returned by the fresh session check.
      if (receipt?.draftId === draft.draftId && receipt.accountId === identity.accountId &&
          (receipt.result.state === 'published' || receipt.result.state === 'pending_review' || !receipt.result.retryable)) return;
      const payload = { ...draft, accountId: identity.accountId };
      submitted = action === 'publish';
      const response = submitted
        ? await publishHeybox({ ...payload, reviewed: true })
        : await previewHeybox(payload);
      if (response.state !== 'preview_ready') {
        if (started !== version.current && !submitted && response.retryable) return;
        setReceipt({ draftId: draft.draftId, accountId: identity.accountId, result: response });
        return;
      }
      if (started !== version.current) return;
      if (submitted) {
        setReceipt({ draftId: draft.draftId, accountId: identity.accountId,
          result: { state: 'unknown', stage: 'publish', retryable: false } });
        return;
      }
      const url = officialUrl(response.previewUrl);
      if (url) {
        setReceipt(undefined);
        setPreview({ url, blocked: response.iframe === 'blocked' });
      } else {
        setError('未收到有效的小黑盒官方 HTTPS 草稿地址。');
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : '请求失败，请稍后重试。';
      const rejected = error instanceof ApiError && error.status >= 400 && error.status < 500;
      if (submitted && !rejected && account?.accountId) {
        setReceipt({ draftId: draft.draftId, accountId: account.accountId,
          result: { state: 'unknown', stage: 'publish', retryable: false, message } });
      } else if (started === version.current) {
        setError(message);
      }
    } finally {
      inFlight.current = false;
      setBusy(undefined);
    }
  };

  const publishedUrl = officialUrl(result?.url);
  return <div className="pv-body heybox-controls">
    <div className="heybox-actions">
      <span>{account?.loggedIn && account.accountId ? `授权账号 ${account.name || account.accountId}` : '预览时检查小黑盒授权账号'}</span>
      <button type="button" className="btn btn-sm" disabled={!!busy} onClick={() => void run('account')}>检查授权账号</button>
    </div>
    {account && (!account.loggedIn || !account.accountId) &&
      <p role="status">小黑盒尚未登录或授权已失效，请在账号页登录后重试。</p>}
    {!valid && <p>请填写标题、正文，并按发布顺序选取 1 至 32 张图片（PNG、JPEG、GIF、WebP 或 BMP）。</p>}
    <div className="heybox-actions">
      <button type="button" className="btn btn-sm" disabled={!valid || adapting || !!busy || !!locked}
        onClick={() => void run('preview')}>预览小黑盒草稿</button>
      {preview && <a href={preview.url} target="_blank" rel="noopener noreferrer">在浏览器打开官方草稿</a>}
    </div>
    {busy && <p role="status">{busy === 'preview' ? '正在检查授权并同步草稿…'
      : busy === 'publish' ? '正在检查授权并提交发布…' : '正在检查小黑盒授权…'}</p>}
    {error && <p role="alert">{error}</p>}
    {preview && <>
      {preview.blocked ? <p role="status">小黑盒限制在此处嵌入草稿，请在浏览器打开官方草稿。</p>
        : <>
          <p>草稿已同步。若画面空白、被浏览器拦截或要求登录，请在浏览器打开官方草稿，并登录同一小黑盒账号。</p>
          <iframe className="heybox-preview" title="小黑盒官方草稿预览" src={preview.url}
            referrerPolicy="no-referrer" onError={() => setPreview(current => current?.url === preview.url ? { ...current, blocked: true } : current)} />
        </>}
      {preview.blocked && <p>如官方页面要求登录，请登录同一小黑盒账号。</p>}
      {!locked && <label className="draft-toggle">
        <input type="checkbox" checked={reviewed} disabled={!!busy}
          onChange={event => setReviewed(event.target.checked)} />
        <span>我已核对当前版本的标题、正文和图片，确认提交到小黑盒。</span>
      </label>}
      <button type="button" className="btn btn-sm btn-primary" disabled={!reviewed || !!busy || !!locked}
        onClick={() => void run('publish')}>发布到小黑盒</button>
    </>}
    {result && <div role="status" className="heybox-result">
      {resultLabels[result.state]}{result.message && ` · ${result.message}`}
      {result.state === 'unknown' && !result.retryable &&
        (result.stage === 'publish' ? '。请先到小黑盒作品列表核对。' : '。请先到小黑盒草稿箱核对。')}
      {result.retryable && (result.state === 'failed' || result.state === 'unknown') && '。可以重试。'}
      {publishedUrl && <a href={publishedUrl} target="_blank" rel="noopener noreferrer">查看小黑盒作品</a>}
    </div>}
  </div>;
}
