const state = {
  activeTab: "chatroom",
  selectedRun: null,
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

function formData(form) {
  const data = {};
  new FormData(form).forEach((value, key) => {
    data[key] = value;
  });
  $$(`#${form.id} input[type="checkbox"]`).forEach((input) => {
    data[input.name] = input.checked;
  });
  return data;
}

function setMessage(text, isError = false) {
  const target = $("#message");
  target.textContent = text;
  target.style.color = isError ? "#b42318" : "#667085";
}

function numberValue(data, key, fallback) {
  const value = Number(data[key]);
  return Number.isFinite(value) && value > 0 ? value : fallback;
}

function compactNumber(value) {
  if (!Number.isFinite(value)) return "0";
  if (Math.abs(value - Math.round(value)) < 0.000001) return String(Math.round(value));
  return String(Math.round(value * 100) / 100);
}

function rpsRange(startSenders, finalSenders, intervalS) {
  const start = startSenders / intervalS;
  const end = finalSenders / intervalS;
  return `${compactNumber(start)}-${compactNumber(end)}`;
}

function parseScheduleRange(raw) {
  const text = String(raw || "").trim();
  if (!text) return null;
  const counts = text
    .split(",")
    .map((part) => Number(part.split(":")[1]))
    .filter((value) => Number.isFinite(value) && value >= 0);
  if (!counts.length) return null;
  return { min: Math.min(...counts), max: Math.max(...counts) };
}

function chatroomSummary() {
  const data = formData($("#chatroomForm"));
  const rooms = numberValue(data, "roomCount", 600);
  const vu = numberValue(data, "users", 3000);
  const msgSize = numberValue(data, "chatroomMessageBytes", 80);
  const runTime = data.runTime || "30m";
  const stepUsers = numberValue(data, "chatroomSendStepUsers", 100);
  const intervalS = numberValue(data, "senderMessageIntervalS", 1);
  const finalSenders = numberValue(data, "chatroomFinalSenders", vu);
  const schedule = parseScheduleRange(data.chatroomSendSchedule);
  const startSenders = schedule ? schedule.min : Math.min(stepUsers, finalSenders);
  const endSenders = schedule ? schedule.max : finalSenders;
  return `聊天室 ${rooms} + ${vu} VU + ${msgSize} Bytes + RPS ${rpsRange(startSenders, endSenders, intervalS)} + ${runTime}`;
}

function singlechatSummary() {
  const data = formData($("#singlechatForm"));
  const vu = numberValue(data, "users", 1000);
  const msgSize = numberValue(data, "singlechatMessageBytes", 80);
  const runTime = data.runTime || "30m";
  const stepUsers = numberValue(data, "singlechatSendStepUsers", 100);
  const stepInterval = numberValue(data, "singlechatSendStepIntervalS", 120);
  const intervalS = numberValue(data, "singlechatMessageIntervalS", 1);
  const startSenders = Math.min(stepUsers, vu);
  const endSenders = vu;
  return `单聊 + ${vu} VU + ${msgSize} Bytes + RPS ${rpsRange(startSenders, endSenders, intervalS)} + ${runTime}（每 ${compactNumber(stepInterval)}s 增加 ${stepUsers}）`;
}

function updateScenarioSummary() {
  $("#scenarioSummary").textContent = state.activeTab === "chatroom" ? chatroomSummary() : singlechatSummary();
}

async function request(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const body = await response.json();
  if (!response.ok) {
    throw new Error(body.error || `HTTP ${response.status}`);
  }
  return body;
}

async function startRun(event) {
  event.preventDefault();
  const data = formData(event.currentTarget);
  setMessage("正在启动...");
  $("#logBox").textContent = "";
  try {
    const result = await request("/api/start", {
      method: "POST",
      body: JSON.stringify(data),
    });
    state.selectedRun = result.run.id;
    setMessage(`已启动 ${result.run.id}`);
    await refreshRuns();
    await refreshLog();
  } catch (error) {
    setMessage(error.message, true);
    $("#logBox").textContent = error.message;
    $("#logBox").scrollTop = $("#logBox").scrollHeight;
    await refreshRuns().catch(() => {});
  }
}

async function stopScenario(kind) {
  const form = kind === "chatroom" ? $("#chatroomForm") : $("#singlechatForm");
  const data = formData(form);
  data.kind = kind;
  setMessage("正在停止...");
  try {
    const result = await request("/api/stop", {
      method: "POST",
      body: JSON.stringify(data),
    });
    setMessage(result.returnCode === 0 ? "停止命令已执行" : "停止命令返回非 0");
    await refreshRuns();
  } catch (error) {
    setMessage(error.message, true);
  }
}

async function terminateRun(runId) {
  setMessage("正在终止本地启动进程...");
  try {
    await request(`/api/runs/${runId}/terminate`, { method: "POST", body: "{}" });
    setMessage("本地启动进程已终止");
    await refreshRuns();
  } catch (error) {
    setMessage(error.message, true);
  }
}

function renderRuns(runs) {
  const box = $("#runs");
  if (!runs.length) {
    box.innerHTML = '<div class="run"><span>暂无运行记录</span></div>';
    return;
  }
  box.innerHTML = runs
    .map((run) => {
      const status = run.running ? "运行中" : `已结束 ${run.returnCode ?? ""}`;
      const cls = run.running ? "badge" : "badge done";
      const command = run.command.join(" ");
      return `
        <div class="run">
          <span class="${cls}">${status}</span>
          <div>
            <strong>${run.summary}</strong>
            <code>${command}</code>
          </div>
          <div>
            <button type="button" data-log="${run.id}">日志</button>
            <button type="button" data-term="${run.id}">终止</button>
          </div>
        </div>
      `;
    })
    .join("");
}

async function refreshRuns() {
  const result = await request("/api/runs");
  renderRuns(result.runs);
  if (!state.selectedRun && result.runs.length) {
    state.selectedRun = result.runs[0].id;
  }
}

async function refreshLog() {
  if (!state.selectedRun) {
    $("#logBox").textContent = "";
    return;
  }
  const result = await request(`/api/runs/${state.selectedRun}/log`);
  $("#logBox").textContent = result.log || "";
  $("#logBox").scrollTop = $("#logBox").scrollHeight;
}

function switchTab(tab) {
  state.activeTab = tab;
  $$(".tab").forEach((button) => button.classList.toggle("active", button.dataset.tab === tab));
  $("#chatroomPanel").classList.toggle("active", tab === "chatroom");
  $("#singlechatPanel").classList.toggle("active", tab === "singlechat");
  updateScenarioSummary();
}

$("#chatroomForm").addEventListener("submit", startRun);
$("#singlechatForm").addEventListener("submit", startRun);
$("#refreshBtn").addEventListener("click", async () => {
  await refreshRuns();
  await refreshLog();
});

["input", "change"].forEach((eventName) => {
  $("#chatroomForm").addEventListener(eventName, updateScenarioSummary);
  $("#singlechatForm").addEventListener(eventName, updateScenarioSummary);
});

document.addEventListener("click", async (event) => {
  const target = event.target;
  if (!(target instanceof HTMLElement)) return;
  if (target.matches(".tab")) {
    switchTab(target.dataset.tab);
  }
  if (target.dataset.stop) {
    await stopScenario(target.dataset.stop);
  }
  if (target.dataset.log) {
    state.selectedRun = target.dataset.log;
    await refreshLog();
  }
  if (target.dataset.term) {
    await terminateRun(target.dataset.term);
  }
});

refreshRuns().then(refreshLog).catch((error) => setMessage(error.message, true));
updateScenarioSummary();
setInterval(() => {
  refreshRuns().then(refreshLog).catch(() => {});
}, 5000);
