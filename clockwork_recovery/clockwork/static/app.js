let currentView = "incident";
let state = null;

const $ = (sel) => document.querySelector(sel);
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
  const sel = $("#scenario-select");
  sel.innerHTML = list.map((s) =>
    `<option value="${esc(s.key)}">${esc(s.title)}</option>`).join("");
  sel.value = list[0].key;
}

async function refresh() {
  state = await api(`/state?view=${currentView}`);
  render();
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
    deliver: `交货 ${a.batch_id}`,
    save: `建立存点 ${a.name}`,
    restore_savepoint: `回滚存点 ${a.name}`,
  };
  return map[a.type] || a.type;
}

function render() {
  $("#cursor-info").textContent =
    `步骤 ${state.cursor} / ${state.script.length} · 时钟 t${state.tick} · ${state.scenario.title}`;

  renderLines();
  renderReconcile();
  renderBatches();
  renderResourceTable("#fixture-table tbody", state.fixture_table, true);
  renderResourceTable("#tool-table tbody", state.tool_table, false);
  renderScript();
  renderLedger();
  renderLog();
  renderBanner();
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

function renderBatches() {
  $("#batch-table tbody").innerHTML = state.batches.map((b) => `
    <tr>
      <td>${esc(b.batch_id)}</td><td>${esc(b.line)}</td><td>${esc(b.order_id)}</td>
      <td class="state-${b.state}">${esc(b.state)}</td>
      <td>${esc(b.op)} <span class="kv">/ ${esc(b.machine)}</span></td>
      <td>${b.progress}/${b.op_minutes}</td>
      <td>${b.checkpoint}</td>
      <td>${esc(b.fixture_id)}</td><td>${esc(b.tool_id)}</td>
      <td>${b.work_since_restart}</td><td>${b.effective_minutes}</td>
      <td>${b.ledger_posted ? "已记账" : "未记账"}</td>
    </tr>`).join("") || `<tr><td colspan="12" class="kv">尚无批次</td></tr>`;
}

function renderResourceTable(sel, rows, withMachine) {
  $(sel).innerHTML = rows.map((r) => `
    <tr>
      <td>${esc(r.line)}</td><td>${esc(r.resource)}</td>
      <td class="${r.status === "占用" ? "occ-yes" : "occ-no"}">${esc(r.status)}</td>
      <td>${esc(r.batch_id)}</td>
      ${withMachine ? `<td>${esc(r.machine)}</td>` : ""}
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

async function renderBanner() {
  const banner = $("#divergence-banner");
  if (state.first_divergence == null) { banner.classList.add("hidden"); return; }
  const allDone = state.cursor >= state.script.length;
  banner.classList.remove("hidden");
  banner.classList.toggle("converged", allDone);
  banner.textContent = allDone
    ? `两局已走完：分岔始于步骤 ${state.first_divergence}，最终交付结果与夹具表重新收敛一致。`
    : `局面从步骤 ${state.first_divergence} 开始分岔（正常局跳过停电动作，事故局完整执行）。`;
}

async function stepOnce() {
  try {
    await api("/step", { method: "POST", body: {} });
    await refresh();
  } catch (err) {
    if (err.message !== "剧本已走完") alert(err.message);
  }
}

async function runAll() {
  await api("/run", { method: "POST", body: { target: state.script.length } });
  await refresh();
}

async function resetAll() {
  await api("/reset", { method: "POST", body: {} });
  await refresh();
}

$("#btn-step").addEventListener("click", stepOnce);
$("#btn-run").addEventListener("click", runAll);
$("#btn-reset").addEventListener("click", resetAll);
$("#scenario-select").addEventListener("change", async (e) => {
  await api("/load", { method: "POST", body: { key: e.target.value } });
  await refresh();
});
document.querySelectorAll(".view-btn").forEach((btn) =>
  btn.addEventListener("click", async () => {
    document.querySelectorAll(".view-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    currentView = btn.dataset.view;
    await refresh();
  }));

(async function init() {
  await loadScenarios();
  await refresh();
})();
