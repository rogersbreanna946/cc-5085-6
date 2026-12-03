let currentView = "incident";
let mode = "sandbox";
let state = null;
let drillState = null;

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));
const esc = (v) => String(v ?? "-").replace(/[&<>"]/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json();
  if (!res.ok || data.ok === false) throw new Error(data.error || "请求失败");
  return data;
}

async function loadScenarios() {
  const list = await api("/scenarios");
  $("#scenario-select").innerHTML = list.map((s) =>
    `<option value="${esc(s.key)}">${esc(s.title)}</option>`).join("");
  $("#scenario-select").value = list[0].key;
}

async function loadPacks() {
  const list = await api("/asset-packs");
  $("#pack-select").innerHTML = list.map((p) =>
    `<option value="${esc(p.pack_id)}">${esc(p.title)}</option>`).join("");
}

async function refresh() {
  if (mode === "drill") {
    drillState = await api("/drill/state");
    renderDrill();
  } else {
    state = await api(`/state?view=${currentView}`);
    renderSandbox();
  }
}

function actionText(a) {
  const map = {
    add_order: `新增订单 ${a.order_id} ×${a.qty}`,
    start_batch: `${a.line} 线扣料（订单 ${a.order_id}）`,
    post_issuance: `记账 ${a.batch_id}`,
    work: `加工 ${a.batch_id} ${a.minutes} 分钟`,
    cut_power: `切断 ${a.line === "ALL" ? "双线" : a.line + " 线"} 动力`
      + (a.restore_delay != null ? `（${a.restore_delay} 拍后送电）` : ""),
    cut_staggered: `双线停电，错峰来电 A+${a.a_delay} / B+${a.b_delay}`,
    restore_power: `${a.line} 线恢复送电`,
    precheck: `${a.line} 线复产前核验`,
    recover: `${a.batch_id} 复产：${a.choice === "return" ? "退回物料" : "继续加工"}`,
    salvage: `${a.batch_id} 拆夹具抢救`,
    scrap: `${a.batch_id} 报废（${a.destination}）`,
    claim_spare: `${a.batch_id} 领用备用夹具`,
    rework: `${a.batch_id} 抢救重做`,
    deliver: `交货 ${a.batch_id}`,
    save: `建立存点 ${a.name}`,
    restore_savepoint: `回滚存点 ${a.name}`,
  };
  return map[a.type] || a.type;
}

// ================================================================ 沙盘模式

function renderSandbox() {
  $("#cursor-info").textContent =
    `步骤 ${state.cursor} / ${state.script.length} · 时钟 t${state.tick} · ${state.scenario.title}`;
  renderLines();
  renderReconcile();
  renderBatches(state.batches);
  renderResourceTable("#fixture-table tbody", state.fixture_table, true);
  renderResourceTable("#tool-table tbody", state.tool_table, false);
  renderScript();
  renderLedger();
  renderLog();
  renderBanner();
  renderEmptyDrillPanels();
}

function renderEmptyDrillPanels() {
  $("#work-records tbody").innerHTML = "";
  $("#money-table tbody").innerHTML = "";
  $("#fixture-diff").innerHTML = "";
}

function renderLines() {
  const machines = [
    ["blanking", "冲压扣料", false], ["milling", "粗铣夹板", false],
    ["turning", "车铣齿轮", true], ["polishing", "抛光夹板", true],
    ["assembly", "装配机芯", false], ["fitting", "校表装针", false],
  ];
  const busyMachines = new Set(state.batches
    .filter((b) => b.state === "IN_PROGRESS" || b.state === "RECOVER_PENDING")
    .map((b) => b.machine));
  $("#lines").innerHTML = ["A", "B"].map((line) => {
    const powered = state.grid[line] === "POWERED";
    return `<div class="line-box ${powered ? "" : "dead"}">
      <div class="line-head">
        <span class="line-name">产线 ${line}</span>
        <span class="power-dot"><span class="dot ${powered ? "" : "dead"}"></span>
          ${powered ? "送电" : "停电"}</span>
      </div>
      <div class="machines">
        ${machines.map(([key, name, inertia]) => `
          <span class="machine ${busyMachines.has(key) ? "busy" : ""} ${inertia ? "inertia" : ""}">
            ${name}${busyMachines.has(key) ? " ●" : ""}</span>`).join("")}
      </div>
    </div>`;
  }).join("");
  $("#scheduled").textContent = state.scheduled.length
    ? "送电计划：" + state.scheduled.map((e) =>
        `${e.line} 线 t${e.at_tick} 来电`).join("；")
    : "暂无待执行的送电计划";
}

function renderReconcile() {
  const r = state.reconcile;
  const problems = r.problems.length
    ? `<ul>${r.problems.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>` : "";
  $("#reconcile").innerHTML = `
    <div class="${r.ok ? "reconcile-ok" : "reconcile-bad"}">
      ${r.ok ? "✓ 订单 / 物料 / 产成品核对通过" : "✗ 核对发现差异"}</div>
    ${problems}
    <div class="kv">出库 <b>${r.ledger.ISSUE}</b> · 退回 <b>${r.ledger.RETURN}</b>
      · 交货 <b>${r.ledger.DELIVER}</b></div>
    <div class="kv">产成品库 <b>${esc(r.finished.join(", ") || "空")}</b></div>
    <div class="kv">已交货 <b>${esc(r.delivered.join(", ") || "空")}</b></div>`;
  $("#orders").innerHTML = state.orders.map((o) =>
    `<div class="kv">${esc(o.order_id)}（${esc(o.product)}）：已交 <b>${o.delivered}</b> / ${o.qty}</div>`
  ).join("") + Object.entries(state.stock).map(([ln, q]) =>
    `<div class="kv">${ln} 线物料库存：<b>${q}</b></div>`).join("");
}

function renderBatches(batches) {
  $("#batch-table tbody").innerHTML = batches.map((b) => `
    <tr class="${b.irreversible ? "irreversible" : ""}">
      <td>${esc(b.batch_id)}</td><td>${esc(b.line)}</td><td>${esc(b.order_id)}</td>
      <td class="state-${b.state}">${esc(b.state)}</td>
      <td>${esc(b.op)} <span class="kv">/ ${esc(b.machine)}</span></td>
      <td>${b.progress}/${b.op_minutes}</td>
      <td>${b.checkpoint}</td>
      <td>${b.irreversible ? "是" : "否"}</td>
      <td>${esc(b.fixture_id)}</td><td>${esc(b.tool_id)}</td>
      <td>${b.work_since_restart}</td><td>${b.effective_minutes}</td>
      <td>${esc(b.scrap_destination || "-")}</td>
      <td class="source-ref">${esc(b.source_ref || "-")}</td>
      <td>${b.ledger_posted ? "已记账" : "未记账"}</td>
    </tr>`).join("") || `<tr><td colspan="15" class="kv">尚无批次</td></tr>`;
}

function renderResourceTable(sel, rows, withMachine) {
  $(sel).innerHTML = rows.map((r) => `
    <tr>
      <td>${esc(r.line)}</td><td>${esc(r.resource)}</td>
      <td>${esc(r.kind || "夹具")}</td>
      <td class="${r.status === "占用" ? "occ-yes" : "occ-no"}">${esc(r.status)}</td>
      <td>${esc(r.batch_id)}</td>
      ${withMachine ? `<td>${esc(r.machine)}</td>
        <td class="source-ref">${esc(r.source_ref || "-")}</td>` : ""}
    </tr>`).join("");
}

function renderScript() {
  const first = state.first_divergence;
  $("#script-list").innerHTML = state.script.map((s) => {
    let liClass = "";
    if (s.index === first) liClass = "diverge";
    if (s.index < state.cursor) liClass += " done";
    if (s.index === state.cursor) liClass += " current";
    return `<li class="${liClass}">
      <span class="kv">#${s.index}</span> ${esc(actionText(s.action))}
      ${s.incident_only ? '<span class="incident-tag">仅事故局</span>' : ""}
    </li>`;
  }).join("");
}

function renderLedger() {
  $("#ledger-table tbody").innerHTML = state.ledger.map((e) =>
    `<tr><td>t${e.tick}</td><td>${esc(e.batch_id)}</td><td>${esc(e.kind)}</td>
     <td>${e.qty}</td><td>${esc(e.note)}</td></tr>`).join("")
    || `<tr><td colspan="5" class="kv">账本为空</td></tr>`;
}

function renderLog() {
  $("#log-list").innerHTML = state.log.map((l) => `<li>${esc(l)}</li>`).join("");
}

function renderBanner() {
  const banner = $("#divergence-banner");
  if (state.first_divergence == null) { banner.classList.add("hidden"); return; }
  const allDone = state.cursor >= state.script.length;
  banner.classList.remove("hidden");
  banner.classList.toggle("converged", allDone);
  banner.textContent = allDone
    ? `两局已走完：分岔始于步骤 ${state.first_divergence}，最终交付结果与夹具表重新收敛一致。`
    : `局面从步骤 ${state.first_divergence} 开始分岔（正常局跳过停电动作，事故局完整执行）。`;
}

// ================================================================ 演练模式

function renderDrill() {
  const s = drillState;
  $("#cursor-info").textContent =
    `停电演练 · t${s.tick} · 断电时刻 t${s.level.blackout_tick} · 素材包 ${s.level.asset_pack}`;
  $("#drill-desc").textContent = s.level.description;

  // 电网
  $("#lines").innerHTML = ["A", "B"].map((line) => {
    const powered = s.grid[line] === "POWERED";
    return `<div class="line-box ${powered ? "" : "dead"}">
      <div class="line-head"><span class="line-name">车间 ${line}</span>
      <span class="power-dot"><span class="dot ${powered ? "" : "dead"}"></span>
        ${powered ? "送电" : "停电"}</span></div></div>`;
  }).join("");
  $("#scheduled").textContent = "演练从停电存档开始，送电由玩家手动分批操作";

  renderReconcileDrill(s);
  renderBatches(s.batches);
  renderResourceTable("#fixture-table tbody", s.fixture_table, true);
  renderResourceTable("#tool-table tbody", s.tool_table, false);
  renderFixtureDiff(s);
  renderWorkRecords(s);
  renderMoney(s);
  renderScorecard(s);
  populateBatchSelect(s);
  $("#script-list").innerHTML = s.endings.map((e, i) =>
    `<li><span class="kv">#${i}</span> ${esc(e.title)}</li>`).join("");
  renderLedgerDrill(s);
  $("#log-list").innerHTML = s.log.map((l) => `<li>${esc(l)}</li>`).join("");
  $("#divergence-banner").classList.add("hidden");
}

function renderReconcileDrill(s) {
  const r = s.reconcile;
  $("#reconcile").innerHTML = `
    <div class="${r.ok ? "reconcile-ok" : "reconcile-bad"}">
      ${r.ok ? "✓ 物料守恒 / 批次唯一核对通过" : "✗ 核对发现差异"}</div>
    <div class="kv">出库 <b>${r.ledger.ISSUE}</b> · 退回 <b>${r.ledger.RETURN}</b>
      · 交货 <b>${r.ledger.DELIVER}</b></div>`;
  $("#orders").innerHTML = s.orders.map((o) => {
    const onTime = o.on_time_delivered || 0;
    const cls = onTime >= o.qty ? "order-ok" : "order-bad";
    return `<div class="kv">${esc(o.order_id)}（${esc(o.product)}）交期 t${o.deadline}：
      已交 <b class="${cls}">${o.delivered}</b> / ${o.qty}，按期 ${onTime}</div>`;
  }).join("") + Object.entries(s.stock).map(([ln, q]) =>
    `<div class="kv">${ln} 线原料库存：<b>${q}</b></div>`).join("");
}

function renderFixtureDiff(s) {
  const before = s.fixture_before || {};
  const now = s.fixture_now || {};
  const keys = new Set([...Object.keys(before), ...Object.keys(now)]);
  const rows = [];
  for (const k of [...keys].sort()) {
    const b = before[k], a = now[k];
    if (JSON.stringify(b) !== JSON.stringify(a)) {
      rows.push(`<div class="diff-row">${esc(k)}：
        <span class="before">${esc(b ? b.status + "/" + b.batch_id : "-")}</span> →
        <span class="after">${esc(a ? a.status + "/" + a.batch_id : "-")}</span>
        <span class="source-ref">（源件 ${esc(a ? a.source_ref : "-")}）</span></div>`);
    }
  }
  $("#fixture-diff").innerHTML = rows.join("") ||
    `<div class="kv">夹具表尚未发生变化</div>`;
}

function renderWorkRecords(s) {
  $("#work-records tbody").innerHTML = s.work_records.map((w) =>
    `<tr><td>t${w.tick}</td><td>${esc(w.batch_id)}</td><td>${esc(w.event)}</td>
     <td>${esc(w.fixture_id)}</td><td>${esc(w.op)}</td>
     <td class="source-ref">${esc(w.source_ref)}</td></tr>`).join("")
    || `<tr><td colspan="6" class="kv">尚无开工记录</td></tr>`;
}

function renderMoney(s) {
  $("#money-table tbody").innerHTML = s.money_ledger.map((e) =>
    `<tr><td>t${e.tick}</td><td>${esc(e.batch_id)}</td><td>${esc(e.kind)}</td>
     <td class="${e.amount < 0 ? "order-bad" : "order-ok"}">${e.amount}</td>
     <td>${esc(e.note)}</td></tr>`).join("")
    || `<tr><td colspan="5" class="kv">金额账目为空</td></tr>`;
}

function renderLedgerDrill(s) {
  $("#ledger-table tbody").innerHTML = s.ledger.map((e) =>
    `<tr><td>t${e.tick}</td><td>${esc(e.batch_id)}</td><td>${esc(e.kind)}</td>
     <td>${e.qty}</td><td>${esc(e.note)}</td></tr>`).join("");
}

function renderScorecard(s) {
  const sc = s.scorecard;
  const tiles = [
    ["成品合格数", sc.qualified_count], ["按期交单数", sc.on_time_count],
    ["全损报废", sc.scrap_destinations.FULL_LOSS || 0],
    ["降级利用", sc.scrap_destinations.DOWNGRADE || 0],
    ["报废成本", sc.scrap_cost], ["逾期罚没", sc.penalty_total],
    ["回收金额", sc.recovery_total], ["经营净额", sc.net_result],
  ];
  $("#scorecard").innerHTML = `<div class="score-grid">
    ${tiles.map(([lbl, num]) =>
      `<div class="score-tile"><div class="num">${esc(num)}</div>
       <div class="lbl">${esc(lbl)}</div></div>`).join("")}</div>
    <div class="kv">合格批次：${esc(sc.qualified_batches.join(", ") || "无")} ·
      按期：${esc(sc.on_time_batches.join(", ") || "无")} ·
      抢救：${esc(sc.salvaged_batches.join(", ") || "无")}</div>`;
}

function populateBatchSelect(s) {
  const sel = $("#sel-batch");
  const current = sel.value;
  sel.innerHTML = s.batches.map((b) =>
    `<option value="${esc(b.batch_id)}">${esc(b.batch_id)} · ${esc(b.state)}
     · ${esc(b.op)}${b.irreversible ? "（不可逆）" : ""}</option>`).join("");
  if (current) sel.value = current;
}

function selectedBatch() {
  return $("#sel-batch").value;
}

function feedback(text, ok) {
  const el = $("#drill-feedback");
  el.textContent = text;
  el.className = ok ? "ok" : "bad";
}

async function drillAction(action) {
  try {
    const data = await api("/drill/act", { method: "POST", body: { action } });
    drillState = data.view;
    renderDrill();
    const changed = Object.keys(data.entry.changed);
    feedback(`已执行：${actionText(action)}` +
      (changed.length ? `；夹具表变化：${changed.join(", ")}` : ""), true);
  } catch (err) {
    feedback(`操作被拒：${err.message}`, false);
  }
}

async function replayEnding(endingKey) {
  try {
    const data = await api("/drill/replay", {
      method: "POST", body: { ending: endingKey } });
    const rep = data.report;
    const sc = rep.scorecard;
    $("#replay-report").classList.remove("hidden");
    $("#replay-report").innerHTML = `
      <h3>同一停电存档重放结果</h3>
      <div class="score-grid">
        <div class="score-tile"><div class="num">${sc.qualified_count}</div><div class="lbl">成品合格数</div></div>
        <div class="score-tile"><div class="num">${sc.on_time_count}</div><div class="lbl">按期交单数</div></div>
        <div class="score-tile"><div class="num">${sc.scrap_cost}</div><div class="lbl">报废成本</div></div>
        <div class="score-tile"><div class="num">${sc.net_result}</div><div class="lbl">经营净额</div></div>
      </div>
      <div class="kv">报废去向：${esc(JSON.stringify(sc.scrap_destinations))}</div>
      ${sc.orders.map((o) => `<div class="kv">订单 ${esc(o.order_id)}：
        <b class="${o.status.includes("按期") ? "order-ok" : "order-bad"}">${esc(o.status)}</b>
        交 ${o.delivered}/${o.qty}，按期 ${o.on_time}，罚没 ${o.penalty}</div>`).join("")}`;
    feedback("结局重放完成，计分来自引擎真实记录", true);
  } catch (err) {
    feedback(`重放失败（该结局在当前存档下不可达）：${err.message}`, false);
  }
}

// ================================================================ 事件绑定

$("#btn-step").addEventListener("click", async () => {
  try { await api("/step", { method: "POST", body: {} }); await refresh(); }
  catch (err) { if (err.message !== "剧本已走完") alert(err.message); }
});
$("#btn-run").addEventListener("click", async () => {
  await api("/run", { method: "POST", body: { target: state.script.length } });
  await refresh();
});
$("#btn-reset").addEventListener("click", async () => {
  await api("/reset", { method: "POST", body: {} });
  await refresh();
});
$("#scenario-select").addEventListener("change", async (e) => {
  await api("/load", { method: "POST", body: { key: e.target.value } });
  await refresh();
});
$$(".view-btn").forEach((btn) =>
  btn.addEventListener("click", async () => {
    $$(".view-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    currentView = btn.dataset.view;
    await refresh();
  }));

// 模式切换
$$(".mode-btn").forEach((btn) =>
  btn.addEventListener("click", async () => {
    mode = btn.dataset.mode;
    $$(".mode-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const drillOn = mode === "drill";
    $("#sandbox-controls").classList.toggle("hidden", drillOn);
    $("#drill-controls").classList.toggle("hidden", !drillOn);
    $("#drill-panel").classList.toggle("hidden", !drillOn);
    $("#drill-score").classList.toggle("hidden", !drillOn);
    $$(".drill-only").forEach((el) => el.classList.toggle("hidden", !drillOn));
    await refresh();
  }));

// 演练控件
$("#pack-select").addEventListener("change", async (e) => {
  await api("/drill/load", { method: "POST",
    body: { level: "blackout_drill", pack: e.target.value } });
  await refresh();
});
$("#btn-drill-reset").addEventListener("click", async () => {
  await api("/drill/reset", { method: "POST", body: {} });
  $("#replay-report").classList.add("hidden");
  await refresh();
});
$("#btn-regenerate").addEventListener("click", async () => {
  try {
    const data = await api("/drill/regenerate", { method: "POST", body: {} });
    const reachable = Object.entries(data.report.endings)
      .filter(([, v]) => v.reachable).map(([k]) => k);
    feedback(`已重新生成可达结局：${reachable.join(", ")}`, true);
  } catch (err) { feedback(`重算失败：${err.message}`, false); }
});
$("#btn-save-source").addEventListener("click", async () => {
  const data = await api("/drill/save-source", { method: "POST", body: {} });
  feedback(`关卡源件已写回：${data.path}`, true);
});

$$("#drill-panel fieldset button[data-act]").forEach((btn) =>
  btn.addEventListener("click", () => drillAction(JSON.parse(btn.dataset.act))));
$("#btn-salvage").addEventListener("click", () =>
  drillAction({ type: "salvage", batch_id: selectedBatch() }));
$("#btn-scrap-full").addEventListener("click", () =>
  drillAction({ type: "scrap", batch_id: selectedBatch(), destination: "FULL_LOSS" }));
$("#btn-scrap-down").addEventListener("click", () =>
  drillAction({ type: "scrap", batch_id: selectedBatch(), destination: "DOWNGRADE" }));
$("#btn-recover-continue").addEventListener("click", () =>
  drillAction({ type: "recover", batch_id: selectedBatch(), choice: "continue" }));
$("#btn-claim-spare").addEventListener("click", () =>
  drillAction({ type: "claim_spare", batch_id: selectedBatch() }));
$("#btn-rework").addEventListener("click", () =>
  drillAction({ type: "rework", batch_id: selectedBatch() }));
$("#btn-work-1").addEventListener("click", () =>
  drillAction({ type: "work", batch_id: selectedBatch(), minutes: 1 }));
$("#btn-work-10").addEventListener("click", () =>
  drillAction({ type: "work", batch_id: selectedBatch(), minutes: 10 }));
$("#btn-deliver").addEventListener("click", () =>
  drillAction({ type: "deliver", batch_id: selectedBatch() }));
$("#btn-replay-inv").addEventListener("click", () => replayEnding("protect_inventory"));
$("#btn-replay-del").addEventListener("click", () => replayEnding("protect_delivery"));

(async function init() {
  await loadScenarios();
  await loadPacks();
  await refresh();
})();
