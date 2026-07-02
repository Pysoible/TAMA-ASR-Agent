import './styles.css';
import { marked } from 'marked';
import DOMPurify from 'dompurify';
import { apiUrl, fetchJson, postJson, postForm, type JsonMap } from './api';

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
  view: 'chat' | 'domain' | 'review';
  domainData: JsonMap | null;
  domainLoading: boolean;
  domainSelectMode: boolean;
  proposal: JsonMap | null;
  proposalRunning: boolean;
  selection: Set<string>;
  manual: JsonMap[];
  commitResult: JsonMap | null;
  textCorrect: JsonMap | null;
  textCorrectRunning: boolean;
  textCorrectInput: string;
  textCorrectSelectAll: boolean;
  tts: JsonMap | null;
  ttsRunning: boolean;
  ttsVoices: JsonMap[];
  ttsPerDomain: number;
  ttsLimitEnabled: boolean;
  ttsVoice: string;
  ttsDomains: string[];
  ttsSelection: Set<string>;
  splitRatio: number;
} = {
  parts: [], dict: null, llm: null, running: false, sending: false,
  dictResult: null, dictRunning: false, asr: null, asrResult: null, asrRunning: false,
  view: 'chat', domainData: null, domainLoading: false, domainSelectMode: false,
  proposal: null, proposalRunning: false, selection: new Set(), manual: [], commitResult: null,
  textCorrect: null, textCorrectRunning: false, textCorrectInput: '', textCorrectSelectAll: false,
  tts: null, ttsRunning: false, ttsVoices: [], ttsPerDomain: 10, ttsLimitEnabled: false, ttsVoice: 'zh-CN-XiaoxiaoNeural', ttsDomains: [],
  ttsSelection: new Set(),
  splitRatio: Number(localStorage.getItem('asr-agent-split-ratio') || 0.42),
};

const DOMAINS = ['制造行业', '公共事业与政府机构', '房产', '金融行业', '能源', '路建', '建筑', '建材', '资源与重工业', '商贸与零售行业'];
// GB/T 4754-2017 国民经济行业分类 20 门类 — 新领域从这里取（与后端一致）
const GB_SECTIONS = ['农、林、牧、渔业', '采矿业', '制造业', '电力、热力、燃气及水生产和供应业', '建筑业', '批发和零售业', '交通运输、仓储和邮政业', '住宿和餐饮业', '信息传输、软件和信息技术服务业', '金融业', '房地产业', '租赁和商务服务业', '科学研究和技术服务业', '水利、环境和公共设施管理业', '居民服务、修理和其他服务业', '教育', '卫生和社会工作', '文化、体育和娱乐业', '公共管理、社会保障和社会组织', '国际组织'];

let ingestText = '';
let perDomain = 6;
let dryRun = false;
let audioPath = '';
let audioTwoPass = true;
let domainSearch = '';
let manualTerm = '';
let manualDomain = DOMAINS[0];

const EXAMPLES = [
  '现在词库有多大？各领域分布如何？',
  '帮我纠正这句语音识别结果：我们用顿构鸡施工要注意摊落度',
  '给"路建"和"能源"领域各自动扩充几个易错词',
  '判断这些词该不该入库：坍落度、公安局、稀浆封层',
];

const MIN_SPLIT_RATIO = 0.26;
const MAX_SPLIT_RATIO = 0.72;

const app = document.getElementById('app')!;

function render() {
  // Preserve scroll positions across DOM rebuild
  const rightRail = document.querySelector<HTMLElement>('.right-rail');
  const rightScroll = rightRail?.scrollTop ?? 0;
  const chatStream = document.querySelector<HTMLElement>('.chat-stream');
  const chatWasAtBottom = chatStream ? chatStream.scrollTop + chatStream.clientHeight >= chatStream.scrollHeight - 10 : false;

  app.innerHTML = '';
  app.append(topbar());
  if (state.view === 'domain') {
    app.append(domainScreen());
  } else if (state.view === 'review') {
    app.append(reviewScreen());
  } else {
    app.append(layout());
    const stream = document.querySelector<HTMLElement>('.chat-stream');
    if (stream) {
      if (chatWasAtBottom) stream.scrollTop = stream.scrollHeight;
    }
  }

  // Restore right-rail scroll position
  const rail = document.querySelector<HTMLElement>('.right-rail');
  if (rail) rail.scrollTop = rightScroll;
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
  wrap.style.setProperty('--left-pane-ratio', String(state.splitRatio));
  const left = chatCard();
  const divider = el('div', 'layout-divider');
  divider.title = '拖动调整左右区域宽度';
  attachSplitDrag(divider);
  wrap.append(left, divider, rightRail());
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
    dp.append(el('div', 'muted-note', '点击任一领域查看该领域全部词 →'));
    const counts: Record<string, number> = state.dict.domain_counts || {};
    const max = Math.max(1, ...Object.values(counts));
    const dist = el('div', 'dist');
    for (const [name, n] of Object.entries(counts).sort((a, b) => b[1] - a[1])) {
      const row = el('div', 'row clickable') as HTMLElement;
      row.title = `查看「${name}」的全部词`;
      const bar = el('div', 'bar');
      const fill = el('i'); fill.style.width = `${(n / max) * 100}%`;
      bar.append(fill);
      row.append(el('span', 'name', escapeHtml(name)), bar, el('span', 'val', String(n)));
      row.addEventListener('click', () => openDomain(name));
      dist.append(row);
    }
    dp.append(dist);
  } else {
    dp.append(el('div', 'muted-note', escapeHtml(state.dict?.error || '加载中…')));
  }
  rail.append(dp);

  rail.append(expandPanel());
  rail.append(audioPanel());
  rail.append(textCorrectPanel());
  rail.append(ttsPanel());
  rail.append(docPanel());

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
  if (r._op === 'generate' && r.generated_per_domain) {
    const gen = r.generated_per_domain as Record<string, number>;
    const short = (r.shortlisted_per_domain || {}) as Record<string, number>;
    const lines = Object.keys(gen).sort().map((name) => `${name}: 生成 ${gen[name] ?? 0} → 送审 ${short[name] ?? 0}`);
    if (lines.length) box.append(el('div', 'muted-note', escapeHtml(lines.join(' · '))));
  }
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

function expectedTtsCount(): number {
  if (!state.dict?.ok || !state.dict.domain_counts) return 0;
  const domains = state.ttsDomains.length > 0 ? state.ttsDomains : Object.keys(state.dict.domain_counts);
  let total = 0;
  const limit = state.ttsLimitEnabled ? state.ttsPerDomain : 0;
  for (const d of domains) {
    const n = state.dict.domain_counts[d] || 0;
    total += limit > 0 ? Math.min(n, limit) : n;
  }
  return total;
}

function ttsPanel(): HTMLElement {
  const p = el('div', 'panel');
  const head = el('h3');
  head.append(document.createTextNode('TTS语料生成'));
  if (state.ttsRunning) head.append(el('span', 'count', '生成中…'));
  if (state.tts?.ok) head.append(el('span', 'count', `${state.tts.audio_files_ok ?? 0} 音频 / ${state.tts.total_terms ?? 0} 术语`));
  p.append(head);
  p.append(el('div', 'muted-note', '把领域词库中的术语扩展为自然句子，再用 TTS 合成语音。按领域限量时，会先从高分、易错词池里随机抽样。'));

  // domain selector
  if (state.dict?.ok) {
    const counts: Record<string, number> = state.dict.domain_counts || {};
    const domainNames = Object.keys(counts).sort();
    if (domainNames.length > 0) {
      if (state.ttsDomains.length === 0) state.ttsDomains = [...domainNames];
      p.append(el('div', 'field-label', '选择领域（默认全选）'));
      const domainChips = el('div', 'chips');
      for (const d of domainNames) {
        const checked = state.ttsDomains.includes(d);
        const row = el('div', 'form-row');
        row.style.marginTop = '4px';

        const chip = el('label', 'inline checkbox') as HTMLLabelElement;
        const cb = el('input') as HTMLInputElement;
        cb.type = 'checkbox'; cb.checked = checked;
        cb.addEventListener('change', () => {
          if (cb.checked) { if (!state.ttsDomains.includes(d)) state.ttsDomains.push(d); }
          else { state.ttsDomains = state.ttsDomains.filter((x) => x !== d); }
        });
        chip.append(cb, document.createTextNode(` ${d} (${counts[d] || 0})`));
        cb.addEventListener('change', () => { updateCountPreview(); });

        const linkBtn = el('button', 'ghost-x', '→') as HTMLButtonElement;
        linkBtn.style.fontSize = '11px'; linkBtn.style.minHeight = '20px'; linkBtn.style.padding = '0 4px';
        linkBtn.title = `查看「${d}」全部词`;
        linkBtn.addEventListener('click', () => openDomain(d));

        row.append(chip, linkBtn);
        domainChips.append(row);
      }
      p.append(domainChips);
    }
  }

  // live count preview
  const countPreview = el('div', 'muted-note');
  countPreview.style.marginTop = '4px';
  const updateCountPreview = () => {
    const n = expectedTtsCount();
    if (n <= 0) {
      countPreview.textContent = '未选择任何领域';
      return;
    }
    countPreview.innerHTML = state.ttsLimitEnabled
      ? `将从每个领域的高分易错词池中随机抽样，预计生成 <b>${n}</b> 个术语`
      : `将为当前选择领域的全部词生成 TTS，预计 <b>${n}</b> 个术语`;
  };

  // per_domain (optional)
  const numRow = el('div', 'form-row');
  const limitCb = el('input') as HTMLInputElement;
  limitCb.type = 'checkbox'; limitCb.checked = state.ttsLimitEnabled;
  const limitLabel = el('label', 'inline checkbox');
  limitLabel.append(limitCb, document.createTextNode(' 限制数量'));
  const num = el('input', 'num') as HTMLInputElement;
  num.type = 'number'; num.min = '1'; num.max = '999'; num.value = String(state.ttsPerDomain);
  num.disabled = state.ttsRunning || !state.ttsLimitEnabled;
  num.style.opacity = state.ttsLimitEnabled ? '1' : '0.4';
  limitCb.addEventListener('change', () => {
    state.ttsLimitEnabled = limitCb.checked;
    num.disabled = state.ttsRunning || !limitCb.checked;
    num.style.opacity = limitCb.checked ? '1' : '0.4';
    updateCountPreview();
  });
  num.addEventListener('input', () => {
    state.ttsPerDomain = Math.max(1, Number(num.value) || 10);
    updateCountPreview();
  });
  numRow.append(limitLabel, num, el('span', undefined, ' 个/领域'));
  numRow.style.flexWrap = 'wrap';

  // voice selector
  if (state.ttsVoices.length > 0) {
    const sel = el('select', 'mini-input') as HTMLSelectElement;
    sel.style.flex = '1';
    for (const v of state.ttsVoices) {
      const opt = el('option') as HTMLOptionElement;
      opt.value = v.id; opt.textContent = v.label;
      if (v.id === state.ttsVoice) opt.selected = true;
      sel.append(opt);
    }
    sel.addEventListener('change', () => { state.ttsVoice = sel.value; });
    numRow.append(sel);
  }
  p.append(numRow);

  const btn = el('button', undefined, state.ttsRunning ? '生成中…' : '开始生成') as HTMLButtonElement;
  btn.disabled = state.ttsRunning;
  btn.addEventListener('click', () => {
    const perDomain = state.ttsLimitEnabled ? state.ttsPerDomain : 0;
    doTtsGenerate(perDomain);
  });
  const allBtn = el('button', 'secondary', state.ttsRunning ? '生成中…' : '全词库生成') as HTMLButtonElement;
  allBtn.disabled = state.ttsRunning;
  allBtn.addEventListener('click', () => doTtsGenerateAll());
  const actionRow = el('div', 'form-row');
  actionRow.append(btn, allBtn);
  p.append(actionRow);

  // cross-domain selection summary + generate button
  if (state.ttsSelection.size > 0) {
    const selBar = el('div', 'domain-tts-bar');
    selBar.style.marginTop = '8px';
    selBar.append(el('span', undefined, `已跨领域选择 ${state.ttsSelection.size} 个术语`));
    const genSelBtn = el('button', undefined, state.ttsRunning ? '生成中…' : '生成已选') as HTMLButtonElement;
    genSelBtn.style.fontSize = '11px'; genSelBtn.style.minHeight = '28px';
    genSelBtn.disabled = state.ttsRunning;
    genSelBtn.addEventListener('click', () => doTtsGenerateSelected(Array.from(state.ttsSelection)));
    const clrBtn = el('button', 'secondary', '清空选择') as HTMLButtonElement;
    clrBtn.style.fontSize = '11px'; clrBtn.style.minHeight = '28px';
    clrBtn.addEventListener('click', () => { state.ttsSelection = new Set(); render(); });
    selBar.append(genSelBtn, clrBtn);
    p.append(selBar);
  }

  // result
  if (state.tts?.ok) {
    p.append(ttsResultView(state.tts));
  } else if (state.tts && !state.tts.ok) {
    p.append(el('div', 'sys-error', escapeHtml(state.tts.error || '生成失败')));
  }

  return p;
}

let _audioEl: HTMLAudioElement | null = null;

function playSingleAudio(audioPath: string) {
  if (_audioEl) { _audioEl.pause(); _audioEl = null; }
  const url = apiUrl(`/api/dictionary/tts-audio?file=${encodeURIComponent(audioPath.split('/').pop() || audioPath)}`);
  const a = new Audio(url);
  _audioEl = a;
  a.play().catch(() => {});
}

function playAudioSequence(paths: string[], results: JsonMap[]) {
  let idx = 0;
  const okPaths = paths.filter((_, i) => results[i]?.ok);
  if (!okPaths.length) return;
  function next() {
    if (idx >= okPaths.length) { _audioEl = null; return; }
    const url = apiUrl(`/api/dictionary/tts-audio?file=${encodeURIComponent(okPaths[idx].split('/').pop() || okPaths[idx])}`);
    const a = new Audio(url);
    _audioEl = a;
    a.onended = () => { idx++; next(); };
    a.play().catch(() => {});
  }
  if (_audioEl) { _audioEl.pause(); _audioEl = null; }
  next();
}

function ttsResultView(r: JsonMap): HTMLElement {
  const box = el('div', 'dict-result');
  const elapsed = r.elapsed_sec ? ` · ${r.elapsed_sec}s` : '';
  const failed = (r.total_terms ?? 0) - (r.audio_files_ok ?? 0);
  const headLine = `生成完成${elapsed} · 语句 ${r.sentences_generated ?? 0} · 音频 ${r.audio_files_ok ?? 0} · 术语 ${r.total_terms ?? 0}`;
  box.append(el('div', 'res-head', headLine));
  if (r.selection_mode === 'high_score_random_pool') {
    box.append(el('div', 'muted-note', '本次模式：按领域从高分易错词池随机抽样'));
  } else if (r.selection_mode === 'all_terms') {
    box.append(el('div', 'muted-note', '本次模式：当前范围内全词库生成'));
  }
  if (failed > 0) {
    box.append(el('div', 'muted-note', `${failed} 个音频合成失败（详见 JSON）`));
  }
  if (r.output_dir) box.append(el('div', 'muted-note', `输出目录: ${escapeHtml(r.output_dir)}`));
  if (r.manifest_file) box.append(el('div', 'muted-note', `清单: ${escapeHtml(r.manifest_file)}`));

  const items = (r.items || []) as JsonMap[];
  if (items.length > 0) {
    const list = el('div', 'res-list');
    list.style.maxHeight = '360px';
    for (const it of items.slice(0, 50)) {
      const icon = it.ok ? '✓' : '✗';
      const cls = it.ok ? 'res-add' : 'res-rej';
      const term = escapeHtml(it.term || '');
      const sentences = (it.sentences || []) as string[];
      const audioFiles = (it.audio_files || []) as string[];
      const audioResults = (it.audio_results || []) as JsonMap[];
      const nAudio = it.n_audio_ok ?? 0;

      const row = el('div', cls);
      row.style.padding = '4px 0';

      // Term header with play-all button
      const hdr = el('div');
      hdr.style.display = 'flex'; hdr.style.alignItems = 'center'; hdr.style.gap = '6px';
      hdr.style.cursor = 'pointer';
      const toggle = el('span', undefined, '▶');
      toggle.style.fontSize = '10px'; toggle.style.transition = 'transform 0.2s';
      hdr.append(toggle, el('span', undefined, `${icon} ${term}`));
      if (nAudio > 0) {
        const playAll = el('button', undefined, `▶ 播放全部(${nAudio})`) as HTMLButtonElement;
        playAll.style.fontSize = '10px'; playAll.style.minHeight = '22px'; playAll.style.padding = '0 8px';
        playAll.addEventListener('click', (e) => {
          e.stopPropagation();
          playAudioSequence(audioFiles, audioResults);
        });
        hdr.append(playAll);
      }
      if (sentences.length > 0) {
        hdr.append(el('span', 'muted-note', `[${nAudio}/${sentences.length}]`));
      }
      row.append(hdr);

      // Expandable detail: 3 sentences with audio players
      const detail = el('div');
      detail.style.display = 'none'; detail.style.paddingLeft = '18px'; detail.style.marginTop = '4px';
      for (let si = 0; si < sentences.length; si++) {
        const sRow = el('div');
        sRow.style.display = 'flex'; sRow.style.alignItems = 'center'; sRow.style.gap = '6px';
        sRow.style.fontSize = '11px'; sRow.style.marginBottom = '3px';
        const ar = audioResults[si] || {};
        const hasAudio = ar.ok;
        const sText = escapeHtml(sentences[si].length > 50 ? sentences[si].substring(0, 50) + '…' : sentences[si]);
        if (hasAudio && audioFiles[si]) {
          const btn = el('button', undefined, '▶') as HTMLButtonElement;
          btn.style.fontSize = '10px'; btn.style.minHeight = '20px'; btn.style.padding = '0 6px';
          btn.addEventListener('click', () => playSingleAudio(audioFiles[si]));
          sRow.append(btn);
        } else {
          sRow.append(el('span', undefined, '✗'));
        }
        sRow.append(el('span', undefined, sText));
        detail.append(sRow);
      }
      row.append(detail);

      // Toggle expand
      hdr.addEventListener('click', () => {
        const vis = detail.style.display === 'none';
        detail.style.display = vis ? 'block' : 'none';
        toggle.textContent = vis ? '▼' : '▶';
      });

      list.append(row);
    }
    if (items.length > 50) list.append(el('div', 'muted-note', `…还有 ${items.length - 50} 条`));
    box.append(list);
  }

  // download JSON button
  if (r.manifest_file) {
    const dlBtn = el('button', 'secondary full-width', '下载 JSON 清单') as HTMLButtonElement;
    dlBtn.addEventListener('click', () => {
      // fetch the manifest JSON and trigger download
      fetch(apiUrl('/api/dictionary/tts-result')).then((resp) => resp.blob()).then((blob) => {
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url; a.download = 'tts_manifest.json'; a.click();
        URL.revokeObjectURL(url);
      });
    });
    box.append(dlBtn);
  }

  return box;
}

async function doTtsGenerateSelected(terms: string[]) {
  if (!terms.length || state.ttsRunning) return;
  state.ttsRunning = true;
  state.tts = null;
  render();
  try {
    await postJson('/api/dictionary/tts-generate-selected', {
      terms,
      voice: state.ttsVoice,
      concurrency: 4,
    });
  } catch (e: any) {
    state.ttsRunning = false;
    state.tts = { ok: false, error: String(e?.message || e) };
    render();
  }
}

async function doTtsGenerate(perDomain?: number) {
  if (state.ttsRunning) return;
  state.ttsRunning = true;
  state.tts = null;
  render();
  try {
    await postJson('/api/dictionary/tts-generate', {
      domains: state.ttsDomains.length > 0 ? state.ttsDomains : null,
      per_domain: perDomain ?? state.ttsPerDomain,
      voice: state.ttsVoice,
      concurrency: 4,
    });
  } catch (e: any) {
    state.ttsRunning = false;
    state.tts = { ok: false, error: String(e?.message || e) };
    render();
  }
}

async function doTtsGenerateAll() {
  if (state.ttsRunning) return;
  const scope = state.ttsDomains.length > 0 ? `当前所选 ${state.ttsDomains.length} 个领域` : '整个词库';
  if (!confirm(`将对${scope}中的全部术语生成 TTS，任务可能较大。继续？`)) return;
  await doTtsGenerate(0);
}
function textCorrectPanel(): HTMLElement {
  const p = el('div', 'panel');
  const head = el('h3');
  head.append(document.createTextNode('文本自动纠错'));
  if (state.textCorrectRunning) head.append(el('span', 'count', '纠错中…'));
  if (state.textCorrect?.ok) {
    const diffs = (state.textCorrect.diff || []) as JsonMap[];
    const nChanges = diffs.filter((s: JsonMap) => s.kind === 'replace' || s.kind === 'insert').length;
    head.append(el('span', 'count', nChanges > 0 ? `纠正 ${nChanges} 处` : '无变化'));
  }
  p.append(head);
  p.append(el('div', 'muted-note', '粘贴或上传 .txt 文本，自动识别纠错并替换，确认后可将新术语导入领域词库。'));

  // input area
  // Button created first so the textarea handler can toggle it directly
  const row = el('div', 'form-row');
  const btn = el('button', undefined, state.textCorrectRunning ? '纠错中…' : '开始纠错') as HTMLButtonElement;
  btn.disabled = state.textCorrectRunning || !state.textCorrectInput.trim();
  btn.addEventListener('click', () => doTextCorrect());
  row.append(btn);

  const ta = el('textarea', 'mini') as HTMLTextAreaElement;
  ta.placeholder = '在此粘贴待纠错文本…';
  ta.value = state.textCorrectInput;
  ta.disabled = state.textCorrectRunning;
  ta.addEventListener('input', () => {
    state.textCorrectInput = ta.value;
    btn.disabled = state.textCorrectRunning || !ta.value.trim();
  });
  p.append(ta);

  // file upload
  const fileInp = el('input', 'file-input') as HTMLInputElement;
  fileInp.type = 'file';
  fileInp.accept = '.txt,.md,.csv,.log';
  fileInp.disabled = state.textCorrectRunning;
  fileInp.addEventListener('change', () => {
    const file = fileInp.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      state.textCorrectInput = (reader.result || '') as string;
      render();
    };
    reader.readAsText(file);
  });
  p.append(fileInp);

  p.append(row);

  // diff result
  if (state.textCorrect?.ok && state.textCorrect.diff) {
    p.append(textCorrectDiffView(state.textCorrect));
  } else if (state.textCorrect && !state.textCorrect.ok) {
    p.append(el('div', 'sys-error', escapeHtml(state.textCorrect.error || '纠错失败')));
  }

  return p;
}

function textCorrectDiffView(r: JsonMap): HTMLElement {
  const box = el('div', 'dict-result');
  const dom = r.domain ? ` · ${escapeHtml(r.domain)}` : r.inferred_domain ? ` · 推断领域: ${escapeHtml(r.inferred_domain)}` : '';
  const correctionCount = (r.applied_terms || []).length;
  const dictCount = (r.dict_matched_terms || []).length;
  const headStr = dictCount > 0
    ? `纠错完成${dom} · 纠正 ${correctionCount} 处 (${dictCount} 处匹配词库)`
    : `纠错完成${dom} · 纠正 ${correctionCount} 处`;
  box.append(el('div', 'res-head', headStr));

  // inline diff rendering
  const diffBox = el('div', 'tc-diff');
  const segments = (r.diff || []) as JsonMap[];
  for (const seg of segments) {
    const span = el('span', `tc-${seg.kind}`);
    if (seg.kind === 'equal') {
      span.textContent = seg.original || '';
    } else if (seg.kind === 'delete') {
      span.textContent = seg.original || '';
    } else if (seg.kind === 'insert') {
      span.textContent = seg.corrected || '';
    } else if (seg.kind === 'replace') {
      const del = el('span', 'tc-del');
      del.textContent = seg.original || '';
      const ins = el('span', 'tc-ins');
      ins.textContent = seg.corrected || '';
      span.append(del, ' → ', ins);
    }
    diffBox.append(span);
  }
  box.append(diffBox);

  // full corrected text preview
  const preview = el('details', 'tc-preview');
  const sum = el('summary', undefined, '查看完整纠正后文本');
  const body = el('div', 'tc-preview-body');
  body.textContent = r.corrected_text || '';
  preview.append(sum, body);
  box.append(preview);

  // commit section: terms that can be added to dict
  const replaceSegments = segments.filter((s: JsonMap) => s.kind === 'replace' || s.kind === 'insert');
  const termsToCommit: JsonMap[] = [];
  for (const s of replaceSegments) {
    const term = s.corrected || s.term || '';
    if (term && term.length >= 2 && term.length <= 8) {
      // avoid duplicates
      if (!termsToCommit.some((t) => t.term === term)) {
        termsToCommit.push({ term, original: s.original || '', kind: s.kind });
      }
    }
  }

  if (termsToCommit.length > 0) {
    const commitBox = el('div', 'tc-commit');
    commitBox.append(el('div', 'field-label', '以下纠正后的术语可导入领域词库：'));

    // select all toggle
    const saRow = el('div', 'tc-sa');
    const saCb = el('input') as HTMLInputElement;
    saCb.type = 'checkbox';
    saCb.checked = state.textCorrectSelectAll;
    saCb.addEventListener('change', () => {
      state.textCorrectSelectAll = saCb.checked;
      render();
    });
    saRow.append(saCb, el('span', undefined, '全选 / 取消'));
    commitBox.append(saRow);

    for (const item of termsToCommit) {
      const iRow = el('div', 'tc-commit-row');
      const cb = el('input') as HTMLInputElement;
      cb.type = 'checkbox';
      cb.checked = state.textCorrectSelectAll;
      iRow.append(cb, el('span', 'tc-orig', `「${escapeHtml(item.original)}」`), el('span', 'tc-arr', '→'), el('span', 'tc-term', escapeHtml(item.term)));
      commitBox.append(iRow);
    }

    const commitBtn = el('button', 'secondary full-width', '将选中术语导入词库') as HTMLButtonElement;
    commitBtn.addEventListener('click', () => {
      const checked: JsonMap[] = [];
      const cbs = commitBox.querySelectorAll<HTMLInputElement>('.tc-commit-row input[type=checkbox]');
      console.log('commit click: found', cbs.length, 'checkboxes, termsToCommit:', termsToCommit.length);
      cbs.forEach((cb, i) => { if (cb.checked && i < termsToCommit.length) checked.push(termsToCommit[i]); });
      console.log('checked count:', checked.length);
      doTextCorrectCommit(checked);
    });
    commitBox.append(commitBtn);
    box.append(commitBox);
  } else {
    box.append(el('div', 'muted-note', '未发现可导入的新术语。'));
  }

  return box;
}

async function doTextCorrect() {
  const text = state.textCorrectInput.trim();
  if (!text || state.textCorrectRunning) return;
  state.textCorrectRunning = true;
  state.textCorrect = null;
  state.textCorrectSelectAll = false;
  render();
  try {
    await postJson('/api/text/correct', { text, domain: null, top_k: 30 });
  } catch (e: any) {
    state.textCorrectRunning = false;
    state.textCorrect = { ok: false, error: String(e?.message || e) };
    render();
  }
}

async function doTextCorrectCommit(items: JsonMap[]) {
  if (!items.length) {
    alert('没有选中任何术语，请先勾选。');
    return;
  }
  const commitItems = items.map((item) => ({
    term: item.term,
    original: item.original || '',
  }));
  try {
    const result = await postJson<JsonMap>('/api/text/correct-commit', { items: commitItems });
    const dict = await fetchJson<JsonMap>('/api/dictionary-stats');
    state.dict = dict;
    state.textCorrectSelectAll = false;
    render();
    const nAdded = result?.result?.n_added ?? 0;
    const nSkipped = result?.result?.n_skipped ?? 0;
    alert(`导入完成：已添加 ${nAdded} 个，跳过 ${nSkipped} 个`);
  } catch (e: any) {
    alert('导入失败：' + String(e?.message || e));
  }
}
function docPanel(): HTMLElement {
  const p = el('div', 'panel');
  const head = el('h3');
  head.append(document.createTextNode('文档挖词'));
  if (state.proposalRunning) head.append(el('span', 'count', '分析中…'));
  p.append(head);
  p.append(el('div', 'muted-note', '上传 txt / PDF / Word(.docx) / 图片(jpg·png…，自动 OCR)，抽取候选领域词并判别，结果进入复核界面由你决定要不要入库。'));
  const inp = el('input', 'file-input') as HTMLInputElement;
  inp.type = 'file';
  inp.accept = '.txt,.md,.csv,.pdf,.docx,.png,.jpg,.jpeg,.bmp,.webp,.tif,.tiff';
  inp.disabled = state.proposalRunning;
  inp.addEventListener('change', () => { const f = inp.files?.[0]; if (f) doUpload(f); });
  p.append(inp);
  if (state.proposal && state.view !== 'review') {
    const b = el('button', 'secondary full-width', `查看上次复核（通过 ${state.proposal.n_accept ?? 0}）`) as HTMLButtonElement;
    b.addEventListener('click', () => { state.view = 'review'; render(); });
    p.append(b);
  }
  return p;
}

// ---- domain detail screen ----
function domainScreen(): HTMLElement {
  const wrap = el('div', 'screen');
  const card = el('div', 'screen-card');
  const hd = el('div', 'screen-head');
  const back = el('button', 'secondary', '← 返回') as HTMLButtonElement;
  back.addEventListener('click', backToChat);
  const title = el('div', 'screen-title');
  title.append(el('h2', undefined, escapeHtml(state.domainData?.domain || '领域词库')));
  if (state.domainData?.ok) title.append(el('span', 'count-pill', `${state.domainData.total} 词`));
  const search = el('input', 'search-input') as HTMLInputElement;
  search.type = 'text';
  search.placeholder = '搜索词 / 拼音 / 易混词';
  search.value = domainSearch;
  search.addEventListener('input', () => { domainSearch = search.value; renderDomainList(); });
  hd.append(back, title, el('div', 'spacer'));

  // TTS selection toggle
  const toggleBtn = el('button', 'secondary', state.domainSelectMode ? '退出选择' : '选择生成TTS') as HTMLButtonElement;
  toggleBtn.style.fontSize = '12px';
  toggleBtn.addEventListener('click', () => {
    state.domainSelectMode = !state.domainSelectMode;
    render();
  });
  hd.append(toggleBtn);
  hd.append(search);
  card.append(hd);
  const body = el('div', 'screen-body');

  // TTS selection toolbar
  if (state.domainSelectMode) {
    const toolbar = el('div', 'domain-tts-bar');
    const n = state.ttsSelection.size;
    const lbl = el('span', undefined, `已选 ${n} 个术语`);
    const saBtn = el('button', 'secondary', '全选当前页') as HTMLButtonElement;
    saBtn.style.fontSize = '11px'; saBtn.style.minHeight = '28px';
    saBtn.addEventListener('click', () => {
      const terms = ((state.domainData?.terms || []) as JsonMap[])
        .filter((t: JsonMap) => !domainSearch.trim() ||
          `${t.term} ${t.pinyin} ${(t.confusable_terms || []).join(' ')}`.toLowerCase().includes(domainSearch.trim().toLowerCase()))
        .map((t: JsonMap) => t.term as string);
      state.ttsSelection = new Set(terms);
      render();
    });
    const genBtn = el('button', undefined, '生成TTS') as HTMLButtonElement;
    genBtn.style.fontSize = '11px'; genBtn.style.minHeight = '28px';
    genBtn.disabled = n === 0 || state.ttsRunning;
    genBtn.addEventListener('click', () => {
      const terms = Array.from(state.ttsSelection);
      doTtsGenerateSelected(terms);
    });
    toolbar.append(lbl, saBtn, genBtn);
    body.append(toolbar);
  }

  const grid = el('div', 'term-grid');
  grid.id = 'domain-grid';
  body.append(grid);
  card.append(body);
  wrap.append(card);
  setTimeout(renderDomainList, 0);
  return wrap;
}

function renderDomainList() {
  const grid = document.getElementById('domain-grid');
  if (!grid) return;
  grid.innerHTML = '';
  if (state.domainLoading) { grid.append(el('div', 'muted-note', '加载中…')); return; }
  if (!state.domainData?.ok) { grid.append(el('div', 'sys-error', state.domainData?.error || '加载失败')); return; }
  const q = domainSearch.trim().toLowerCase();
  const rows = ((state.domainData.terms || []) as JsonMap[]).filter((t) =>
    !q || `${t.term} ${t.pinyin} ${(t.confusable_terms || []).join(' ')}`.toLowerCase().includes(q));
  const count = el('div', 'grid-count', `${rows.length} 个词`);
  grid.append(count);
  const inner = el('div', 'term-cards');
  if (!rows.length) inner.append(el('div', 'muted-note', '无匹配'));
  else for (const t of rows) inner.append(termCard(t));
  grid.append(inner);
}

function termCard(t: JsonMap): HTMLElement {
  const c = el('div', 'term-card');
  if (state.domainSelectMode) c.classList.add('selectable');

  const top = el('div', 'term-top');

  if (state.domainSelectMode) {
    const cb = el('input') as HTMLInputElement;
    cb.type = 'checkbox';
    cb.checked = state.ttsSelection.has(t.term);
    cb.addEventListener('change', () => {
      if (cb.checked) state.ttsSelection.add(t.term);
      else state.ttsSelection.delete(t.term);
      render();
    });
    top.append(cb);
  }

  top.append(el('span', 'term-name', escapeHtml(t.term)));
  if (t.priority) top.append(el('span', `pill ${t.priority === 'high' ? 'pill-hi' : ''}`, t.priority));
  c.append(top);
  if (t.pinyin) c.append(el('div', 'term-py', escapeHtml(t.pinyin)));
  const cf = (t.confusable_terms || []) as string[];
  if (cf.length) {
    const w = el('div', 'term-cf');
    cf.slice(0, 6).forEach((x) => w.append(el('span', 'cf', escapeHtml(x))));
    c.append(w);
  }
  return c;
}

// ---- document review screen ----
function reviewScreen(): HTMLElement {
  const wrap = el('div', 'screen');
  const card = el('div', 'screen-card');
  const hd = el('div', 'screen-head');
  const back = el('button', 'secondary', '← 返回') as HTMLButtonElement;
  back.addEventListener('click', backToChat);
  const title = el('div', 'screen-title');
  title.append(el('h2', undefined, '文档挖词复核'));
  const p = state.proposal;
  if (p?.ok) {
    const nNew = p.n_new_domain ? ` · 新领域 ${p.n_new_domain}` : '';
    title.append(el('span', 'count-pill', `${p.filename || ''} · 通过 ${p.n_accept ?? 0} / 拒绝 ${p.n_reject ?? 0} / 已有 ${p.n_dup ?? 0}${nNew}`));
  }
  hd.append(back, title, el('div', 'spacer'));
  card.append(hd);

  const body = el('div', 'screen-body');
  if (state.proposalRunning) {
    body.append(el('div', 'muted-note', '正在抽词 + 判别（DeepSeek 并发），请稍候…'));
  } else if (!p?.ok) {
    body.append(el('div', 'sys-error', p?.error || '无结果，请先上传文档'));
  } else {
    body.append(reviewControls());
    const cands = (p.candidates || []) as JsonMap[];
    if (!cands.length && !state.manual.length) body.append(emptyReviewNote(p));
    const list = el('div', 'review-list');
    for (const m of state.manual) list.append(manualRow(m));
    for (const c of cands) list.append(reviewRow(c));
    body.append(list);
  }
  card.append(body);
  wrap.append(card);
  return wrap;
}

function reviewControls(): HTMLElement {
  const box = el('div', 'review-controls');
  const left = el('div', 'rc-left');
  const mt = el('input', 'mini-input') as HTMLInputElement;
  mt.type = 'text'; mt.placeholder = '手动补一个词'; mt.value = manualTerm;
  mt.addEventListener('input', () => { manualTerm = mt.value; });
  // domain: pick an existing one OR type a new one (datalist = 10 known + any new
  // domains surfaced in the current proposal)
  const sel = el('input', 'dom-select') as HTMLInputElement;
  sel.setAttribute('list', 'dom-options');
  sel.placeholder = '领域（可新建）';
  sel.value = manualDomain;
  sel.addEventListener('input', () => { manualDomain = sel.value; });
  const dl = document.createElement('datalist');
  dl.id = 'dom-options';
  const known = new Set<string>([...DOMAINS, ...GB_SECTIONS]);
  for (const c of (state.proposal?.candidates || []) as JsonMap[]) if (c.domain) known.add(c.domain);
  for (const d of known) { const o = document.createElement('option'); o.value = d; dl.append(o); }
  const addb = el('button', 'secondary', '加入') as HTMLButtonElement;
  addb.addEventListener('click', addManual);
  left.append(mt, sel, dl, addb);

  const n = selectedItems().length;
  const commit = el('button', undefined, `确认入库 ${n} 个`) as HTMLButtonElement;
  commit.disabled = n === 0;
  commit.addEventListener('click', doCommit);

  box.append(left, commit);
  if (state.commitResult) {
    box.append(el('div', 'res-head', `已入库 ${state.commitResult.n_added} 个 · 跳过 ${state.commitResult.n_skipped} · 词库 ${state.commitResult.dict_size}`));
  }
  return box;
}

function reviewRow(c: JsonMap): HTMLElement {
  const r = el('div', 'review-row');
  const disabled = c.status === 'duplicate' || c.status === 'error';
  const cb = el('input') as HTMLInputElement;
  cb.type = 'checkbox';
  cb.checked = state.selection.has(c.term);
  cb.disabled = disabled;
  cb.addEventListener('change', () => {
    if (cb.checked) state.selection.add(c.term); else state.selection.delete(c.term);
    render();
  });
  r.append(cb);
  const main = el('div', 'rr-main');
  const top = el('div', 'rr-top');
  top.append(el('span', 'rr-term', escapeHtml(c.term)));
  top.append(el('span', `st st-${c.status}`, statusLabel(c.status)));
  if (c.domain) top.append(el('span', 'rr-dom', escapeHtml(c.domain)));
  if (c.is_new_domain) top.append(el('span', 'st st-new', '新领域'));
  if (c.final_score != null) top.append(el('span', 'rr-score', `final ${c.final_score}`));
  else if (c.confusability != null) top.append(el('span', 'rr-score', `confus ${c.confusability}`));
  main.append(top);
  if (c.reason) main.append(el('div', 'rr-reason', escapeHtml(c.reason)));
  const cf = (c.confusable_terms || []) as string[];
  if (cf.length) {
    const w = el('div', 'term-cf');
    cf.slice(0, 6).forEach((x) => w.append(el('span', 'cf', escapeHtml(x))));
    main.append(w);
  }
  r.append(main);
  return r;
}

function manualRow(m: JsonMap): HTMLElement {
  const r = el('div', 'review-row manual');
  const cb = el('input') as HTMLInputElement;
  cb.type = 'checkbox'; cb.checked = true; cb.disabled = true;
  r.append(cb);
  const main = el('div', 'rr-main');
  const top = el('div', 'rr-top');
  top.append(el('span', 'rr-term', escapeHtml(m.term)));
  top.append(el('span', 'st st-manual', '手动'));
  top.append(el('span', 'rr-dom', escapeHtml(m.domain)));
  const rm = el('button', 'ghost-x', '✕') as HTMLButtonElement;
  rm.addEventListener('click', () => { state.manual = state.manual.filter((x) => x.term !== m.term); render(); });
  top.append(rm);
  main.append(top);
  r.append(main);
  return r;
}

function emptyReviewNote(p: JsonMap): HTMLElement {
  const box = el('div', 'empty-review');
  box.append(el('div', 'er-title', '没有可复核的候选词'));
  const chars = p.text_chars || 0;
  const msg = chars === 0
    ? '未从文件中读到文字。如果是扫描型 PDF / 纯图片 PDF，请把页面导出为图片（jpg·png）再上传，走 OCR 识别。'
    : `已读取约 ${chars} 字，但没抽到「可能被 ASR 识别错」的专业词（普通常用词不会入库）。若你确认其中有该入库的词，可用上方「手动补一个词」直接添加，并填写它所属的领域（可新建）。`;
  box.append(el('div', 'er-msg', msg));
  return box;
}

function statusLabel(s: string): string {
  return ({ accept: '判别通过', reject: '判别拒绝', duplicate: '词库已有', error: '出错', manual: '手动' } as Record<string, string>)[s] || s;
}

function selectedItems(): JsonMap[] {
  const items: JsonMap[] = [];
  for (const c of (state.proposal?.candidates || []) as JsonMap[]) {
    if (c.status === 'duplicate' || c.status === 'error') continue;
    if (state.selection.has(c.term)) {
      items.push({
        term: c.term, domain: c.domain, subdomain: c.subdomain,
        confusable_terms: c.confusable_terms, confusability: c.confusability,
        final_score: c.final_score, source: 'doc_review',
      });
    }
  }
  items.push(...state.manual);
  return items;
}

// ---- actions ----
let pendingText = '';

async function openDomain(name: string) {
  state.view = 'domain'; state.domainData = null; state.domainLoading = true; domainSearch = '';
  render();
  try {
    state.domainData = await fetchJson(`/api/dictionary/terms?domain=${encodeURIComponent(name)}&limit=2000`);
  } catch (e: any) {
    state.domainData = { ok: false, error: String(e?.message || e) };
  }
  state.domainLoading = false; render();
}

function backToChat() { state.view = 'chat'; render(); }

async function doUpload(file: File) {
  state.proposalRunning = true; state.view = 'review'; state.commitResult = null; render();
  const fd = new FormData();
  fd.append('file', file);
  try {
    await postForm('/api/dictionary/extract', fd);
  } catch (e: any) {
    state.proposalRunning = false; render(); alert(String(e?.message || e));
  }
}

function addManual() {
  const t = manualTerm.trim();
  if (!t) return;
  if (!state.manual.some((m) => m.term === t)) state.manual.push({ term: t, domain: manualDomain, source: 'manual_review' });
  manualTerm = ''; render();
}

async function doCommit() {
  const items = selectedItems();
  if (!items.length) return;
  try {
    const r = await postJson('/api/dictionary/commit', { items });
    state.commitResult = r.result;
    state.manual = [];
    state.selection = new Set();
    if (r.bootstrap?.dictionaryStats) state.dict = r.bootstrap.dictionaryStats;
    render();
  } catch (e: any) {
    alert(String(e?.message || e));
  }
}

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
  if (!confirm(`将对全部 10 个领域进行自动扩充：先超量生成候选，再优先保留更像 ASR 易错词的词，最后判别入库。每领域目标 ${perDomain} 个，可能耗时 1-2 分钟。继续？`)) return;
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
    state.proposal = b.proposal || null;
    state.proposalRunning = !!b.runtime?.proposalRunning;
    state.textCorrect = b.runtime?.textCorrectResult || null;
    state.textCorrectRunning = !!b.runtime?.textCorrectRunning;
    state.tts = b.runtime?.ttsResult || null;
    state.ttsRunning = !!b.runtime?.ttsRunning;
    state.ttsVoices = b.runtime?.ttsVoices || [];
  } catch (e) {
    state.dict = { ok: false, error: '后端未连接' };
  }
  render();
}

function connectSSE() {
  const es = new EventSource(apiUrl('/api/events'));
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
        state.textCorrect = b.runtime?.textCorrectResult || state.textCorrect;
        state.textCorrectRunning = !!b.runtime?.textCorrectRunning;
        state.tts = b.runtime?.ttsResult || state.tts;
        state.ttsRunning = !!b.runtime?.ttsRunning;
        state.ttsVoices = b.runtime?.ttsVoices || state.ttsVoices;
        render();
        return;
      }
      if (msg.type === 'live') { state.running = !!msg.data?.running; void refresh(); return; }
      if (msg.type === 'dictionary') { state.dictRunning = !!msg.data?.running; render(); return; }
      if (msg.type === 'dictionary_result') { state.dictResult = msg.data?.result || state.dictResult; state.dictRunning = false; void refresh(); return; }
      if (msg.type === 'tts_generate') { state.ttsRunning = !!msg.data?.running; render(); return; }
      if (msg.type === 'tts_ready') {
        state.tts = msg.data?.result || null;
        state.ttsRunning = false;
        render();
        return;
      }
      if (msg.type === 'text_correct') { state.textCorrectRunning = !!msg.data?.running; render(); return; }
      if (msg.type === 'text_correct_ready') {
        state.textCorrect = msg.data?.result || null;
        state.textCorrectRunning = false;
        state.textCorrectSelectAll = true;
        render();
        return;
      }
      if (msg.type === 'proposal') { state.proposalRunning = !!msg.data?.running; render(); return; }
      if (msg.type === 'proposal_ready') {
        const p = msg.data?.proposal;
        state.proposal = p || state.proposal;
        state.proposalRunning = false;
        // auto-select judge-accepted terms, but NOT new-domain ones — adding a new
        // domain is the user's explicit call, so leave those unchecked by default.
        state.selection = new Set(((p?.candidates || []) as JsonMap[]).filter((c) => c.status === 'accept' && !c.is_new_domain).map((c) => c.term));
        state.view = 'review';
        render();
        return;
      }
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

function attachSplitDrag(divider: HTMLElement) {
  divider.addEventListener('mousedown', (event) => {
    event.preventDefault();
    const onMove = (moveEvent: MouseEvent) => {
      const ratio = moveEvent.clientX / window.innerWidth;
      state.splitRatio = Math.max(MIN_SPLIT_RATIO, Math.min(MAX_SPLIT_RATIO, Number(ratio.toFixed(3))));
      localStorage.setItem('asr-agent-split-ratio', String(state.splitRatio));
      const layoutNode = document.querySelector<HTMLElement>('.layout');
      if (layoutNode) layoutNode.style.setProperty('--left-pane-ratio', String(state.splitRatio));
    };
    const onUp = () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
      render();
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  });
}

bootstrap();
connectSSE();
