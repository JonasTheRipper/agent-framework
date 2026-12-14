const state = {
  runs: [],
  projects: [],
  config: null,
  selectedRunId: null,
  eventSource: null,
  selectedCommits: [],
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtBytes(bytes) {
  if (bytes == null) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let n = bytes;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i += 1;
  }
  return `${n.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function statusBadge(status) {
  const s = (status || "unknown").toLowerCase();
  let cls = "badge";
  if (s === "passed" || s === "ok") cls += " badge-ok";
  else if (s === "running") cls += " badge-info";
  else if (s === "paused" || s === "needs_review" || s === "inconclusive") cls += " badge-warn";
  else if (s === "error" || s === "failed" || s === "repair_limit") cls += " badge-danger";
  return `<span class="${cls}">${escapeHtml(s)}</span>`;
}

async function api(path, options = {}) {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `HTTP ${resp.status}`);
  }
  return data;
}

function switchView(name) {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === name);
  });
  document.querySelectorAll(".view").forEach((section) => {
    section.classList.toggle("active", section.id === `view-${name}`);
  });
}

async function loadHealth() {
  const healthCards = document.getElementById("health-cards");
  const sidebarHealth = document.getElementById("sidebar-health");
  try {
    const h = await api("/api/health");
    const qwenOk = h.qwen && h.qwen.ok;
    const searxOk = h.searxng && h.searxng.ok;
    sidebarHealth.innerHTML = `Qwen: ${statusBadge(qwenOk ? "ok" : "error")} &nbsp; SearXNG: ${statusBadge(searxOk ? "ok" : "warn")}`;

    const wsHtml = Object.entries(h.workspaces || {}).map(([name, info]) => {
      const pct = info.disk ? info.disk.used_percent : 0;
      const diskLabel = info.disk
        ? `${fmtBytes(info.disk.used_bytes)} / ${fmtBytes(info.disk.total_bytes)} (${pct}%)`
        : "unmounted";
      return `
        <div class="card">
          <div class="card-header">
            <h2>Workspace: ${escapeHtml(name)}</h2>
            ${statusBadge(info.mounted ? "ok" : "warn")}
          </div>
          <div class="muted" style="font-size:12px;font-family:var(--mono)">${escapeHtml(info.path)}</div>
          <div style="margin-top:8px;font-size:12px">${escapeHtml(diskLabel)}</div>
          <div class="progress-bar"><div class="progress-fill" style="width:${Math.min(100, pct)}%"></div></div>
        </div>
      `;
    }).join("");

    healthCards.innerHTML = `
      <div class="card">
        <div class="card-header"><h2>Qwen Server</h2>${statusBadge(qwenOk ? "ok" : "error")}</div>
        <div class="muted">${qwenOk ? "Reachable on local loopback" : escapeHtml(h.qwen?.error || "Unreachable")}</div>
      </div>
      <div class="card">
        <div class="card-header"><h2>SearXNG</h2>${statusBadge(searxOk ? "ok" : "warn")}</div>
        <div class="muted">${searxOk ? "Local search ready" : escapeHtml(h.searxng?.error || "Offline (optional for dev)")}</div>
      </div>
      ${wsHtml}
    `;
  } catch (err) {
    sidebarHealth.textContent = `Health error: ${err.message}`;
  }
}

async function loadConfig() {
  try {
    state.config = await api("/api/config");
    const tpl = document.getElementById("task-template");
    tpl.innerHTML = `<option value="">— Write custom prompt —</option>` +
      (state.config.task_files || []).map((f) =>
        `<option value="${escapeHtml(f.name)}">${escapeHtml(f.name)}</option>`
      ).join("");
  } catch (_) {}
}

async function loadProjects() {
  try {
    const data = await api("/api/projects");
    state.projects = data.projects || [];
    const datalist = document.getElementById("project-list");
    datalist.innerHTML = state.projects.map((p) => `<option value="${escapeHtml(p.name)}"></option>`).join("");

    const gitSelect = document.getElementById("git-project-select");
    const prev = gitSelect.value;
    gitSelect.innerHTML = `<option value="">— Select crate —</option>` +
      state.projects.map((p) => `<option value="${escapeHtml(p.name)}">${escapeHtml(p.name)}</option>`).join("");
    if (prev && state.projects.some((p) => p.name === prev)) {
      gitSelect.value = prev;
    }
  } catch (_) {}
}

async function loadRuns() {
  const tbody = document.getElementById("runs-table-body");
  const countEl = document.getElementById("runs-count");
  const reportSelect = document.getElementById("report-run-select");
  try {
    const data = await api("/api/runs");
    state.runs = data.runs || [];
    countEl.textContent = `${state.runs.length} run${state.runs.length === 1 ? "" : "s"}`;

    if (!state.runs.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted">No runs recorded yet.</td></tr>`;
    } else {
      tbody.innerHTML = state.runs.map((r) => `
        <tr>
          <td><code>${escapeHtml(r.run_id)}</code></td>
          <td>${escapeHtml(r.mode)}</td>
          <td>${escapeHtml(r.project || "—")}</td>
          <td><code>${escapeHtml(r.phase || "—")}</code></td>
          <td>${statusBadge(r.status)}</td>
          <td><code>${escapeHtml(r.metrics_summary?.total_tokens ?? "—")}</code></td>
          <td>
            <button class="btn btn-ghost btn-sm" data-open-run="${escapeHtml(r.run_id)}">Inspect</button>
          </td>
        </tr>
      `).join("");
    }

    reportSelect.innerHTML = `<option value="">— Select run —</option>` +
      state.runs.map((r) => `<option value="${escapeHtml(r.run_id)}">${escapeHtml(r.run_id)} (${escapeHtml(r.mode)})</option>`).join("");
    if (state.selectedRunId) {
      reportSelect.value = state.selectedRunId;
    }
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="7" class="error-text">${escapeHtml(err.message)}</td></tr>`;
  }
}

function closeStream() {
  if (state.eventSource) {
    state.eventSource.close();
    state.eventSource = null;
  }
}

function appendStreamBlock(className, html) {
  const log = document.getElementById("stream-log");
  const div = document.createElement("div");
  div.className = `stream-block ${className}`;
  div.innerHTML = html;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
  return div;
}

function renderApprovals(runId, approvals) {
  const banner = document.getElementById("approval-banner");
  if (!approvals || !approvals.length) {
    banner.classList.add("hidden");
    banner.innerHTML = "";
    return;
  }
  const current = approvals[0];
  banner.classList.remove("hidden");
  banner.innerHTML = `
    <div><strong>Tool Approval Required</strong> (<code>${escapeHtml(current.call_id)}</code>)</div>
    <pre>${escapeHtml(JSON.stringify(current.tool_call, null, 2))}</pre>
    <div class="approval-actions">
      <button class="btn btn-primary btn-sm" id="approve-tool-btn">Approve</button>
      <button class="btn btn-danger btn-sm" id="deny-tool-btn">Deny</button>
    </div>
  `;
  document.getElementById("approve-tool-btn").onclick = async () => {
    await api(`/api/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(current.call_id)}`, {
      method: "POST",
      body: JSON.stringify({ approved: true }),
    });
    renderApprovals(runId, approvals.slice(1));
  };
  document.getElementById("deny-tool-btn").onclick = async () => {
    await api(`/api/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(current.call_id)}`, {
      method: "POST",
      body: JSON.stringify({ approved: false }),
    });
    renderApprovals(runId, approvals.slice(1));
  };
}

function renderConsoleMetrics(metrics) {
  const el = document.getElementById("console-metrics");
  if (!metrics) {
    el.innerHTML = `<span class="muted">No metrics recorded yet.</span>`;
    return;
  }
  const t = metrics.tokens || {};
  const rows = [
    ["Model Responses", metrics.model_responses],
    ["Total Tokens", t.total_tokens?.sum ?? "—"],
    ["Completion Tokens", t.completion_tokens?.sum ?? "—"],
    ["Cached Prompt Tokens", t.cached_prompt_tokens?.sum ?? "—"],
    ["Speed (tok/s)", metrics.generation_tokens_per_second ?? "—"],
    ["Tool Results", metrics.tool_results],
    ["Loop Recoveries", `${metrics.generation_recovery_successes ?? 0} / ${metrics.generation_loops_detected ?? 0}`],
    ["Wall Seconds", metrics.completed_session_wall_seconds ?? "—"],
  ];
  el.innerHTML = rows.map(([k, v]) => `<div class="k">${escapeHtml(k)}</div><div class="v">${escapeHtml(v)}</div>`).join("");
}

function renderConsoleEvents(events) {
  const el = document.getElementById("console-events");
  if (!events || !events.length) {
    el.innerHTML = `<span class="muted">No persisted events yet.</span>`;
    return;
  }
  el.innerHTML = events.slice(-40).reverse().map((e) =>
    `<div>${escapeHtml((e.timestamp || "").slice(11, 19))} <strong>${escapeHtml(e.type)}</strong> ${escapeHtml(e.phase || "")}</div>`
  ).join("");
}

async function openRun(runId) {
  closeStream();
  state.selectedRunId = runId;
  switchView("console");

  const data = await api(`/api/runs/${encodeURIComponent(runId)}`);
  const cp = data.checkpoint;
  const meta = data.research_meta;
  const phase = cp?.phase || meta?.phase || "running";
  const status = data.active ? "running" : (cp?.status || meta?.status || data.live_status || "unknown");

  document.getElementById("console-title").textContent = `Run ${runId}`;
  document.getElementById("console-subtitle").textContent =
    `${data.kind.toUpperCase()} • phase: ${phase} • status: ${status}` +
    (cp?.reason ? ` — ${cp.reason}` : meta?.reason ? ` — ${meta.reason}` : "");

  const cancelBtn = document.getElementById("cancel-run-btn");
  const resumeBtn = document.getElementById("resume-run-btn");
  cancelBtn.classList.toggle("hidden", !data.active);
  const canResume = !data.active && data.kind === "supervisor" && cp && cp.phase !== "finished";
  resumeBtn.classList.toggle("hidden", !canResume);

  renderApprovals(runId, data.pending_approvals || []);
  renderConsoleMetrics(data.metrics);
  renderConsoleEvents(data.events);
  renderReportForRun(data);

  const log = document.getElementById("stream-log");
  log.innerHTML = "";
  const statusBadgeEl = document.getElementById("stream-status-badge");

  if (!data.active) {
    statusBadgeEl.textContent = status;
    appendStreamBlock("phase", `Run completed or paused (${escapeHtml(status)}). Check Reports tab for structured output.`);
    return;
  }

  statusBadgeEl.textContent = "streaming";
  let currentThinkingEl = null;
  let currentResponseEl = null;
  const es = new EventSource(`/api/runs/${encodeURIComponent(runId)}/stream`);
  state.eventSource = es;

  es.addEventListener("phase", (ev) => {
    const msg = JSON.parse(ev.data);
    currentThinkingEl = null;
    currentResponseEl = null;
    appendStreamBlock("phase", `=== ${escapeHtml(msg.data.detail || msg.data.phase)} ===`);
  });

  es.addEventListener("stream_start", () => {
    currentThinkingEl = null;
    currentResponseEl = null;
  });

  es.addEventListener("stream_delta", (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.data.channel === "reasoning") {
      if (!currentThinkingEl) {
        const block = appendStreamBlock("thinking", `<details open><summary>Thinking</summary><div class="delta-body"></div></details>`);
        currentThinkingEl = block.querySelector(".delta-body");
      }
      currentThinkingEl.textContent += msg.data.text;
    } else {
      if (!currentResponseEl) {
        const block = appendStreamBlock("response", `<div class="delta-body"></div>`);
        currentResponseEl = block.querySelector(".delta-body");
      }
      currentResponseEl.textContent += msg.data.text;
    }
    log.scrollTop = log.scrollHeight;
  });

  es.addEventListener("tool_call", (ev) => {
    const msg = JSON.parse(ev.data);
    currentThinkingEl = null;
    currentResponseEl = null;
    const tc = msg.data.tool_call || {};
    appendStreamBlock("tool", `<strong>Tool Call: ${escapeHtml(tc.function?.name || "unknown")}</strong>\n${escapeHtml(tc.function?.arguments || "")}`);
  });

  es.addEventListener("tool_result", (ev) => {
    const msg = JSON.parse(ev.data);
    const tr = msg.data.tool_response || {};
    const snippet = String(tr.content || "").slice(0, 1200);
    appendStreamBlock("tool", `<details><summary>Tool Result (${escapeHtml(msg.data.tool_call?.function?.name || "")})</summary>${escapeHtml(snippet)}</details>`);
  });

  es.addEventListener("approval_required", (ev) => {
    const msg = JSON.parse(ev.data);
    renderApprovals(runId, [msg.data]);
  });

  es.addEventListener("recovery", (ev) => {
    const msg = JSON.parse(ev.data);
    appendStreamBlock("thinking", `[Recovery] ${escapeHtml(msg.data.message)}`);
  });

  es.addEventListener("run_finished", async (ev) => {
    const msg = JSON.parse(ev.data);
    statusBadgeEl.textContent = msg.data.status || "finished";
    appendStreamBlock("phase", `Run finished: ${escapeHtml(msg.data.status)} — ${escapeHtml(msg.data.reason || "")}`);
    closeStream();
    await loadRuns();
    const refreshed = await api(`/api/runs/${encodeURIComponent(runId)}`);
    renderConsoleMetrics(refreshed.metrics);
    renderConsoleEvents(refreshed.events);
    renderReportForRun(refreshed);
    cancelBtn.classList.add("hidden");
  });

  es.addEventListener("run_error", async (ev) => {
    const msg = JSON.parse(ev.data);
    statusBadgeEl.textContent = "error";
    appendStreamBlock("phase", `Error: ${escapeHtml(msg.data.error)}`);
    closeStream();
    await loadRuns();
    cancelBtn.classList.add("hidden");
  });

  es.addEventListener("done", () => {
    closeStream();
  });
}

function renderReportForRun(runData) {
  const container = document.getElementById("reports-content");
  const subtitle = document.getElementById("reports-subtitle");
  subtitle.textContent = `Run ${runData.run_id} (${runData.kind})`;

  if (runData.research_report) {
    const r = runData.research_report;
    const sourcesById = Object.fromEntries((r.sources || []).map((s) => [s.source_id, s]));
    const findingsHtml = (r.findings || []).map((f) => `
      <div class="card">
        <div class="card-header">
          <strong>${escapeHtml(f.claim)}</strong>
          ${statusBadge(f.confidence)}
        </div>
        <div class="muted">Sources: ${(f.source_ids || []).map((id) => `<code>${escapeHtml(id)}</code>`).join(", ")}</div>
      </div>
    `).join("") || `<div class="muted">No findings submitted.</div>`;

    const sourcesHtml = (r.sources || []).map((s) => `
      <tr>
        <td><code>${escapeHtml(s.source_id)}</code></td>
        <td>${escapeHtml(s.title)}<br/><span class="muted" style="font-size:12px">${escapeHtml(s.url)}</span></td>
        <td>${statusBadge(s.access === "page" ? "ok" : "warn")}</td>
        <td>${s.truncated ? "truncated" : "full"}</td>
      </tr>
    `).join("");

    container.innerHTML = `
      <div class="card">
        <h2>Summary</h2>
        <p>${escapeHtml(r.summary)}</p>
        <h3>Limitations</h3>
        <ul>${(r.limitations || []).map((l) => `<li>${escapeHtml(l)}</li>`).join("") || "<li class='muted'>None listed</li>"}</ul>
      </div>
      <div class="stack">${findingsHtml}</div>
      <div class="card">
        <h2>Sources (${(r.sources || []).length})</h2>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>ID</th><th>Source</th><th>Access</th><th>Excerpt</th></tr></thead>
            <tbody>${sourcesHtml}</tbody>
          </table>
        </div>
      </div>
    `;
    return;
  }

  const rounds = runData.checkpoint?.rounds || [];
  if (!rounds.length) {
    container.innerHTML = `<div class="card muted">No review rounds recorded for this run yet.</div>`;
    return;
  }

  container.innerHTML = rounds.map((round) => {
    const rep = round.report || {};
    const latest = (rep.test_runs || []).slice(-1)[0];
    const findingsRows = (rep.findings || []).map((f) => `
      <tr>
        <td>${statusBadge(f.severity === "critical" || f.severity === "high" ? "failed" : "warn")}</td>
        <td><code>${escapeHtml(f.category || "unknown")}</code></td>
        <td>${f.verified ? "yes" : "no"}</td>
        <td><strong>${escapeHtml(f.title)}</strong><br/><span class="muted">${escapeHtml(f.description)}</span></td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">No findings reported.</td></tr>`;

    return `
      <div class="card">
        <div class="card-header">
          <h2>Round ${escapeHtml(round.number)} — <code>${escapeHtml(round.snapshot)}</code></h2>
          ${statusBadge(rep.status)}
        </div>
        <p>${escapeHtml(rep.summary || "")}</p>
        ${latest ? `<p class="muted">Tests: passed=${escapeHtml(latest.passed)} failed=${escapeHtml(latest.failed)} ignored=${escapeHtml(latest.ignored)} (rc=${escapeHtml(latest.returncode)})</p>` : ""}
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Severity</th><th>Category</th><th>Verified</th><th>Finding</th></tr></thead>
            <tbody>${findingsRows}</tbody>
          </table>
        </div>
      </div>
    `;
  }).join("");
}

async function loadGitHistory(project) {
  const commitsEl = document.getElementById("git-commits");
  const compareBtn = document.getElementById("compare-diff-btn");
  state.selectedCommits = [];
  compareBtn.disabled = true;
  if (!project) {
    commitsEl.innerHTML = `<span class="muted">Select a project.</span>`;
    return;
  }
  try {
    const data = await api(`/api/projects/${encodeURIComponent(project)}/history`);
    const commits = data.commits || [];
    if (!commits.length) {
      commitsEl.innerHTML = `<span class="muted">No commits recorded yet.</span>`;
      return;
    }
    commitsEl.innerHTML = commits.map((c) => `
      <div class="commit-item">
        <div>
          <label class="checkbox-label">
            <input type="checkbox" class="commit-check" value="${escapeHtml(c.commit)}" />
            <span class="commit-sha">${escapeHtml(c.commit.slice(0, 10))}</span>
            <span>${escapeHtml(c.message)}</span>
          </label>
          <div class="muted" style="font-size:11px;margin-left:22px">${escapeHtml(c.timestamp)}</div>
        </div>
        <button class="btn btn-danger btn-sm" data-restore-commit="${escapeHtml(c.commit)}">Restore</button>
      </div>
    `).join("");

    commitsEl.querySelectorAll(".commit-check").forEach((cb) => {
      cb.addEventListener("change", () => {
        state.selectedCommits = Array.from(commitsEl.querySelectorAll(".commit-check:checked")).map((x) => x.value);
        compareBtn.disabled = state.selectedCommits.length !== 2;
      });
    });

    commitsEl.querySelectorAll("[data-restore-commit]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const sha = btn.dataset.restoreCommit;
        if (!window.confirm(`Restore ${project} to ${sha.slice(0, 10)}? Current files will be preserved in a .rollback backup directory.`)) {
          return;
        }
        try {
          const res = await api(`/api/projects/${encodeURIComponent(project)}/restore`, {
            method: "POST",
            body: JSON.stringify({ commit: sha, confirm: true }),
          });
          alert(`Restored ${res.restored_commit.slice(0, 10)}. Backup saved at: ${res.backup_path}`);
          await loadSnapshots();
        } catch (err) {
          alert(`Restore failed: ${err.message}`);
        }
      });
    });
  } catch (err) {
    commitsEl.innerHTML = `<span class="error-text">${escapeHtml(err.message)}</span>`;
  }
}

async function loadSnapshots() {
  const el = document.getElementById("snapshots-list");
  const summary = document.getElementById("snapshots-summary");
  try {
    const data = await api("/api/snapshots");
    const snaps = data.snapshots || [];
    const backups = data.rollback_backups || [];
    summary.textContent = `${snaps.length} snapshots, ${backups.length} rollback backups`;
    const rows = [
      ...snaps.map((s) => `<tr><td><code>${escapeHtml(s.name)}</code></td><td>snapshot</td><td>${s.referenced ? statusBadge("ok") : statusBadge("warn")}</td><td>${fmtBytes(s.size_bytes)}</td></tr>`),
      ...backups.map((b) => `<tr><td><code>${escapeHtml(b.name)}</code></td><td>rollback backup</td><td>—</td><td>${fmtBytes(b.size_bytes)}</td></tr>`),
    ];
    el.innerHTML = rows.length
      ? `<table class="data-table"><thead><tr><th>Name</th><th>Type</th><th>Referenced</th><th>Size</th></tr></thead><tbody>${rows.join("")}</tbody></table>`
      : `<span class="muted">No snapshots or rollback backups found.</span>`;
  } catch (err) {
    el.innerHTML = `<span class="error-text">${escapeHtml(err.message)}</span>`;
  }
}

function bindEvents() {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  document.getElementById("quick-launch-btn").onclick = () => switchView("launcher");
  document.getElementById("refresh-all-btn").onclick = refreshAll;

  document.getElementById("runs-table-body").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-open-run]");
    if (btn) openRun(btn.dataset.openRun);
  });

  document.getElementById("run-kind").addEventListener("change", (ev) => {
    const isResearch = ev.target.value === "research";
    document.querySelectorAll(".supervisor-only").forEach((el) => el.classList.toggle("hidden", isResearch));
  });

  document.getElementById("task-template").addEventListener("change", (ev) => {
    const chosen = (state.config?.task_files || []).find((f) => f.name === ev.target.value);
    if (chosen) document.getElementById("run-task").value = chosen.content;
  });

  document.getElementById("launch-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const errEl = document.getElementById("launch-error");
    errEl.textContent = "";
    const kindVal = document.getElementById("run-kind").value;
    const task = document.getElementById("run-task").value.trim();
    const requireApproval = document.getElementById("run-require-approval").checked;
    try {
      let res;
      if (kindVal === "research") {
        res = await api("/api/runs", {
          method: "POST",
          body: JSON.stringify({ kind: "research", query: task, require_approval: requireApproval }),
        });
      } else {
        res = await api("/api/runs", {
          method: "POST",
          body: JSON.stringify({
            kind: "supervisor",
            mode: kindVal,
            project: document.getElementById("run-project").value.trim(),
            previous_review: document.getElementById("run-seed").value.trim() || null,
            max_repairs: Number(document.getElementById("run-max-repairs").value),
            min_tests: Number(document.getElementById("run-min-tests").value),
            auto_rollback: document.getElementById("run-auto-rollback").checked,
            require_approval: requireApproval,
            task,
          }),
        });
      }
      await loadRuns();
      await openRun(res.run_id);
    } catch (err) {
      errEl.textContent = err.message;
    }
  });

  document.getElementById("cancel-run-btn").onclick = async () => {
    if (!state.selectedRunId) return;
    await api(`/api/runs/${encodeURIComponent(state.selectedRunId)}/cancel`, { method: "POST", body: "{}" });
  };

  document.getElementById("resume-run-btn").onclick = async () => {
    if (!state.selectedRunId) return;
    await api(`/api/runs/${encodeURIComponent(state.selectedRunId)}/resume`, { method: "POST", body: "{}" });
    await openRun(state.selectedRunId);
  };

  document.getElementById("view-report-shortcut-btn").onclick = () => switchView("reports");

  document.getElementById("report-run-select").addEventListener("change", async (ev) => {
    if (!ev.target.value) return;
    const data = await api(`/api/runs/${encodeURIComponent(ev.target.value)}`);
    renderReportForRun(data);
  });

  document.getElementById("git-project-select").addEventListener("change", (ev) => {
    loadGitHistory(ev.target.value);
  });

  document.getElementById("compare-diff-btn").onclick = async () => {
    const project = document.getElementById("git-project-select").value;
    if (!project || state.selectedCommits.length !== 2) return;
    const [after, before] = state.selectedCommits;
    const out = document.getElementById("git-diff-output");
    const meta = document.getElementById("diff-meta");
    try {
      const data = await api(`/api/projects/${encodeURIComponent(project)}/diff?before=${encodeURIComponent(before)}&after=${encodeURIComponent(after)}`);
      meta.textContent = `${before.slice(0, 8)} → ${after.slice(0, 8)}`;
      const lines = (data.diff || "(no diff)").split("\n").map((line) => {
        const safe = escapeHtml(line);
        if (line.startsWith("+") && !line.startsWith("+++")) return `<span class="diff-add">${safe}</span>`;
        if (line.startsWith("-") && !line.startsWith("---")) return `<span class="diff-del">${safe}</span>`;
        if (line.startsWith("@@")) return `<span class="diff-hunk">${safe}</span>`;
        return safe;
      });
      out.innerHTML = lines.join("\n");
    } catch (err) {
      out.textContent = `Diff error: ${err.message}`;
    }
  };
}

async function refreshAll() {
  await Promise.all([loadHealth(), loadConfig(), loadProjects(), loadRuns(), loadSnapshots()]);
}

bindEvents();
refreshAll();
