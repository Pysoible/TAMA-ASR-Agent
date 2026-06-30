import fs from "node:fs/promises";
import path from "node:path";

import {
  createSlideContext,
  ensureArtifactToolWorkspace,
  importArtifactTool,
  saveBlobToFile,
} from "/Users/panyibo/.codex/plugins/cache/openai-primary-runtime/presentations/26.521.10419/skills/presentations/scripts/artifact_tool_utils.mjs";

const workspace = "/Users/panyibo/Documents/说话人大模型/outputs/019e5d30-ad89-7322-acbe-874134d8c7cc/presentations/asr-domain-correction-pipeline";
const starterPptxPath = path.join(workspace, "template-starter.pptx");
const outputDir = path.join(workspace, "output");
const finalPptxPath = path.join(outputDir, "asr-domain-correction-pipeline.pptx");
const previewDir = path.join(workspace, "preview", "final");
const layoutDir = path.join(workspace, "layout", "final");
const mediaDir = path.join(workspace, "template-inspect", "assets", "ppt", "media");
const coverImagePath = path.join(mediaDir, "image2.png");
const wideLogoPath = path.join(mediaDir, "image1.png");
const smallLogoPath = path.join(mediaDir, "image6.png");

const W = 1280;
const H = 720;
const RED = "#C7000B";
const RED_DARK = "#9F0001";
const TEXT = "#1D1D1A";
const MID = "#666666";
const LIGHT = "#DDDDDD";
const BG = "#FFFFFF";
const SOFT = "#F6F6F6";
const ORANGE = "#F4A100";

await ensureArtifactToolWorkspace(workspace);
const artifact = await importArtifactTool(workspace);
const { FileBlob, PresentationFile } = artifact;
const presentation = await PresentationFile.importPptx(await FileBlob.load(starterPptxPath));
const ctx = createSlideContext(artifact, {
  slideSize: { width: W, height: H },
  workspaceDir: workspace,
  titleFont: "Microsoft YaHei",
  bodyFont: "Microsoft YaHei",
});

function slide(index) {
  return presentation.slides.getItem(index);
}

function setFrame(el, left, top, width, height) {
  if (!el?.position) return;
  if (typeof el.position.set === "function") {
    el.position.set({ left, top, width, height });
    return;
  }
  el.position.left = left;
  el.position.top = top;
  el.position.width = width;
  el.position.height = height;
}

function getElement(slideObj, id) {
  return slideObj.elements?.getById?.(String(id)) || slideObj.shapes?.getById?.(String(id));
}

function setText(el, text, opts = {}) {
  if (!el) return undefined;
  el.text = text;
  el.text.fontSize = opts.fontSize ?? 24;
  el.text.typeface = opts.typeface ?? "Microsoft YaHei";
  el.text.color = opts.color ?? TEXT;
  el.text.bold = Boolean(opts.bold);
  el.text.alignment = opts.align ?? "left";
  el.text.verticalAlignment = opts.valign ?? "top";
  el.text.insets = opts.insets ?? { left: 0, right: 0, top: 0, bottom: 0 };
  if (opts.lineSpacing) el.text.lineSpacing = opts.lineSpacing;
  if (opts.frame) setFrame(el, opts.frame.left, opts.frame.top, opts.frame.width, opts.frame.height);
  return el;
}

function addText(slideObj, text, left, top, width, height, opts = {}) {
  return ctx.addText(slideObj, {
    text,
    left,
    top,
    width,
    height,
    fontSize: opts.fontSize ?? 22,
    typeface: opts.typeface ?? "Microsoft YaHei",
    color: opts.color ?? TEXT,
    bold: opts.bold ?? false,
    align: opts.align ?? "left",
    valign: opts.valign ?? "top",
    fill: opts.fill ?? "#00000000",
    line: opts.line ?? { style: "solid", fill: "#00000000", width: 0 },
    insets: opts.insets ?? { left: 0, right: 0, top: 0, bottom: 0 },
    name: opts.name,
  });
}

function addLine(slideObj, left, top, width, height = 2, color = RED) {
  return ctx.addShape(slideObj, {
    left,
    top,
    width,
    height,
    geometry: "rect",
    fill: color,
    line: { style: "solid", fill: "#00000000", width: 0 },
  });
}

function addOutline(slideObj, left, top, width, height, color = LIGHT, strokeWidth = 1.2) {
  return ctx.addShape(slideObj, {
    left,
    top,
    width,
    height,
    geometry: "rect",
    fill: "#00000000",
    line: { style: "solid", fill: color, width: strokeWidth },
  });
}

function addTinyAccent(slideObj, left, top, width = 54) {
  addLine(slideObj, left, top, width, 4, RED);
}

async function addImage(slideObj, imagePath, left, top, width, height, opts = {}) {
  const image = await ctx.addImage(slideObj, {
    path: imagePath,
    left,
    top,
    width,
    height,
    fit: opts.fit ?? "contain",
    alt: opts.alt ?? "",
    name: opts.name,
  });
  if (opts.sendToBack && typeof image.sendToBack === "function") image.sendToBack();
  return image;
}

async function addSmallLogo(slideObj) {
  await addImage(slideObj, smallLogoPath, 1070.45, 663.5, 133.24, 28.47, {
    alt: "Huawei logo",
  });
}

function addTitle(slideObj, title, kicker) {
  const titleShape = getElement(slideObj, "2") || getElement(slideObj, "5") || slideObj.shapes.items[0];
  if (titleShape) {
    setText(titleShape, title, {
      fontSize: 42,
      bold: false,
      frame: { left: 76, top: 49, width: 1128, height: 88 },
    });
  } else {
    addText(slideObj, title, 76, 49, 1128, 88, { fontSize: 42 });
  }
  if (kicker) addText(slideObj, kicker, 80, 126, 990, 32, { fontSize: 17, color: MID });
}

function addMetric(slideObj, value, label, left, top, width, color = RED) {
  addText(slideObj, value, left, top, width, 48, {
    fontSize: 40,
    bold: true,
    color,
    align: "center",
  });
  addText(slideObj, label, left, top + 55, width, 48, {
    fontSize: 17,
    color: TEXT,
    align: "center",
  });
  addLine(slideObj, left + width * 0.18, top + 108, width * 0.64, 3, color);
}

function addStep(slideObj, n, title, body, left, top, width, height) {
  addOutline(slideObj, left, top, width, height, "#CFCFCF", 1.1);
  addLine(slideObj, left, top, width, 5, n % 2 ? RED : RED_DARK);
  addText(slideObj, String(n).padStart(2, "0"), left + 14, top + 16, 46, 28, {
    fontSize: 20,
    bold: true,
    color: RED,
  });
  addText(slideObj, title, left + 58, top + 14, width - 70, 30, {
    fontSize: 20,
    bold: true,
    color: TEXT,
  });
  addText(slideObj, body, left + 18, top + 54, width - 36, height - 68, {
    fontSize: 15.5,
    color: MID,
    lineSpacing: 1.08,
  });
}

function addExampleCard(slideObj, label, title, body, left, top, width, height, accent = RED) {
  addOutline(slideObj, left, top, width, height, "#CFCFCF", 1.1);
  addLine(slideObj, left, top, width, 4, accent);
  addText(slideObj, label, left + 12, top + 12, 70, 22, {
    fontSize: 14,
    bold: true,
    color: accent,
  });
  addText(slideObj, title, left + 82, top + 10, width - 94, 26, {
    fontSize: 17,
    bold: true,
    color: TEXT,
  });
  addText(slideObj, body, left + 14, top + 42, width - 28, height - 50, {
    fontSize: 13.4,
    color: MID,
    lineSpacing: 1.06,
  });
}

function addConnector(slideObj, x1, y, w) {
  addLine(slideObj, x1, y, w, 2, "#B5B5B5");
  addLine(slideObj, x1 + w - 10, y - 4, 10, 2, "#B5B5B5");
  addLine(slideObj, x1 + w - 10, y + 4, 10, 2, "#B5B5B5");
}

function deleteElement(slideObj, id) {
  const el = slideObj.elements?.getById?.(String(id));
  if (el?.delete) {
    el.delete();
    return;
  }
  slideObj.elements?.deleteById?.(String(id));
  slideObj.shapes?.deleteById?.(String(id));
  slideObj.tables?.deleteById?.(String(id));
  slideObj.charts?.deleteById?.(String(id));
}

function clearDemoObjects(slideObj) {
  for (const collection of [slideObj.tables, slideObj.charts]) {
    for (const item of [...(collection?.items || [])]) {
      if (item?.delete) item.delete();
      else collection?.deleteById?.(String(item.id));
    }
  }
  deleteElement(slideObj, "8");
}

function addTable(slideObj, left, top, widths, rowHeight, rows, opts = {}) {
  const totalWidth = widths.reduce((a, b) => a + b, 0);
  const totalHeight = rows.length * rowHeight;
  addOutline(slideObj, left, top, totalWidth, totalHeight, "#CFCFCF", 1);
  let x = left;
  for (let c = 1; c < widths.length; c += 1) {
    x += widths[c - 1];
    addLine(slideObj, x, top, 1, totalHeight, "#CFCFCF");
  }
  for (let r = 1; r < rows.length; r += 1) {
    addLine(slideObj, left, top + r * rowHeight, totalWidth, 1, "#CFCFCF");
  }
  rows.forEach((row, r) => {
    let cellLeft = left;
    row.forEach((cell, c) => {
      const header = r === 0;
      addText(slideObj, cell, cellLeft + 10, top + r * rowHeight + 11, widths[c] - 20, rowHeight - 14, {
        fontSize: header ? (opts.headerSize ?? 15) : (opts.bodySize ?? 14),
        bold: header,
        color: header ? TEXT : MID,
        align: opts.align?.[c] || "left",
      });
      cellLeft += widths[c];
    });
  });
}

// Slide 1: cover
{
  const s = slide(0);
  await addImage(s, coverImagePath, 0, 0, 1280.5, 588.16, {
    fit: "cover",
    alt: "Cover background from source template",
    sendToBack: true,
  });
  await addImage(s, wideLogoPath, 966.58, 627.42, 237.1, 50.66, {
    alt: "Huawei logo",
  });
  setText(getElement(s, "3"), "ASR 领域词/实体纠错 Pipeline", {
    fontSize: 42,
    bold: false,
    frame: { left: 94, top: 95, width: 720, height: 82 },
  });
  setText(getElement(s, "6"), "方向：Qwen3-Omni ASR 后处理\n目标：领域词召回提升 + 低误改\n日期：2026-06-03", {
    fontSize: 18,
    color: TEXT,
    frame: { left: 98, top: 205, width: 710, height: 80 },
  });
  setText(getElement(s, "4"), "Internal Discussion", {
    fontSize: 13,
    color: MID,
    frame: { left: 100, top: 658, width: 280, height: 16 },
  });
  const coverTitle = addText(s, "ASR 领域词/实体纠错 Pipeline", 94, 94, 720, 64, {
    fontSize: 40,
    bold: true,
    color: TEXT,
  });
  const coverMeta = addText(s, "Qwen3-Omni ASR 后处理方案\n领域词召回提升 + 低误改\n2026-06-03", 98, 188, 620, 82, {
    fontSize: 18,
    color: TEXT,
    lineSpacing: 1.12,
  });
  addLine(s, 96, 171, 76, 4, RED);
  coverTitle.bringToFront?.();
  coverMeta.bringToFront?.();
}

// Slide 2: why
{
  const s = slide(1);
  const body = getElement(s, "2");
  setText(body, "为什么需要领域词纠错", {
    fontSize: 40,
    bold: false,
    frame: { left: 108, top: 72, width: 760, height: 70 },
  });
  addText(s, "ASR 的通用准确率不等于领域词可用", 108, 180, 770, 42, {
    fontSize: 29,
    bold: true,
  });
  const points = [
    ["领域词高价值", "政府机构、房产、建筑、路建、建材、制造、能源、重工业、商贸、金融等场景中，错一个词会改变业务语义。"],
    ["错误集中可纠", "实体/术语通常有可枚举候选、固定上下文、读音相近混淆，可以用词库和上下文约束来修正。"],
    ["闭环能自增长", "纠错日志反哺词库、confusable_terms 和训练样本，形成数据增强与线上干预双闭环。"]
  ];
  points.forEach((item, i) => {
    const y = 260 + i * 102;
    addLine(s, 108, y + 8, 36, 4, i === 1 ? RED_DARK : RED);
    addText(s, item[0], 160, y, 220, 32, { fontSize: 23, bold: true });
    addText(s, item[1], 360, y + 2, 720, 54, { fontSize: 18, color: MID });
  });
  addText(s, "核心判断：先做 conservative correction，宁可少改，也不能误改。", 108, 596, 960, 30, {
    fontSize: 18,
    color: RED,
    bold: true,
  });
}

// Slide 3: data assets
{
  const s = slide(2);
  clearDemoObjects(s);
  await addSmallLogo(s);
  addTitle(s, "Benchmark 与现有数据资产", "先用可下载、可复现的实体 ASR benchmark 建立离线评估，再接入真实业务 ASR 输出。");
  addMetric(s, "15,498", "ContextASR-Speech Mandarin 语音记录", 78, 186, 245);
  addMetric(s, "97,703", "实体 mention", 344, 186, 245, RED_DARK);
  addMetric(s, "63,865", "唯一实体", 610, 186, 245);
  addMetric(s, "197.6h", "音频时长元数据", 876, 186, 245, ORANGE);
  addText(s, "当前项目已有样本", 78, 354, 360, 30, { fontSize: 22, bold: true });
  addTable(s, 78, 398, [260, 210, 500], 47, [
    ["资产", "规模", "用途"],
    ["contextasr_mandarin_speech_manifest.jsonl", "15,498 条", "离线跑 Qwen3-Omni，产出 asr_outputs.jsonl"],
    ["domain_term_error_samples.clean.json", "507 条", "作为人工校验过的领域词错误样本"],
    ["high_frequency_confusable_terms.json", "高频领域词", "候选召回、混淆词约束、RAG 上下文"],
    ["domain_subdomain_taxonomy.csv", "2 层分类", "按行业域做索引和评估切片"]
  ], { bodySize: 13.4 });
  addText(s, "原则：benchmark 负责可复现评估，业务日志负责扩展真实错误分布。", 78, 624, 900, 26, {
    fontSize: 16,
    color: MID,
  });
}

// Slide 4: pipeline
{
  const s = slide(3);
  await addSmallLogo(s);
  addTitle(s, "端到端 Pipeline", "把领域词纠错拆成可观测的 6 个环节，每个环节都能单独评估和回滚。");
  setText(getElement(s, "3"), "输入是音频与领域上下文，输出是 corrected_text、命中证据、置信度和可审计日志。", {
    fontSize: 18,
    color: MID,
    frame: { left: 78, top: 126, width: 1000, height: 34 },
  });
  const boxes = [
    ["数据集/业务音频", "ContextASR + 业务 ASR 日志\n保留 domain/subdomain/context"],
    ["Qwen3-Omni ASR", "原始 asr_text\n保留时间戳/分段/置信度"],
    ["错误挖掘", "实体对齐\nwrong_span 精准截取"],
    ["候选召回", "词库 + 拼音/音近\nRAG 检索上下文"],
    ["受约束纠错", "规则优先\nLLM 只在高置信候选内选择"],
    ["评估反馈", "实体召回/误改率/CER\n回写 confusable_terms"]
  ];
  boxes.forEach((b, i) => {
    const x = 78 + i * 188;
    addStep(s, i + 1, b[0], b[1], x, 220, 164, 178);
    if (i < boxes.length - 1) addConnector(s, x + 166, 309, 20);
  });
  addText(s, "贯穿样例：一条音频如何变成可纠错样本", 78, 448, 620, 28, {
    fontSize: 21,
    bold: true,
    color: RED,
  });
  addExampleCard(
    s,
    "01",
    "Reference / Entity",
    "reference: 我取个三相异步电动机的检测报告\nentity: 三相异步电动机\n领域词命中: 检测报告",
    78,
    492,
    268,
    118,
  );
  addExampleCard(
    s,
    "02",
    "Qwen3-Omni asr_text",
    "asr_text: 我取个三相异步电动机的检测抱告\n判断: 目标词“检测报告”没有出现在 ASR 中",
    368,
    492,
    268,
    118,
    RED_DARK,
  );
  addExampleCard(
    s,
    "03",
    "词库召回候选",
    "candidate: 检测报告\nconfusable_terms: 检测抱告 / 检测保告\ndomain: 建材 > 专业技术服务业",
    658,
    492,
    268,
    118,
  );
  addExampleCard(
    s,
    "04",
    "输出纠错结果",
    "wrong_span: 检测抱告\ntarget_term: 检测报告\ncorrected_text: ...检测报告",
    948,
    492,
    204,
    118,
    ORANGE,
  );
  addText(s, "这页要传达的重点：不是看到词库就改，而是先证明 reference/entity 中有目标词，再证明 ASR 把它识别错了。", 78, 636, 1040, 24, {
    fontSize: 15.5,
    color: MID,
  });
}

// Slide 5: correction engine
{
  const s = slide(4);
  await addSmallLogo(s);
  addTitle(s, "纠错引擎：三层保守决策", "先便宜、确定地改；再用检索扩候选；最后才让 LLM 做受约束判断。");
  setText(getElement(s, "3"), "每一次改写都必须同时满足：候选存在、上下文支持、置信度过线、不会扩大编辑范围。", {
    fontSize: 18,
    color: MID,
    frame: { left: 78, top: 126, width: 1030, height: 34 },
  });
  addStep(s, 1, "规则层", "精确词表、alias、confusable_terms、拼音相近。\n适合：自然资源/孜然资缘、现房/线房。", 96, 218, 310, 172);
  addStep(s, 2, "检索层", "按 domain/subdomain 检索候选词与上下文片段。\n候选排序：音近 + 语义 + 业务上下文。", 486, 218, 310, 172);
  addStep(s, 3, "LLM 判别层", "只在候选集合中选择，不能自由改写。\n输出：target_term、wrong_span、理由、置信度。", 876, 218, 310, 172);
  addConnector(s, 407, 304, 70);
  addConnector(s, 797, 304, 70);
  addText(s, "两个必须讲清楚的纠错例子", 96, 442, 430, 28, { fontSize: 23, bold: true, color: RED });
  addExampleCard(
    s,
    "A",
    "span gate：边界要切准",
    "reference/entity: 现房\nasr_text: 线房全搜罗\n错误切法: wrong_span = 线房全搜罗\n正确切法: wrong_span = 线房, target_term = 现房\n理由: 只替换和目标词音近、长度接近的最短片段。",
    96,
    486,
    520,
    136,
  );
  addExampleCard(
    s,
    "B",
    "domain gate：候选要来自当前领域",
    "asr_text: 孜然资源管理部门\n召回候选: 自然资源\n领域证据: 公共事业与政府机构 > 自然资源管理\n上下文证据: “管理部门”支持机构/政务语义\n输出: corrected_text = 自然资源管理部门。",
    666,
    486,
    520,
    136,
    RED_DARK,
  );
}

// Slide 6: lexicon and RAG
{
  const s = slide(5);
  await addSmallLogo(s);
  addTitle(s, "词库/RAG：从分类到候选召回", "词库不是纯词表，而是带行业层级、混淆词、证据和审核状态的纠错索引。");
  setText(getElement(s, "3"), "Domain/subdomain 以国民经济行业分类为参考，再按 ASR 业务高频词组织。", {
    fontSize: 18,
    color: MID,
    frame: { left: 78, top: 126, width: 1030, height: 34 },
  });
  addText(s, "10 个重点 Domain", 90, 200, 260, 30, { fontSize: 22, bold: true, color: RED });
  const domains = [
    "公共事业与政府机构", "房产", "建筑", "路建", "建材",
    "制造行业", "能源", "资源与重工业", "商贸与零售行业", "金融行业"
  ];
  domains.forEach((d, i) => {
    const x = 92 + (i % 2) * 275;
    const y = 250 + Math.floor(i / 2) * 50;
    addLine(s, x, y + 10, 24, 3, i % 2 ? RED_DARK : RED);
    addText(s, d, x + 36, y, 230, 26, { fontSize: 17, color: TEXT });
  });
  addText(s, "Term entry schema", 660, 200, 360, 30, { fontSize: 22, bold: true, color: RED });
  addOutline(s, 660, 245, 450, 232, "#CFCFCF", 1);
  addText(s, "{\n  \"term\": \"自然资源\",\n  \"domain\": \"公共事业与政府机构\",\n  \"subdomain\": \"自然资源管理\",\n  \"aliases\": [\"自然资规\"],\n  \"confusable_terms\": [\"孜然资缘\"],\n  \"frequency\": \"high\",\n  \"review_status\": \"reviewed\"\n}", 682, 264, 410, 196, {
    fontSize: 16,
    typeface: "Arial",
    color: TEXT,
  });
  addText(s, "检索时的排序特征", 660, 512, 280, 28, { fontSize: 21, bold: true });
  addTable(s, 660, 552, [156, 250], 36, [
    ["特征", "作用"],
    ["音近/拼音", "找 ASR 混淆候选"],
    ["领域层级", "减少跨领域误改"],
    ["上下文窗口", "验证候选是否被句义支持"]
  ], { bodySize: 13.5 });
}

// Slide 7: evaluation
{
  const s = slide(6);
  clearDemoObjects(s);
  await addSmallLogo(s);
  addTitle(s, "评估与上线门槛", "目标不是让文本更像词库，而是在实体召回提升的同时控制误改。");
  addMetric(s, "Recall", "目标实体是否被恢复", 86, 186, 190);
  addMetric(s, "FCR", "False Correction Rate", 308, 186, 190, RED_DARK);
  addMetric(s, "CER/WER", "整体文本是否受损", 530, 186, 190);
  addMetric(s, "P95", "后处理延迟", 752, 186, 190, ORANGE);
  addMetric(s, "Slice", "按 domain/subdomain 切片", 974, 186, 190, RED_DARK);
  addTable(s, 92, 392, [190, 280, 270, 300], 44, [
    ["评估集", "怎么构建", "主要指标", "上线判断"],
    ["ContextASR Mandarin", "跑 Qwen3-Omni 得到 ASR 输出", "Entity Recall / FCR", "先证明实体 benchmark 有收益"],
    ["clean error samples", "人工清洗领域词错误样本", "wrong_span 准确率 / term recovery", "过滤掉低质量样本"],
    ["业务 shadow traffic", "线上只记录不改写", "误改率 / 延迟 / 命中分布", "低风险 domain 逐步放量"],
    ["人工复核池", "低置信和新增混淆词进入 review", "accept rate / reject reason", "反哺词库和规则"]
  ], { bodySize: 13.4 });
  addText(s, "错误样本示例：target_term=检测报告, wrong_span=检测抱告, asr_text=...检测抱告, reference_text=...检测报告, domain=建材。", 92, 624, 1030, 28, {
    fontSize: 15.8,
    color: RED,
    bold: true,
  });
}

// Slide 8: roadmap
{
  const s = slide(7);
  await addImage(s, wideLogoPath, 837.32, 551.3, 196.28, 41.94, {
    alt: "Huawei logo",
  });
  addText(s, "落地路线", 88, 102, 420, 70, { fontSize: 46, bold: false });
  addText(s, "先用离线 benchmark 确认收益，再把词库和纠错策略接到业务 ASR 输出。", 88, 174, 720, 34, {
    fontSize: 19,
    color: MID,
  });
  const phases = [
    ["阶段 1", "Benchmark 跑通", "ContextASR-Speech Mandarin -> asr_outputs.jsonl -> entity error samples"],
    ["阶段 2", "基线与错误库", "建立 no-correction baseline，抽检 wrong_span，形成高质量错误样本"],
    ["阶段 3", "纠错引擎", "规则 + RAG + constrained LLM，输出 confidence 和 evidence"],
    ["阶段 4", "Shadow 到灰度", "按 domain 切片观察，低风险行业先启用自动改写"]
  ];
  phases.forEach((p, i) => {
    const x = 96 + i * 285;
    addLine(s, x, 288, 210, 4, i === 2 ? ORANGE : RED);
    addText(s, p[0], x, 314, 100, 30, { fontSize: 20, bold: true, color: i === 2 ? ORANGE : RED });
    addText(s, p[1], x, 352, 210, 34, { fontSize: 24, bold: true });
    addText(s, p[2], x, 404, 220, 108, { fontSize: 16, color: MID, lineSpacing: 1.1 });
  });
  addText(s, "近期输出物", 88, 588, 180, 30, { fontSize: 22, bold: true, color: RED });
  addText(s, "1. asr_outputs.jsonl  2. entity_error_samples.jsonl  3. correction_results.jsonl  4. domain-level evaluation report", 270, 591, 840, 30, {
    fontSize: 17,
    color: TEXT,
  });
}

await fs.mkdir(outputDir, { recursive: true });
await fs.mkdir(previewDir, { recursive: true });
await fs.mkdir(layoutDir, { recursive: true });

for (let i = 0; i < presentation.slides.count; i += 1) {
  const s = presentation.slides.getItem(i);
  const padded = String(i + 1).padStart(2, "0");
  const png = await presentation.export({ slide: s, format: "png", scale: 1 });
  await saveBlobToFile(png, path.join(previewDir, `slide-${padded}.png`));
  const layout = await presentation.export({ slide: s, format: "layout" });
  await saveBlobToFile(layout, path.join(layoutDir, `slide-${padded}.layout.json`));
}

const pptx = await PresentationFile.exportPptx(presentation);
await pptx.save(finalPptxPath);

const manifest = {
  output: finalPptxPath,
  slideCount: presentation.slides.count,
  previewDir,
  layoutDir,
};
await fs.writeFile(path.join(outputDir, "asr-domain-correction-pipeline.manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
console.log(JSON.stringify(manifest, null, 2));
