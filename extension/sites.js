/* Keep aligned with app.extension_host.canonical_url. Never relay arbitrary query parameters. */
globalThis.workLink = function workLink(raw) {
  if (typeof raw !== "string" || raw.length > 3072 || !raw.startsWith("https://") ||
      /[\x00-\x20\x7f\\]/.test(raw)) return null;
  let u;
  try { u = new URL(raw); } catch { return null; }
  if (u.username || u.password || u.port || raw.slice(8).split(/[/?#]/, 1)[0].toLowerCase() !== u.host)
    return null;
  const path = u.pathname.replace(/\/$/, "");
  const field = (name, pattern) => {
    const values = u.searchParams.getAll(name);
    return values.length === 1 && pattern.test(values[0]) ? values[0] : null;
  };
  switch (u.hostname) {
    case "www.bilibili.com": {
      if (!/^\/video\/(BV[0-9A-Za-z]{10}|av[0-9]{1,20})$/.test(path)) break;
      const part = field("p", /^[1-9][0-9]{0,4}$/);
      if (u.searchParams.has("p") && !part) break;
      return u.origin + path + (part ? "?p=" + part : "");
    }
    case "www.douyin.com": {
      if (/^\/(video|note)\/[0-9]{12,22}$/.test(path)) return u.origin + path;
      const modal = field("modal_id", /^[0-9]{12,22}$/);
      if (modal) return u.origin + "/video/" + modal;
      break;
    }
    case "www.xiaohongshu.com": {
      const item = path.match(/^\/(?:explore|discovery\/item|search_result)\/([0-9a-fA-F]{24})$/);
      if (item) return u.origin + "/explore/" + item[1];
      break;
    }
    case "www.doubao.com": {
      if (/^\/(thread|s)\/[A-Za-z0-9_-]{1,128}$/.test(path)) return u.origin + path;
      const id = field("video_id", /^[A-Za-z0-9_-]{1,128}$/);
      const share = field("share_id", /^[A-Za-z0-9_-]{1,128}$/);
      if (path === "/video-sharing" && id)
        return u.origin + "/video-sharing?video_id=" + id + (share ? "&share_id=" + share : "");
      break;
    }
    case "www.youtube.com": {
      const id = path === "/watch" ? field("v", /^[a-zA-Z0-9_-]{11}$/)
                                : path.match(/^\/(?:shorts|live)\/([a-zA-Z0-9_-]{11})$/)?.[1];
      if (id) return u.origin + "/watch?v=" + id;
      break;
    }
    case "x.com":
      if (/^\/(?:[A-Za-z0-9_]{1,15}|i\/web)\/status\/[0-9]{1,22}(?:\/(?:video|photo)\/[0-9])?$/.test(path))
        return u.origin + path.replace(/\/(?:video|photo)\/[0-9]$/, "");
  }
  return null;
};
