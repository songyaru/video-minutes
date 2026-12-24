// 后台常驻三件事:右键菜单投递、定时拉任务表、跑完后弹通知

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "vm-add", title: "加入视频纪要队列", contexts: ["link", "video", "page"] });
  });
});

chrome.contextMenus.onClicked.addListener(async (info) => {
  const url = info.linkUrl || info.srcUrl || info.pageUrl;
  if (!url || !/^https?:/.test(url)) return;
  try {
    await submit(url, "");
  } catch (err) {
    notify("没提交成功", String(err.message || err), "");
  }
});

chrome.alarms.create("vm-poll", { periodInMinutes: 0.25 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "vm-poll") poll();
});
chrome.runtime.onStartup.addListener(() => chrome.alarms.create("vm-poll", { periodInMinutes: 0.25 }));

async function submit(url, title) {
  const data = await postJSON("/jobs", { url, title });
  await cacheJobs([data.job]);
  return data;
}

async function cacheJobs(jobs) {
  const { vm_jobs = [] } = await chrome.storage.local.get("vm_jobs");
  const byId = new Map(vm_jobs.map((j) => [j.id, j]));
  for (const job of jobs || []) byId.set(job.id, job);
  const list = [...byId.values()].sort((a, b) => (b.created_at || 0) - (a.created_at || 0)).slice(0, 100);
  await chrome.storage.local.set({ vm_jobs: list });
  return list;
}

async function poll() {
  let data;
  try {
    data = await get("/jobs");
  } catch {
    await chrome.storage.local.set({ vm_online: false });
    return;
  }
  await chrome.storage.local.set({ vm_online: true });
  const before = (await chrome.storage.local.get("vm_jobs")).vm_jobs || [];
  const prev = new Map(before.map((j) => [j.id, j]));
  const { vm_base } = await chrome.storage.local.get("vm_base");
  const base = (vm_base || "http://127.0.0.1:8790").replace(/\/+$/, "");
  for (const job of data.jobs || []) {
    const old = prev.get(job.id);
    if (old && old.status === "running" && job.status === "done") {
      const mName = (job.minutes || {}).name;
      notify("纪要生成好了", job.title || job.url, mName ? `${base}/file/${encodeURIComponent(mName)}/minutes.html` : "");
    }
    if (old && old.status === "running" && job.status === "error") {
      notify("这条没跑成", job.message || job.url, "");
    }
  }
  // 整份替换而不是合并:插件里删掉的任务不该再从缓存里冒出来
  await chrome.storage.local.set({ vm_jobs: data.jobs || [] });
  badge();
}

function badge() {
  chrome.storage.local.get("vm_jobs").then(({ vm_jobs = [] }) => {
    const active = vm_jobs.filter((j) => j.status === "queued" || j.status === "running").length;
    chrome.action.setBadgeBackgroundColor({ color: "#266ef1" });
    chrome.action.setBadgeText({ text: active ? String(active) : "" });
  });
}

// 通知目标存 storage 而不是内存 Map:service worker 休眠重启后点通知依然能打开
chrome.notifications.onClicked.addListener(async (id) => {
  const { vm_notify = {} } = await chrome.storage.local.get("vm_notify");
  const url = vm_notify[id];
  if (!url) return;
  delete vm_notify[id];
  await chrome.storage.local.set({ vm_notify });
  chrome.tabs.create({ url });
  chrome.notifications.clear(id);
});

function notify(title, message, htmlUrl) {
  const id = `${Date.now()}-${Math.floor(Math.random() * 1e6)}`;
  const create = () =>
    chrome.notifications.create(id, {
      type: "basic",
      iconUrl: "icons/icon128.png",
      title,
      message: (message || "").slice(0, 200),
      requireInteraction: false,
    });
  if (htmlUrl) {
    chrome.storage.local.get("vm_notify").then(({ vm_notify = {} }) => {
      vm_notify[id] = htmlUrl;
      chrome.storage.local.set({ vm_notify }).then(create);
    });
  } else {
    create();
  }
}