const el = id => document.getElementById(id);
const platforms = {
  "www.bilibili.com": "B站", "www.douyin.com": "抖音", "www.xiaohongshu.com": "小红书",
  "www.doubao.com": "豆包", "www.youtube.com": "YouTube", "x.com": "X"
};
const captions = {
  active: "已连接", pending: "等待授权", blocked: "未授权", mismatch: "未验证",
  offline: "未连接", limited: "稍后重试", error: "连接失败"
};
let url = null;
let state;
let timer;
let busy = false;

async function current() {
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    const result = await chrome.tabs.sendMessage(tab.id, {action: "current"}, {frameId: 0});
    return result?.url || null;
  } catch {
    return null;
  }
}

async function request(action, data = {}) {
  try {
    return await chrome.runtime.sendMessage({action, ...data});
  } catch {
    return {ok: false, state: "error", text: "无法联系扩展，请重新打开弹窗。"};
  }
}

function render(result) {
  state = result.state;
  const active = state === "active";
  el("state").dataset.state = state;
  el("state").textContent = captions[state];
  el("hint").textContent = active ? "" : result.state === "pending"
    ? "请在电脑端核对浏览器标识 " + result.client + "，再点击「允许连接」。" : result.text;
  el("hint").hidden = active;
  el("send").hidden = !active;
  el("retry").hidden = active || state === "pending";
  el("retry").textContent = state === "blocked" ? "重新申请授权" : "立即重试";
  el("send").disabled = !active || !url;
  el("retry").disabled = false;
  if (!active) el("status").textContent = "";
  if (state !== "blocked") {
    const delay = state === "pending" ? 1500 : active ? 12000 : 4500;
    timer = setTimeout(() => update("status"), delay);
  }
}

async function update(action) {
  if (busy) return;
  busy = true;
  clearTimeout(timer);
  el("send").disabled = el("retry").disabled = true;
  const result = await request(action);
  busy = false;
  render(result);
}

el("retry").addEventListener("click", () => update(state === "blocked" ? "reapply" : "status"));

el("send").addEventListener("click", async () => {
  if (state !== "active" || !url || busy) return;
  busy = true;
  clearTimeout(timer);
  el("send").disabled = true;
  const latest = await current();
  if (latest !== url) {
    el("status").dataset.ok = "false";
    el("status").textContent = "页面已切换，请重新打开弹窗。";
    return;
  }
  const result = await request("send", {url});
  busy = false;
  if (result.state) render(result);
  if (!result.state || result.ok) {
    el("status").dataset.ok = String(result.ok);
    el("status").textContent = result.text;
  }
});

current().then(link => {
  url = link;
  el("platform").textContent = url ? platforms[new URL(url).hostname] : "";
  el("address").textContent = url || "请打开作品详情页。首次加载扩展后请刷新原有页面。";
  el("send").disabled = state !== "active" || !url || busy;
});
update("status");
