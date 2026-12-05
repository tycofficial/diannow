import http from 'node:http';
import { pathToFileURL } from 'node:url';
import worker from '../dist/server/index.js';

// This store is for a single signaling process. Established WebRTC peers send media independently.
export class SignalingStore {
  entries = new Map();
  listeners = new Map();
  waiterCount = 0;

  clean() {
    const now = Date.now();
    for (const [key, entry] of this.entries) if (entry.expires <= now) this.entries.delete(key);
  }
  async get(key) {
    const entry = this.entries.get(key);
    if (!entry || entry.expires <= Date.now()) return null;
    return { json: async () => JSON.parse(entry.value) };
  }
  async put(key, value) {
    this.clean();
    const pending = key.startsWith('rtc/pending/');
    // Reserve reply capacity while the pending queue is full.
    if (!this.entries.has(key) && this.entries.size >= (pending ? 128 : 256)) {
      throw new RangeError('Signaling queue is full');
    }
    this.entries.set(key, { value, expires: Date.now() + 60000 });
    const listeners = this.listeners.get(pending ? 'pending' : key);
    if (listeners) for (const notify of [...listeners]) notify();
  }
  async delete(key) { this.entries.delete(key); }
  async list({prefix, limit, cursor}) {
    this.clean();
    const keys = [...this.entries.keys()].filter(key => key.startsWith(prefix) && (!cursor || key > cursor)).sort();
    const page = keys.slice(0, limit);
    return {objects: page.map(key => ({key})), truncated: keys.length > limit, cursor: page.at(-1)};
  }
  waitFor(key, ms, signal) {
    const available = key === 'pending'
      ? [...this.entries.keys()].some(k => k.startsWith('rtc/pending/'))
      : this.entries.has(key);
    if (available || signal?.aborted) return Promise.resolve();
    if (this.waiterCount >= 128) throw new RangeError('Too many waiting peers');
    return new Promise(resolve => {
      const listeners = this.listeners.get(key) || new Set();
      const finish = () => {
        clearTimeout(timer);
        signal?.removeEventListener('abort', finish);
        if (!listeners.delete(finish)) return;
        this.waiterCount--;
        if (listeners.size === 0) this.listeners.delete(key);
        resolve();
      };
      const timer = setTimeout(finish, ms);
      listeners.add(finish);
      this.listeners.set(key, listeners);
      this.waiterCount++;
      signal?.addEventListener('abort', finish, {once:true});
    });
  }
}

export function createSignalingServer(config) {
  const origin = new URL(config.PUBLIC_ORIGIN);
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(origin.hostname);
  if (origin.href !== origin.origin + '/' || (origin.protocol !== 'https:' && !(loopback && origin.protocol === 'http:'))) {
    throw new Error('PUBLIC_ORIGIN must be the HTTPS origin of this server (HTTP is supported on loopback for testing).');
  }
  if (![config.AGENT_KEY_SHA256, config.VIEWER_KEY_SHA256].every(key => /^[a-f0-9]{64}$/.test(key || ''))
        || config.AGENT_KEY_SHA256 === config.VIEWER_KEY_SHA256) {
    throw new Error('Set distinct agent and viewer key SHA-256 digests before starting the server.');
  }
  const env = {...config, FRONTEND_ORIGINS: config.FRONTEND_ORIGINS || origin.origin, BUCKET: new SignalingStore()};
  return http.createServer(async (req, res) => {
    const controller = new AbortController();
    res.once('close', () => controller.abort());
    try {
      if (!req.url.startsWith('/') || req.url.startsWith('//')) { res.writeHead(400).end(); return; }
      const url = new URL(req.url, origin);
      if (url.origin !== origin.origin) { res.writeHead(400).end(); return; }
      const chunks = [];
      let length = 0;
      for await (const chunk of req) {
        length += chunk.length;
        if (length > 100000) { res.writeHead(413).end(); return; }
        chunks.push(chunk);
      }
      const headers = new Headers();
      for (const name of ['origin','authorization','x-agent-key','content-type']) {
        const value = req.headers[name];
        if (typeof value === 'string') headers.set(name, value);
      }
      const request = new Request(url, {method:req.method, headers, signal:controller.signal,
        ...(length ? {body:Buffer.concat(chunks)} : {})});
      const response = await worker.fetch(request, env);
      if (!res.destroyed) {
        res.writeHead(response.status, Object.fromEntries(response.headers));
        res.end(Buffer.from(await response.arrayBuffer()));
      }
    } catch (error) {
      if (!res.headersSent && !res.destroyed) res.writeHead(error instanceof RangeError ? 503 : 500).end();
    }
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const server = createSignalingServer(process.env);
  server.listen(Number(process.env.PORT || 8080), process.env.HOST || '127.0.0.1', () => {
    console.log('DIANNOW signaling is ready.');
  });
}
