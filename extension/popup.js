// 弹窗:提交当前页视频、看任务进度、跑完直接打开纪要

const STAGE_LABELS = { fetch: "取片", frames: "抽帧", asr: "转写", vlm: "视觉", report: "汇总" };
const $ = (id) => document.getElementById(id);
let timer = null;
let BASE = "http://127.0.0.1:8790";
// 任务列表每 3 秒整份重绘,展开的日志要靠它活过下一次重绘
const openLogs = new Set();
// 任务区主数据:目录里实际存在的纪要(/minutes);任务记录(/jobs)只用来补进度与操作
let minutesList = [];
let jobsList = [];

// 服务不在线时给一句最简提示,命令直接写在文案里,不再单独放复制框
function showSrvHint(online) {
  $("srvHint").hidden = online;
  if (online) return;
  $("srvHint").textContent = "服务未启动。到 video-minutes 仓库目录执行 .venv/bin/python3 server.py";
}

async function init() {
  const { vm_base } = await chrome.storage.local.get("vm_base");
  $("base").value = vm_base || "http://127.0.0.1:8790";

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab && tab.url && /^https?:/.test(tab.url)) {
    $("url").placeholder = tab.title ? `${tab.title}` : tab.url;
    $("url").dataset.tabUrl = tab.url;
    $("url").dataset.tabTitle = tab.title || tab.url;
    $("page").textContent = hostOf(tab.url);
  }

  // refresh() 在线渲染目录纪要、离线回落缓存,这里不再额外用缓存盖一遍
  await refresh();
  timer = setInterval(refresh, 3000);
}

function hostOf(url) {
  try {
    return new URL(url).hostname;
  } catch {
    return url;
  }
}

const cached = () => chrome.storage.local.get("vm_jobs").then(({ vm_jobs = [] }) => vm_jobs);

async function refresh() {
  try {
    const [m, j] = await Promise.all([get("/minutes"), get("/jobs")]);
    BASE = await getBase();
    minutesList = m.minutes || [];
    jobsList = j.jobs || [];
    $("dot").className = "dot on";
    $("srv").textContent = `在线 · ${minutesList.length} 份纪要`;
    showSrvHint(true);
    await chrome.storage.local.set({ vm_jobs: jobsList });
    render();
    await loadConfig();
  } catch (err) {
    $("dot").className = "dot off";
    $("srv").textContent = "连不上";
    showSrvHint(false);
    render(await cached());
  }
}

async function loadConfig() {
  try {
    const cfg = await get("/config");
    const ov = cfg.overrides || {};
    if (ov.VM_ENDPOINT) $("ovEndpoint").value = ov.VM_ENDPOINT;
    if (ov.VM_MODEL) $("ovModel").value = ov.VM_MODEL;
    if (ov.VM_API_KEY) $("ovKey").value = ov.VM_API_KEY;
  } catch {
    /* 服务不在时保持占位符 */
  }
}

function render(jobs) {
  const box = $("jobs");
  if (!jobs) jobs = minutesList;
  if (!jobs.length) {
    box.innerHTML = '<div class="empty">还没有纪要。打开一个视频页,点上面的「生成纪要」</div>';
    return;
  }
  box.textContent = "";
  for (const item of jobs) box.appendChild(itemCard(item));
  if (viewTrash) loadTrash();
}

function findJob(name) {
  return jobsList.find((j) => (j.minutes || {}).name === name) || null;
}

function itemCard(item) {
  // 目录纪要为主数据;有同名任务记录时附上进度与操作
  const job = findJob(item.name);
  if (job) return jobCard(job);
  return minutesCard(item);
}

function minutesCard(item) {
  const card = document.createElement("div");
  card.className = "job";
  const title = document.createElement("div");
  title.className = "title";
  title.textContent = item.name;
  card.appendChild(title);
  const tags = document.createElement("div");
  tags.className = "tags";
  tags.appendChild(tag("纪要"));
  if (item.size) tags.appendChild(tag(`${(item.size / 1024).toFixed(0)}KB`));
  card.appendChild(tags);
  const actions = document.createElement("div");
  actions.className = "row";
  actions.appendChild(link("打开纪要", `${BASE}/file/${encodeURIComponent(item.name)}/minutes.html`));
  actions.appendChild(button("下载", () => downloadByName(item.name)));
  actions.appendChild(button("删除", () => removeMinutes(item.name)));
  card.appendChild(actions);
  return card;
}

function jobCard(job) {
  const card = document.createElement("div");
  card.className = "job";

  const title = document.createElement("div");
  title.className = "title";
  title.textContent = job.title || job.url;
  card.appendChild(title);

  const stages = document.createElement("div");
  stages.className = "stages";
  const names = Object.keys(STAGE_LABELS);
  const doneCount = names.filter((s) => (job.stages || {})[s]).length;
  names.forEach((name, i) => {
    const el = document.createElement("div");
    const done = (job.stages || {})[name];
    const running = !done && job.status === "running" && i === doneCount;
    el.className = "stage" + (done ? " done" : running ? " now" : "");
    el.textContent = STAGE_LABELS[name];
    stages.appendChild(el);
  });
  card.appendChild(stages);

  const tags = document.createElement("div");
  tags.className = "tags";
  tags.appendChild(tag(statusText(job), job.status === "error" ? "err" : job.status === "done" ? "ok" : ""));
  if (job.elapsed_s) tags.appendChild(tag(`${job.elapsed_s}s`));
  if (job.site) tags.appendChild(tag(job.site));
  if (job.message && job.status === "error") tags.appendChild(tag(job.message, "err"));
  card.appendChild(tags);

  const actions = document.createElement("div");
  actions.className = "row";
  // 纪要要经服务取,不能拿服务器返回的文件路径当 href;没跑完不给入口,免得点开是半成品
  const mName = (job.minutes || {}).name;
  const active = job.status === "running" || job.status === "queued";
  if (mName && !active) actions.appendChild(link("打开纪要", `${BASE}/file/${encodeURIComponent(mName)}/minutes.html`));
  if (mName && !active) actions.appendChild(button("下载", () => downloadMinutes(job)));
  if (job.log_tail) actions.appendChild(button("看日志", () => toggleLog(card, job)));
  if (job.status === "error" || job.status === "canceled") actions.appendChild(button("重试", () => retryJob(job)));
  actions.appendChild(button(active ? "取消" : "删除", () => (active ? cancelJob(job) : removeJob(job))));
  card.appendChild(actions);
  if (openLogs.has(job.id) && job.log_tail) {
    const pre = document.createElement("pre");
    pre.textContent = job.log_tail;
    card.appendChild(pre);
  }
  return card;
}

function statusText(job) {
  if (job.status === "done") return "已完成";
  if (job.status === "error") return "失败";
  if (job.status === "canceled") return "已取消";
  if (job.status === "running") return "进行中";
  return "排队中";
}

function tag(text, cls) {
  const el = document.createElement("span");
  el.className = "tag" + (cls ? " " + cls : "");
  el.textContent = text;
  return el;
}

function button(text, onClick) {
  const el = document.createElement("button");
  el.textContent = text;
  el.onclick = onClick;
  return el;
}

function link(text, href) {
  const a = document.createElement("a");
  a.href = href;
  a.target = "_blank";
  a.textContent = text;
  a.style.fontSize = "12px";
  return a;
}

async function toggleLog(card, job) {
  if (openLogs.has(job.id)) {
    openLogs.delete(job.id);
    const pre = card.querySelector("pre");
    if (pre) pre.remove();
    return;
  }
  openLogs.add(job.id);
  const pre = document.createElement("pre");
  pre.textContent = job.log_tail || "加载中…";
  card.appendChild(pre);
  try {
    const base = await getBase();
    const res = await fetch(`${base}/jobs/${encodeURIComponent(job.id)}/log`);
    if (res.ok) pre.textContent = await res.text();
  } catch (err) {
    /* 拉不到全文就保持展示 log_tail */
  }
}

async function downloadMinutes(job) {
  await downloadByName(job.minutes.name);
}

async function downloadByName(name) {
  try {
    const base = await getBase();
    // 直接开下载链接,浏览器接管保存
    window.open(`${base}/download/${encodeURIComponent(name)}`, "_blank");
  } catch (err) {
    alert("下载失败: " + err.message);
  }
}

async function removeJob(job) {
  try {
    await api("/jobs/" + job.id, { method: "DELETE" });
    refresh();
  } catch (err) {
    alert("删除失败: " + err.message);
  }
}

async function removeMinutes(name) {
  try {
    await api("/minutes/" + encodeURIComponent(name), { method: "DELETE" });
    await refresh();
    if (viewTrash) await loadTrash();
  } catch (err) {
    alert("删除失败: " + err.message);
  }
}

async function retryJob(job) {
  try {
    await api("/jobs/" + job.id + "/retry", { method: "POST" });
    refresh();
  } catch (err) {
    alert("重试失败: " + err.message);
  }
}

// 取消只停进程标状态;产物与记录都留着,之后可重试(续跑)可删除(进回收站)
async function cancelJob(job) {
  try {
    await api("/jobs/" + job.id + "/cancel", { method: "POST" });
    refresh();
  } catch (err) {
    alert("取消失败: " + err.message);
  }
}

$("clearJobs").onclick = async () => {
  if (!confirm("清空所有已结束的任务?产物文件会移进回收站(.trash),可找回。")) return;
  try {
    await api("/jobs", { method: "DELETE" });
    await refresh();
    if (viewTrash) await loadTrash();
  } catch (err) {
    alert("清空失败: " + err.message);
  }
};

// 回收站是独立视图:点最右侧「回收站」从右滑入,「关闭」或右滑回任务列表
let viewTrash = false;
function setView(trash) {
  viewTrash = trash;
  $("slider").classList.toggle("showTrash", trash);
  if (trash) loadTrash();
}
$("trashBtn").onclick = () => setView(true);
$("trashClose").onclick = () => setView(false);
(() => {
  let x0 = null;
  const card = $("cardTasks");
  card.addEventListener("touchstart", (e) => { x0 = e.touches[0].clientX; }, { passive: true });
  card.addEventListener("touchend", (e) => {
    if (x0 === null) return;
    const dx = e.changedTouches[0].clientX - x0;
    x0 = null;
    if (dx < -40 && !viewTrash) setView(true);
    else if (dx > 40 && viewTrash) setView(false);
  }, { passive: true });
})();

async function loadTrash() {
  const box = $("trashBox");
  if (!box) return;
  box.textContent = "加载中…";
  try {
    const base = await getBase();
    const res = await fetch(`${base}/trash`);
    const data = await res.json();
    renderTrash(data.trash || []);
  } catch (err) {
    box.textContent = "回收站读不到: " + err.message;
  }
}

function renderTrash(rows) {
  const box = $("trashBox");
  box.textContent = "";
  if (!rows.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "回收站是空的";
    box.appendChild(empty);
    return;
  }
  for (const row of rows) {
    const item = document.createElement("div");
    item.className = "job";
    const title = document.createElement("div");
    title.className = "title";
    title.textContent = row.name || row.id;
    item.appendChild(title);
    const actions = document.createElement("div");
    actions.className = "row";
    if (row.name) actions.appendChild(link("打开纪要", `${BASE}/file/${encodeURIComponent(row.name)}/minutes.html`));
    actions.appendChild(button("还原", async () => {
      try {
        await api(`/trash/${encodeURIComponent(row.id)}/restore`, { method: "POST" });
        await loadTrash();
        refresh();
      } catch (err) {
        alert("还原失败: " + err.message);
      }
    }));
    actions.appendChild(button("彻底删除", async () => {
      if (!confirm(`彻底删除「${row.name || row.id}」?这个操作不可恢复。`)) return;
      try {
        await api(`/trash/${encodeURIComponent(row.id)}`, { method: "DELETE" });
        await loadTrash();
      } catch (err) {
        alert("删除失败: " + err.message);
      }
    }));
    item.appendChild(actions);
    box.appendChild(item);
  }
}

$("go").onclick = async () => {
  const url = ($("url").value || "").trim() || $("url").dataset.tabUrl;
  if (!url || !/^https?:/.test(url)) return alert("先填一个视频地址");
  $("go").disabled = true;
  try {
    await postJSON("/jobs", { url, title: $("url").dataset.tabTitle || "" });
    $("url").value = "";
    await refresh();
  } catch (err) {
    alert("提交失败: " + err.message);
  } finally {
    $("go").disabled = false;
  }
};

$("saveBase").onclick = async () => {
  await chrome.storage.local.set({ vm_base: $("base").value.trim() || "http://127.0.0.1:8790" });
  $("ovMsg").textContent = "";
  await refresh();
};

$("refresh").onclick = refresh;

// 端点换了模型名常常跟着变,404 model_not_found 多半就是这个;拉一下列表省得猜
$("fetchModels").onclick = async () => {
  const ep = ($("ovEndpoint").value.trim() || "").replace(/\/+$/, "");
  if (!ep) return ($("ovMsg").textContent = "先填端点地址");
  $("ovMsg").textContent = "拉取中…";
  try {
    const res = await fetch(ep + "/models");
    const data = await res.json();
    const ids = (data.data || []).map((m) => m.id);
    const list = $("ovModels");
    list.textContent = "";
    for (const id of ids) {
      const opt = document.createElement("option");
      opt.value = id;
      list.appendChild(opt);
    }
    $("ovModel").value = ids[0] || $("ovModel").value;
    $("ovMsg").textContent = ids.length ? `找到 ${ids.length} 个模型,已填第一个,点「保存」生效` : "这个地址下没查到模型";
  } catch (err) {
    $("ovMsg").textContent = "连不上这个地址: " + err.message;
  }
};

$("saveOv").onclick = async () => {
  const overrides = {};
  if ($("ovEndpoint").value.trim()) overrides.VM_ENDPOINT = $("ovEndpoint").value.trim();
  if ($("ovModel").value.trim()) overrides.VM_MODEL = $("ovModel").value.trim();
  if ($("ovKey").value.trim()) overrides.VM_API_KEY = $("ovKey").value.trim();
  try {
    await postJSON("/config", { overrides });
    $("ovMsg").textContent = "已保存,之后提交的任务都会用它";
  } catch (err) {
    $("ovMsg").textContent = "保存失败: " + err.message;
  }
};

window.addEventListener("pagehide", () => timer && clearInterval(timer));
init();