(() => {
  const host = document.createElement("div");
  host.setAttribute("data-wanxiang-link", "");
  const shadow = host.attachShadow({mode: "closed"});
  const style = document.createElement("style");
  style.textContent = [
    ":host{all:initial!important;position:fixed!important;z-index:2147483646!important;",
    "right:20px!important;bottom:18vh!important;width:40px!important;height:40px!important}",
    "button{display:flex;align-items:center;justify-content:center;position:absolute;right:0;bottom:0;",
    "height:40px;min-width:40px;border:1px solid #ffffff82;background:#262421;color:white;",
    "box-shadow:0 3px 14px #1815122b;border-radius:20px;padding:0 10px;cursor:pointer;",
    "font:500 13px/1.4 'Microsoft YaHei',sans-serif;white-space:nowrap}",
    "button:hover,button:focus-visible{background:#a84626}",
    "button:focus-visible{outline:3px solid #f09876;outline-offset:3px}",
    "button::before{content:'↓';font:bold 21px/1 sans-serif}",
    "button:hover::after,button:focus-visible::after{content:'发送到万象';margin-left:8px}",
    "output{position:absolute;right:0;bottom:49px;max-width:min(260px,80vw);width:max-content;",
    "padding:8px 12px;border-radius:10px;color:white;background:#262421;",
    "font:13px/1.5 'Microsoft YaHei',sans-serif;box-shadow:0 2px 12px #0002}",
    "output:empty{display:none}"
  ].join("");
  const button = document.createElement("button");
  button.type = "button";
  button.setAttribute("aria-label", "发送当前作品到万象下载器");
  const status = document.createElement("output");
  status.setAttribute("aria-live", "polite");
  shadow.append(style, button, status);
  let timer;
  function notify(answer) {
    status.textContent = answer.text;
    clearTimeout(timer);
    timer = setTimeout(() => { status.textContent = ""; }, 3000);
  }
  function update() {
    if (!workLink(location.href) || document.fullscreenElement || !chrome.runtime?.id) {
      host.remove();
      return;
    }
    if (!host.isConnected) document.documentElement.append(host);
  }
  button.addEventListener("click", async event => {
    if (!event.isTrusted || button.disabled) return;
    event.preventDefault();
    event.stopPropagation();
    const url = workLink(location.href);
    if (!url) return update();
    button.disabled = true;
    try {
      notify(await chrome.runtime.sendMessage({action: "button", url}));
    } catch {
      notify({text: "扩展已更新，请刷新页面"});
    } finally {
      button.disabled = false;
    }
  });
  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (sender.id !== chrome.runtime.id) return;
    if (message.action === "current") reply({url: workLink(location.href)});
    if (message.action === "result") {
      notify(message.result);
      reply({ok: true});
    }
  });
  window.addEventListener("pageshow", update);
  window.addEventListener("popstate", update);
  document.addEventListener("fullscreenchange", update);
  if (window.navigation) navigation.addEventListener("navigatesuccess", update);
  else setInterval(() => { if (!document.hidden) update(); }, 1200);
  update();
})();
