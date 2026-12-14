// 插件与本机服务之间的薄封装:地址可改,失败时把原因带回界面
const DEFAULT_BASE = "http://127.0.0.1:8790";

async function getBase() {
  const { vm_base = DEFAULT_BASE } = await chrome.storage.local.get("vm_base");
  return (vm_base || DEFAULT_BASE).replace(/\/+$/, "");
}

async function api(path, init) {
  const base = await getBase();
  const res = await fetch(base + path, init);
  const text = await res.text();
  let data;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { raw: text };
  }
  if (!res.ok) throw new Error(data.error || `服务返回 ${res.status}`);
  return data;
}

const get = (path) => api(path);
const postJSON = (path, body) =>
  api(path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body || {}) });

async function minutesFile(name, kind) {
  const base = await getBase();
  return `${base}/file/${encodeURIComponent(name)}.${kind === "md" ? "md" : "html"}`;
}