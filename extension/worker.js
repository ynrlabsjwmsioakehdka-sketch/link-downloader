importScripts("sites.js", "credentials.js");

const popup = chrome.runtime.getURL("popup.html");
const menuId = "send-work";
const alarm = "wanxiang-reconnect";
const base = "http://127.0.0.1:18766/v1/";
const domains = chrome.runtime.getManifest().content_scripts[0].matches;
const invalid = {ok: false, text: "请打开受支持的作品详情页"};
const offline = {ok: false, state: "offline", text: "请启动万象下载器，在设置中开启「浏览器扩展」。"};
const waiting = {ok: false, state: "pending", text: "请在电脑端的授权提示中选择允许。"};
const blocked = {ok: false, state: "blocked", text: "连接未获授权或已被撤销。需要时可重新申请。"};
const mismatch = {ok: false, state: "mismatch", text: "未能确认客户端身份。请检查万象下载器版本与本机连接。"};
const limited = {ok: false, state: "limited", text: "操作过于频繁，请稍后重试。"};
const storageError = {ok: false, state: "error", text: "无法使用扩展的本地安全存储，请检查浏览器设置。"};

async function post(endpoint, data, token) {
  try {
    const headers = {"Content-Type": "application/json"};
    if (token) headers.Authorization = "Bearer " + token;
    return await fetch(base + endpoint, {
      method: "POST", cache: "no-store", credentials: "omit", redirect: "error",
      referrerPolicy: "no-referrer", signal: AbortSignal.timeout(3500), headers,
      body: JSON.stringify(data)
    });
  } catch {
    return null;
  }
}

async function deny(token) {
  await credentials.save(token, "blocked");
  return blocked;
}

// Fresh credentials are sent for initial enrollment only. No state transition resubmits a stored secret.
async function enroll(token, url) {
  await credentials.save(token, "pending");
  const response = await post("authorize", {token});
  if (!response) return offline;
  if (response.status === 202) return {...waiting, client: (await credentials.id(token)).slice(0, 8)};
  if (response.status === 204) return connect(url);
  if (response.status === 403) return deny(token);
  if (response.status === 429) return limited;
  return mismatch;
}

async function connect(url, reapply = false) {
  const record = await credentials.load();
  if (record?.state === "blocked") {
    if (!reapply) return blocked;
    return enroll(credentials.random());
  }
  const token = record?.token || credentials.random();
  const challenge = credentials.random();
  const client = await credentials.id(token);
  const response = await post("discover", {client, challenge});
  if (!response) return offline;
  if (response.status === 401) {
    if (record) return deny(token);
    return enroll(token, url);
  }
  if (response.status === 403) return deny(token);
  if (response.status === 202) return {...waiting, client: client.slice(0, 8)};
  if (response.status === 429) return limited;
  if (response.status !== 200 || !record) return mismatch;
  let proof;
  try {
    proof = (await response.json()).proof;
  } catch {
    return mismatch;
  }
  // Check the local service knows our secret before it can receive a Bearer header or work URL.
  if (!await credentials.verify(token, challenge, proof)) return mismatch;
  if (record.state !== "active") await credentials.save(token, "active");
  const result = url ? await post("link", {url}, token) : await post("pair", {}, token);
  if (!result) return offline;
  if (result.status === 403 || result.status === 401) return deny(token);
  if (result.status === 429) return limited;
  if (result.status === 422) return invalid;
  if (result.status !== (url ? 202 : 204)) return mismatch;
  return {ok: true, state: "active", text: url ? "已发送到万象下载器" : "已连接"};
}

// Serialize alarms, popup probes and user gestures. Never queue a URL across a session restart.
let queue = Promise.resolve();
function run(url, reapply) {
  queue = queue.then(() => connect(url, reapply)).catch(() => storageError);
  return queue;
}

function sendWork(raw) {
  const url = workLink(raw);
  return url ? run(url) : Promise.resolve(invalid);
}

function wake() {
  chrome.alarms.create(alarm, {periodInMinutes: 1});
  run();
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => chrome.contextMenus.create({
    id: menuId, title: "发送作品到万象下载器",
    contexts: ["page", "link", "video", "image"], documentUrlPatterns: domains
  }));
  wake();
});
chrome.runtime.onStartup.addListener(wake);
chrome.alarms.onAlarm.addListener(entry => {
  if (entry.name === alarm) run();
});

async function report(tabId, answer) {
  if (tabId === undefined) return;
  await chrome.action.setBadgeBackgroundColor({tabId, color: answer.ok ? "#2D7452" : "#B64425"});
  await chrome.action.setBadgeText({tabId, text: answer.ok ? "✓" : "!"});
  await chrome.action.setTitle({tabId, title: answer.text});
  try {
    await chrome.tabs.sendMessage(tabId, {action: "result", result: answer}, {frameId: 0});
  } catch { /* The tab may predate extension installation. */ }
  setTimeout(() => chrome.action.setBadgeText({tabId, text: ""}).catch(() => {}), 3000);
}

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId !== menuId || info.frameId > 0) return;
  sendWork(info.linkUrl || info.pageUrl).then(result => report(tab?.id, result)).catch(() => {});
});

async function receive(message, sender) {
  if (sender.id !== chrome.runtime.id) return invalid;
  if (sender.url === popup) {
    if (message.action === "status") return run();
    if (message.action === "reapply") return run(undefined, true);
    if (message.action === "send") return sendWork(message.url);
  } else if (message.action === "button" && sender.tab && sender.frameId === 0) {
    const url = workLink(message.url);
    if (url && new URL(url).origin === sender.origin && workLink(sender.url) === url)
      return sendWork(url);
  }
  return invalid;
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  receive(message, sender).then(respond).catch(() => respond(offline));
  return true;
});
