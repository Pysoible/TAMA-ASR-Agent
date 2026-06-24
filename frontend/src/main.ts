import './styles.css';
import { marked } from 'marked';
import DOMPurify from 'dompurify';
import { fetchJson, postJson, type JsonMap } from './api';

marked.setOptions({ breaks: true, gfm: true });

type Part = JsonMap;

const state: {
  parts: Part[];
  dict: JsonMap | null;
  llm: JsonMap | null;
  running: boolean;
  sending: boolean;
  dictResult: JsonMap | null;
  dictRunning: boolean;
  asr: JsonMap | null;
  asrResult: JsonMap | null;
  asrRunning: boolean;
} = { parts: [], dict: null, llm: null, running: false, sending: false, dictResult: null, dictRunning: false, asr: null, asrResult: null, asrRunning: false };

let ingestText = '';
let perDomain = 6;
let dryRun = false;
let audioPath = '';
let audioTwoPass = true;

const EXAMPLES = [
  '现在词库有多大？各领域分布如何？',
  '帮我纠正这句语音识别结果：我们用顿构鸡施工要注意摊落度',
  '给"路建"和"能源"领域各自动扩充几个易错词',
  '判断这些词该不该入库：坍落度、公安局、稀浆封层',
];

const app = document.getElementById('app')!;

function render() {
  app.innerHTML = '';
  app.append(topbar(), layout());
  const stream = document.querySelector<HTMLElement>('.chat-stream');
  if (stream) stream.scrollTop = stream.scrollHeight;
}

function el(tag: string, cls?: string, html?: string): HTMLElement {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (html !== undefined) n.innerHTML = html;
  return n;
}

function topbar(): HTMLElement {
  const bar = el('div', 'topbar');
  const brand = el('div', 'brand');
  brand.append(el('h1', undefined, '领域语音识别纠错助手'), el('span', undefined, 'ASR Domain-Term Agent · Claude Code SDK'));
  bar.append(brand, el('div', 'spacer'));

  if (state.dict?.ok) {
    bar.append(badge('accent', `词库 ${state.dict.dict_size} 词`));
  } else if (state.dict) {
    bar.append(badge('', '词库未就绪'));
  }
  const mode = state.llm?.authMode === 'manual' ? (state.llm?.model || 'manual') : 'Claude SDK 登录态';
  bar.append(badge('blue', mode));
  if (state.asr) bar.append(badge(state.asr.enabled ? 'accent' : '', state.asr.enabled ? '音频就绪' : '音频未启用'));
  const live = badge(state.running ? 'live' : '', state.running ? '运行中' : '空闲');
  live.classList.add('badge');
  live.prepend(el('span', 'dot'));
  bar.append(live);
  return bar;
}

function badge(variant: string, text: string): HTMLElement {
  return el('span', `badge ${variant}`.trim(), text);
}

function layout(): HTMLElement {
  const wrap = el('div', 'layout');
  wrap.append(chatCard(), rightRail());
  return wrap;
}

function chatCard(): HTMLElement {
  const card = el('div', 'chat-card');
  const stream = el('div', 'chat-stream');

  const display = state.parts.filter(isDisplayable);
  if (display.length === 0) {
    const empty = el('div', 'empty');
    empty.append(
      el('h2', undefined, '开始和领域纠错助手对话'),
      el('div', undefined, '它能动态更新领域词库，并按词库识别并替换 ASR 转写里的错字。试试右侧的示例。'),
    );
    stream.append(empty);
  } else {
    for (const p of display) stream.append(renderPart(p));
  }

  card.append(stream, composer());
  return card;
}

function isDisplayable(p: Part): boolean {
  if (p.type === 'tool_call') return true;
  if (p.type === 'text' && (p.role === 'user' || p.role === 'assistant')) return (p.text || '').trim().length > 0;
  if (p.type === 'result' && p.raw?.is_error) return true;
  return false;
}

function renderPart(p: Part): HTMLElement {
  if (p.type === 'tool_call') return toolCard(p);
  if (p.type === 'result' && p.raw?.is_error) return el('div', 'sys-error', escapeHtml(p.text || '出错了'));
  const who = p.role === 'user' ? 'user' : 'assistant';
  const msg = el('div', `msg ${who}`);
  msg.append(el('div', 'who', who === 'user' ? '你' : '助手'));
  const bubble = el('div', 'bubble');
  bubble.innerHTML = who === 'user' ? escapeHtml(p.text || '') : renderMarkdown(p.text || '');
  msg.append(bubble);
  return msg;
}

function toolCard(p: Part): HTMLElement {
  const det = el('details', 'tool') as HTMLDetailsElement;
  const sum = el('summary');
  sum.append(
    el('span', 'tname', escapeHtml(shortToolName(p.name))),
    el('span', 'tintend', escapeHtml(p.intend || p.text || '调用工具')),
    el('span', `tstatus ${p.status || 'pending'}`, p.status === 'completed' ? '完成' : '进行中'),
  );
  det.append(sum);
  const body = el('div', 'body');
  if (p.input && Object.keys(p.input).length) {
    const blk = el('div');
    blk.append(el('div', 'label', '参数'), el('pre', undefined, escapeHtml(pretty(p.input))));
    body.append(blk);
  }
  if (p.resultText) {
    const blk = el('div');
    blk.append(el('div', 'label', '结果'), el('pre', undefined, escapeHtml(prettyResult(p.resultText))));
    body.append(blk);
  }
  det.append(body);
  return det;
}

function composer(): HTMLElement {
  const box = el('div', 'composer');
  const ta = el('textarea') as HTMLTextAreaElement;
  ta.placeholder = '描述你的需求，例如：把这句 ASR 结果纠错…（Enter 发送，Shift+Enter 换行）';
  ta.value = pendingText;
  ta.addEventListener('input', () => { pendingText = ta.value; autoGrow(ta); });
  ta.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); doSend(); }
  });
  setTimeout(() => autoGrow(ta), 0);

  const send = el('button', undefined, '发送') as HTMLButtonElement;
  send.disabled = state.sending || state.running;
  send.addEventListener('click', () => doSend());

  const stop = el('button', 'danger', '停止') as HTMLButtonElement;
  stop.hidden = !(state.running || state.sending);
  stop.addEventListener('click', () => doInterrupt());

  box.append(ta, send, stop);
  return box;
}

function rightRail(): HTMLElement {
  const rail = el('div', 'right-rail');

  // dictionary panel
  const dp = el('div', 'panel');
  const head = el('h3');
  head.append(document.createTextNode('领域词库'));
  if (state.dict?.ok) head.append(el('span', 'count', `${state.dict.dict_size} 词`));
  dp.append(head);
  if (state.dict?.ok) {
    const counts: Record<string, number> = state.dict.domain_counts || {};
    const max = Math.max(1, ...Object.values(counts));
    const dist = el('div', 'dist');
    for (const [name, n] of Object.entries(counts).sort((a, b) => b[1] - a[1])) {
      const row = el('div', 'row');
      const bar = el('div', 'bar');
      const fill = el('i'); fill.style.width = `${(n / max) * 100}%`;
      bar.append(fill);
      row.append(el('span', 'name', escapeHtml(name)), bar, el('span', 'val', String(n)));
      dist.append(row);
    }
    dp.append(dist);
  } else {
    dp.append(el('div', 'muted-note', escapeHtml(state.dict?.error || '加载中…')));
  }
  rail.append(dp);

  rail.append(expandPanel());
  rail.append(audioPanel());

  // examples panel
  const ep = el('div', 'panel');
  ep.append(el('h3', undefined, '示例'));
  const chips = el('div', 'chips');
  for (const ex of EXAMPLES) {
    const chip = el('button', 'chip', escapeHtml(ex)) as HTMLButtonElement;
    chip.addEventListener('click', () => { pendingText = ex; render(); const ta = document.querySelector('textarea'); ta?.focus(); });
    chips.append(chip);
  }
  ep.append(chips);
  rail.append(ep);

  // tools note
  const np = el('div', 'panel');
  np.append(el('h3', undefined, '四个工具'));
  np.append(el('div', 'muted-note',
    '① <b>update_dictionary</b> 动态更新领域词库（统计 / 判别入库 / 自动生成）。<br>② <b>recognize_and_correct</b> 按词库近音检索并纠正文本错字。<br>③ <b>transcribe_audio</b> 音频两遍法转写（Qwen-audio+vLLM，ModelArts）。<br>④ <b>evaluate_asr</b> 批量评测词库收益（CER / 术语召回）。<br><br>判别 / 生成 / 纠错由 DeepSeek 驱动；agent 主循环由 Claude Code SDK 驱动；音频由 ms-swift + vLLM 驱动。',
  ));
  rail.append(np);

  return rail;
}

function expandPanel(): HTMLElement {
  const p = el('div', 'panel');
  const head = el('h3');
  head.append(document.createTextNode('词库扩充'));
  if (state.dictRunning) head.append(el('span', 'count', '运行中…'));
  p.append(head);

  // manual ingest
  p.append(el('div', 'field-label', '手动入库（每行一个候选词，走三关判别）'));
  const ta = el('textarea', 'mini') as HTMLTextAreaElement;
  ta.placeholder = '例如：\n坍落度\n稀浆封层\n公安局';
  ta.value = ingestText;
  ta.disabled = state.dictRunning;
  ta.addEventListener('input', () => { ingestText = ta.value; });
  p.append(ta);

  // auto expand
  const row = el('div', 'form-row');
  const lbl = el('label', 'inline', '每领域生成');
  const num = el('input', 'num') as HTMLInputElement;
  num.type = 'number'; num.min = '1'; num.max = '30'; num.value = String(perDomain);
  num.disabled = state.dictRunning;
  num.addEventListener('input', () => { perDomain = Math.max(1, Number(num.value) || 6); });
  lbl.append(num);
  const dr = el('label', 'inline checkbox') as HTMLLabelElement;
  const cb = el('input') as HTMLInputElement;
  cb.type = 'checkbox'; cb.checked = dryRun; cb.disabled = state.dictRunning;
  cb.addEventListener('change', () => { dryRun = cb.checked; });
  dr.append(cb, document.createTextNode(' 只判别不写入'));
  row.append(lbl, dr);
  p.append(row);

  const btns = el('div', 'form-row');
  const ingestBtn = el('button', 'secondary', '入库选词') as HTMLButtonElement;
  ingestBtn.disabled = state.dictRunning;
  ingestBtn.addEventListener('click', () => doIngest());
  const expandBtn = el('button', undefined, state.dictRunning ? '生成中…' : '全领域自动扩充') as HTMLButtonElement;
  expandBtn.disabled = state.dictRunning;
  expandBtn.addEventListener('click', () => doExpand());
  btns.append(ingestBtn, expandBtn);
  p.append(btns);

  if (state.dictResult) p.append(dictResultView(state.dictResult));
  return p;
}

function dictResultView(r: JsonMap): HTMLElement {
  const box = el('div', 'dict-result');
  if (!r.ok) { box.append(el('div', 'sys-error', escapeHtml(r.error || '操作失败'))); return box; }
  const tag = r.dry_run ? '（dry-run）' : '';
  box.append(el('div', 'res-head', `${r._op === 'generate' ? '自动扩充' : '入库'}${tag}：入库 ${r.n_added} · 丢弃 ${r.n_rejected} · 重复 ${r.n_dup ?? 0} · 词库 ${r.dict_size}`));
  const added = (r.added || []) as JsonMap[];
  if (added.length) {
    const ul = el('div', 'res-list');
    for (const a of added.slice(0, 30)) ul.append(el('span', 'res-add', `+ ${escapeHtml(a.term)} · ${escapeHtml(a.domain)} · ${a.final_score}`));
    box.append(ul);
  }
  const rej = (r.rejected || []) as JsonMap[];
  if (rej.length) {
    const ul = el('div', 'res-list');
    for (const a of rej.slice(0, 12)) ul.append(el('span', 'res-rej', `– ${escapeHtml(a.term)} · ${escapeHtml(a.reason || '')}`));
    box.append(ul);
  }
  return box;
}

function audioPanel(): HTMLElement {
  const p = el('div', 'panel');
  const head = el('h3');
  head.append(document.createTextNode('音频转写（两遍法）'));
  if (state.asr) head.append(el('span', 'count', state.asr.enabled ? '就绪' : '未启用'));
  p.append(head);

  if (state.asr && !state.asr.enabled) {
    p.append(el('div', 'muted-note', '当前机器未启用音频推理。需在装有 GPU + ms-swift + vLLM 的 ModelArts 上设置 <b>ASR_AUDIO_ENABLED=1</b>，并让 <b>ASR_MODEL_PATH</b> 指向 Qwen-audio 模型。下面仍可填路径，到那台机器即可用。'));
  }

  const inp = el('input', 'path-input') as HTMLInputElement;
  inp.type = 'text';
  inp.placeholder = '音频路径，如 segment_1/xxx.wav 或绝对路径';
  inp.value = audioPath;
  inp.disabled = state.asrRunning;
  inp.addEventListener('input', () => { audioPath = inp.value; });
  p.append(inp);

  const row = el('div', 'form-row');
  const tp = el('label', 'inline checkbox') as HTMLLabelElement;
  const cb = el('input') as HTMLInputElement;
  cb.type = 'checkbox'; cb.checked = audioTwoPass; cb.disabled = state.asrRunning;
  cb.addEventListener('change', () => { audioTwoPass = cb.checked; });
  tp.append(cb, document.createTextNode(' 两遍法纠错'));
  const btn = el('button', undefined, state.asrRunning ? '转写中…' : '转写') as HTMLButtonElement;
  btn.disabled = state.asrRunning;
  btn.addEventListener('click', () => doTranscribe());
  row.append(tp, btn);
  p.append(row);

  if (state.asrResult) p.append(asrResultView(state.asrResult));
  return p;
}

function asrResultView(r: JsonMap): HTMLElement {
  const box = el('div', 'dict-result');
  if (!r.ok) { box.append(el('div', 'sys-error', escapeHtml(r.error || '转写失败'))); return box; }
  box.append(el('div', 'res-head', `裸转写 (Pass1)`));
  box.append(el('div', 'muted-note', escapeHtml(r.pass1_text || '')));
  if (r.two_pass) {
    box.append(el('div', 'res-head', `纠正后 (Pass2)${r.domain ? ' · ' + escapeHtml(r.domain) : ''}`));
    box.append(el('div', undefined, escapeHtml(r.final_text || '')));
    const applied = (r.applied_terms || []) as string[];
    if (applied.length) box.append(el('div', 'res-add', '替换：' + escapeHtml(applied.join('、'))));
  }
  return box;
}

// ---- actions ----
let pendingText = '';

async function doTranscribe() {
  const audio = audioPath.trim();
  if (!audio || state.asrRunning) return;
  state.asrRunning = true; render();
  try {
    const r = await postJson('/api/asr/transcribe', { audio, two_pass: audioTwoPass });
    state.asrResult = r.result || null;
  } catch (e: any) {
    state.asrResult = { ok: false, error: String(e?.message || e) };
  } finally {
    state.asrRunning = false; render();
  }
}

async function doIngest() {
  const terms = ingestText.split(/[\n,，、]/).map((s) => s.trim()).filter(Boolean);
  if (!terms.length || state.dictRunning) return;
  state.dictRunning = true; render();
  try { await postJson('/api/dictionary/ingest', { terms, dry_run: dryRun }); }
  catch (e: any) { state.dictRunning = false; alert(String(e?.message || e)); render(); }
}

async function doExpand() {
  if (state.dictRunning) return;
  if (!confirm(`将让大模型对全部 10 个领域、每个生成 ${perDomain} 个候选词并判别入库，可能耗时 1-2 分钟。继续？`)) return;
  state.dictRunning = true; render();
  try { await postJson('/api/dictionary/expand', { per_domain: perDomain, dry_run: dryRun }); }
  catch (e: any) { state.dictRunning = false; alert(String(e?.message || e)); render(); }
}

async function doSend() {
  const text = pendingText.trim();
  if (!text || state.sending || state.running) return;
  state.sending = true;
  pendingText = '';
  // optimistic user bubble
  state.parts = [...state.parts, { type: 'text', role: 'user', text }];
  render();
  try {
    await postJson('/api/send', { text });
  } catch (e: any) {
    state.parts = [...state.parts, { type: 'result', role: 'system', text: String(e?.message || e), raw: { is_error: true } }];
  } finally {
    state.sending = false;
    await refresh();
  }
}

async function doInterrupt() {
  try { await postJson('/api/interrupt', {}); } catch {}
  await refresh();
}

async function refresh() {
  try {
    const [parts, dict] = await Promise.all([
      fetchJson<Part[]>('/api/main-log'),
      fetchJson<JsonMap>('/api/dictionary-stats'),
    ]);
    state.parts = parts;
    state.dict = dict;
  } catch {}
  render();
}

async function bootstrap() {
  try {
    const b = await fetchJson<JsonMap>('/api/bootstrap');
    state.parts = b.mainParts || [];
    state.dict = b.dictionaryStats || null;
    state.llm = b.llmConfig || null;
    state.running = !!b.runtime?.running;
    state.dictRunning = !!b.runtime?.dictionaryRunning;
    state.dictResult = b.dictionaryResult || null;
    state.asr = b.asrStatus || null;
  } catch (e) {
    state.dict = { ok: false, error: '后端未连接' };
  }
  render();
}

function connectSSE() {
  const es = new EventSource('/api/events');
  es.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === 'bootstrap_snapshot' && msg.data?.bootstrap) {
        const b = msg.data.bootstrap;
        state.parts = b.mainParts || state.parts;
        state.dict = b.dictionaryStats || state.dict;
        state.llm = b.llmConfig || state.llm;
        state.running = !!b.runtime?.running;
        state.dictRunning = !!b.runtime?.dictionaryRunning;
        state.dictResult = b.dictionaryResult || state.dictResult;
        state.asr = b.asrStatus || state.asr;
        render();
        return;
      }
      if (msg.type === 'live') { state.running = !!msg.data?.running; void refresh(); return; }
      if (msg.type === 'dictionary') { state.dictRunning = !!msg.data?.running; render(); return; }
      if (msg.type === 'dictionary_result') { state.dictResult = msg.data?.result || state.dictResult; state.dictRunning = false; void refresh(); return; }
      if (msg.type === 'part' || msg.type === 'error') { void refresh(); return; }
    } catch {}
  };
  es.onerror = () => { /* browser auto-reconnects */ };
}

// ---- helpers ----
function renderMarkdown(text: string): string {
  return DOMPurify.sanitize(marked.parse(text) as string);
}
function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]!));
}
function shortToolName(name?: string): string {
  if (!name) return 'tool';
  return name.replace(/^mcp__asr_agent__/, '');
}
function pretty(v: any): string { try { return JSON.stringify(v, null, 2); } catch { return String(v); } }
function prettyResult(s: string): string {
  try { return JSON.stringify(JSON.parse(s), null, 2); } catch { return s; }
}
function autoGrow(ta: HTMLTextAreaElement) { ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight, 160) + 'px'; }

bootstrap();
connectSSE();
