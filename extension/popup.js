// 弹窗:提交当前页视频、看任务进度、跑完直接打开纪要

const STAGE_LABELS = { fetch: "取片", frames: "抽帧", asr: "转写", vlm: "视觉", report: "汇总" };
const $ = (id) => document.getElementById(id);
let timer = null;
let BASE = "http://127.0.0.1:8790";
let vmClientRoot = "";
// 任务列表每 3 秒整份重绘,展开的日志要靠它活过下一次重绘
const openLogs = new Set();

// 服务不在线时给一句最简提示,命令直接写在文案里,不再单独放复制框
function showSrvHint(online) {
  $("srvHint").hidden = online;
  if (online) return;
  $("srvHint").textContent = "服务未启动。到 video-minutes 仓库目录执行 .venv/bin/python3 server.py";
}

async function init() {
  const { vm_base } = await chrome.storage.local.get("vm_base");
  $("base").value = vm_base || "http://127.0.0.1:8790";
  const { vm_client_root = "" } = await chrome.storage.local.get("vm_client_root");
  vmClientRoot = vm_client_root;
  $("pickRoot").value = vm_client_root;

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab && tab.url && /^https?:/.test(tab.url)) {
    $("url").placeholder = tab.title ? `${tab.title}` : tab.url;
    $("url").dataset.tabUrl = tab.url;
    $("page").textContent = hostOf(tab.url);
  }

  await refresh();
  render(await cached());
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
    const data = await get("/jobs");
    BASE = await getBase();
    $("dot").className = "dot on";
    $("srv").textContent = `在线 · ${data.jobs.length} 条任务`;
    showSrvHint(true);
    await chrome.storage.local.set({ vm_jobs: data.jobs });
    render(data.jobs);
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
  // 纪要目录是纯本地配置,不走服务
  const { vm_client_root = "" } = await chrome.storage.local.get("vm_client_root");
  vmClientRoot = vm_client_root;
  $("pickRoot").value = vm_client_root;
}

function render(jobs) {
  const box = $("jobs");
  if (!jobs || !jobs.length) {
    box.innerHTML = '<div class="empty">还没有任务。打开一个视频页,点上面的「生成纪要」</div>';
    return;
  }
  box.textContent = "";
  for (const job of jobs) box.appendChild(jobCard(job));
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
  if (mName && !active) actions.appendChild(link("打开纪要", `${BASE}/file/${encodeURIComponent(mName)}.html`));
  if (mName && !active) actions.appendChild(button("复制 Markdown", () => copyMd(job)));
  if (job.log_tail) actions.appendChild(button("看日志", () => toggleLog(card, job)));
  if (job.status === "error") actions.appendChild(button("重试", () => retryJob(job)));
  actions.appendChild(button(active ? "取消" : "删除", () => removeJob(job)));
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

async function copyMd(job) {
  try {
    const base = await getBase();
    const res = await fetch(`${base}/file/${encodeURIComponent(job.minutes.name)}.md`);
    await navigator.clipboard.writeText(await res.text());
  } catch (err) {
    alert("复制失败: " + err.message);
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

async function retryJob(job) {
  try {
    await api("/jobs/" + job.id + "/retry", { method: "POST" });
    refresh();
  } catch (err) {
    alert("重试失败: " + err.message);
  }
}

// 纪要目录纯本地:改输入框即存,提交任务时随请求带上
$("pickRoot").addEventListener("change", async () => {
  vmClientRoot = $("pickRoot").value.trim();
  await chrome.storage.local.set({ vm_client_root: vmClientRoot });
});

$("openDir").onclick = async () => {
  // 产物目录在服务机器上,studio 已把 ~/video-minutes 做成 SMB 共享,
  // Finder 地址直接指过去,点开就是产物目录
  const base = (BASE || "").replace(/^https?:\/\//, "").replace(/:\d+\/?$/, "");
  const url = `smb://${base}/video-minutes`;
  try {
    await chrome.tabs.create({ url });
    $("srv").textContent = `已打开 ${url}`;
  } catch {
    try {
      await navigator.clipboard.writeText(url);
      $("srv").textContent = `打不开,已复制:${url}`;
    } catch {
      $("srv").textContent = `纪要目录:${url}`;
    }
  }
};

$("clearJobs").onclick = async () => {
  if (!confirm("清空所有已结束的任务?进行中的不受影响。")) return;
  try {
    await api("/jobs", { method: "DELETE" });
    refresh();
  } catch (err) {
    alert("清空失败: " + err.message);
  }
};

$("go").onclick = async () => {
  const url = ($("url").value || "").trim() || $("url").dataset.tabUrl;
  if (!url || !/^https?:/.test(url)) return alert("先填一个视频地址");
  $("go").disabled = true;
  try {
    await postJSON("/jobs", { url, title: $("page").textContent, client_root: vmClientRoot });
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