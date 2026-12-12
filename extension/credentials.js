/* Only loaded by the extension's service worker. No plaintext credentials in Chrome storage. */
const credentials = (() => {
  const codec = new TextEncoder();
  const encode = bytes => btoa(String.fromCharCode(...bytes));
  const decode = text => Uint8Array.from(atob(text), c => c.charCodeAt(0));
  const binding = codec.encode(chrome.runtime.id + "/wanxiang-connection-v1");
  const algorithm = iv => ({name: "AES-GCM", iv, additionalData: binding});
  let activeKey;

  async function entry(name, value) {
    const db = await new Promise((resolve, reject) => {
      const req = indexedDB.open("wanxiang", 1);
      req.onupgradeneeded = () => req.result.createObjectStore("vault");
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    try {
      return await new Promise((resolve, reject) => {
        const tx = db.transaction("vault", value ? "readwrite" : "readonly");
        const objectStore = tx.objectStore("vault");
        const op = value ? objectStore.put(value, name) : objectStore.get(name);
        tx.oncomplete = () => resolve(op.result);
        tx.onabort = () => reject(tx.error);
      });
    } finally {
      db.close();
    }
  }

  async function key() {
    if (!activeKey) activeKey = await entry("wrapping");
    if (!activeKey) {
      const fresh = await crypto.subtle.generateKey({name: "AES-GCM", length: 256}, false, ["encrypt", "decrypt"]);
      await entry("wrapping", fresh);
      activeKey = fresh;
    }
    return activeKey;
  }

  async function save(token, state) {
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const payload = codec.encode(JSON.stringify({token, state}));
    const data = await crypto.subtle.encrypt(algorithm(iv), await key(), payload);
    await entry("connection", {iv: encode(iv), sealed: encode(new Uint8Array(data))});
  }

  async function load() {
    const connection = await entry("connection");
    if (!connection) return null;
    try {
      const payload = await crypto.subtle.decrypt(algorithm(decode(connection.iv)), await key(),
                                                 decode(connection.sealed));
      const result = JSON.parse(new TextDecoder().decode(payload));
      if (/^[\w-]{43}$/.test(result.token) && ["pending", "active", "blocked"].includes(result.state))
        return result;
    } catch {
      // A failed integrity check requires a user-initiated fresh request.
    }
    return {state: "blocked"};
  }

  function random() {
    return encode(crypto.getRandomValues(new Uint8Array(32)))
      .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  async function id(token) {
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", codec.encode(token)));
    return Array.from(hash.slice(0, 12), b => b.toString(16).padStart(2, "0")).join("");
  }

  async function verify(token, challenge, proof) {
    if (typeof proof !== "string" || !/^[a-f0-9]{64}$/.test(proof)) return false;
    const signature = Uint8Array.from(proof.match(/../g), pair => parseInt(pair, 16));
    const mac = await crypto.subtle.importKey("raw", codec.encode(token), {name: "HMAC", hash: "SHA-256"},
                                             false, ["verify"]);
    return crypto.subtle.verify("HMAC", mac, signature, codec.encode(challenge));
  }
  return {load, save, random, id, verify};
})();
