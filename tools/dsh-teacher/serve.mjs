import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { mkdir, mkdtemp, realpath } from 'node:fs/promises';
import { createServer, request } from 'node:http';
import { createRequire } from 'node:module';
import { basename, join, relative, resolve } from 'node:path';
import { Readable } from 'node:stream';
import { fileURLToPath } from 'node:url';
import { patchInstallation } from './patch.mjs';

const local = '127.0.0.1';
const options = process.env;
const secret = () => randomBytes(32).toString('base64url');
const required = (name) => {
  if (!options[name]) throw new Error(`Missing ${name}`);
  return options[name];
};
const install = await realpath(required('DSH_TEACHER_INSTALL'));
const state = resolve(required('DSH_TEACHER_STATE'));
if (relative(install, state) === '' || relative(join(install, 'node_modules'), state).split('/')[0] !== '..') {
  throw new Error('Use a state directory outside node_modules');
}
const binary = patchInstallation(install);
const require = createRequire(join(install, 'package.json'));
const { WebSocket, WebSocketServer } = require('ws');
const app = new URL(required('INNOGRAD_ORIGIN'));
const provider = new URL(required('DSH_TEACHER_MODEL_URL'));
const teacherToken = required('INNOGRAD_TEACHER_TOKEN');
const modelKey = required('DSH_TEACHER_MODEL_KEY');
const model = required('DSH_TEACHER_MODEL');
const publicPort = Number(options.DSH_TEACHER_PORT ?? '18259');
const webOrigin = new URL(options.DSH_TEACHER_WEB_ORIGIN ?? `http://${local}:${publicPort}`);
if (![app, provider, webOrigin].every((url) => ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password)) {
  throw new Error('Use HTTP(S) endpoints without embedded credentials');
}
if (webOrigin.hostname !== app.hostname) throw new Error('InnoGrad and DSH Web must share the browser cookie hostname');
const patch = fileURLToPath(new URL('./profile.yml', import.meta.url));
const coachApi = new URL('/api/v1/teacher-agent/', app);
const wsServer = new WebSocketServer({ noServer: true });
await mkdir(state, { recursive: true, mode: 0o700 });

let active;
let pending = Promise.resolve();
const generations = new Set();
let stopping = false;

function coordinator(action) {
  const operation = pending.then(action);
  pending = operation.catch(() => {});
  return operation;
}

async function scope(token) {
  const result = await fetch(new URL('dsh-scope', coachApi), {
    headers: { authorization: `Bearer ${token}` },
    cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(3000),
  });
  if (!result.ok) throw new Error('InnoGrad authorization unavailable');
  const grant = await result.json();
  if (typeof grant.teacher_id !== 'string' || !['teacher', 'manager'].includes(grant.role)
      || !/^[a-f0-9]{64}$/.test(grant.scope)) throw new Error('Invalid authorization response');
  return JSON.stringify([grant.teacher_id, grant.role, grant.scope]);
}

function matchesSecret(value, expected) {
  if (typeof value !== 'string') return false;
  const supplied = Buffer.from(value);
  const required = Buffer.from(expected);
  return supplied.length === required.length && timingSafeEqual(supplied, required);
}

function signalWorker(generation, signal) {
  if (!generation.worker.pid) return;
  try {
    process.kill(-generation.worker.pid, signal);
  } catch (error) {
    if (error.code !== 'ESRCH') throw error;
  }
}

function revoke(generation) {
  if (!generation || generation.revoked.signal.aborted) return;
  generation.revoked.abort();
  if (!generation.exited) {
    signalWorker(generation, 'SIGTERM');
    const stop = setTimeout(() => signalWorker(generation, 'SIGKILL'), 5000);
    generation.worker.once('exit', () => clearTimeout(stop));
  }
  for (const socket of generation.sockets) socket.terminate();
  if (active === generation) active = undefined;
}

async function currentGrant() {
  try {
    const grant = await scope(teacherToken);
    if (active && active.grant !== grant) revoke(active);
    return grant;
  } catch (error) {
    revoke(active);
    throw error;
  }
}

async function browserGrant(req) {
  const value = req.headers.cookie?.split(';').map((part) => part.trim()).find((part) => part.startsWith('session='));
  const token = value?.slice(8);
  if (!token || !/^[\w-]+$/.test(token)) throw new Error('InnoGrad login required');
  if (matchesSecret(token, teacherToken)) return currentGrant();
  const [browser, current] = await Promise.all([scope(token), currentGrant()]);
  if (browser !== current) throw new Error('InnoGrad teacher does not match this instance');
  return current;
}

async function generationFor(req, create) {
  const grant = await browserGrant(req);
  if (!create) return active?.grant === grant ? active : undefined;
  return coordinator(async () => {
    if (stopping || grant !== await currentGrant()) throw new Error('InnoGrad authorization changed');
    if (active) return active;
    const directory = await mkdtemp(join(state, 'generation-'));
    const workspace = join(directory, 'workspace');
    await mkdir(workspace);
    const generation = {
      id: basename(directory), grant, key: secret(), revoked: new AbortController(),
      webKey: secret(), sockets: new Set(),
    };
    generation.worker = spawn(process.execPath, [binary, 'web', '--patch', patch, '--host', local, '--port', '0', '--no-open'], {
      cwd: workspace,
      detached: true,
      env: {
        PATH: options.PATH, LANG: options.LANG, TMPDIR: options.TMPDIR,
        DSH_HOME: join(directory, 'home'),
        HOME: directory,
        XDG_CONFIG_HOME: join(directory, 'config'),
        XDG_DATA_HOME: join(directory, 'data'),
        XDG_CACHE_HOME: join(directory, 'cache'),
        INNOGRAD_DSH_WORKSPACE: workspace,
        INNOGRAD_DSH_WEB_KEY: generation.webKey,
        INNOGRAD_DSH_MODEL: model,
        INNOGRAD_DSH_MODEL_KEY: generation.key,
        INNOGRAD_DSH_MODEL_URL: `http://${local}:${internal.address().port}/model`,
        INNOGRAD_DSH_MCP_KEY: generation.key,
        INNOGRAD_DSH_MCP_URL: `http://${local}:${internal.address().port}/mcp`,
      },
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    active = generation;
    generations.add(generation);
    generation.worker.once('exit', () => {
      generation.exited = true;
      revoke(generation);
      generations.delete(generation);
    });
    try {
      generation.port = await new Promise((resolve, reject) => {
        let output = '';
        const timeout = setTimeout(() => reject(new Error('DSH Web startup timed out')), 20000);
        generation.worker.stdout.setEncoding('utf8');
        generation.worker.stdout.on('data', (chunk) => {
          output = (output + chunk).slice(-4096);
          const port = output.match(/dsh web: http:\/\/127\.0\.0\.1:(\d+)\//)?.[1];
          if (port) {
            clearTimeout(timeout);
            resolve(Number(port));
          }
        });
        function failed() {
          clearTimeout(timeout);
          reject(new Error('DSH Web startup failed'));
        }
        generation.worker.once('error', failed);
        generation.worker.once('exit', failed);
      });
      if (await currentGrant() !== grant || generation.revoked.signal.aborted) throw new Error('InnoGrad authorization changed');
      return generation;
    } catch (error) {
      revoke(generation);
      throw error;
    }
  });
}

function respond(res, status, body = '', headers = {}) {
  res.writeHead(status, { 'content-type': 'text/plain; charset=utf-8', ...headers, 'cache-control': 'no-store' });
  res.end(body);
}

async function bodyOf(req) {
  const parts = [];
  let length = 0;
  for await (const part of req) {
    length += part.length;
    if (length > 16 * 1024 * 1024) throw new Error('Request exceeds maximum size');
    parts.push(part);
  }
  return Buffer.concat(parts);
}

async function authorizedGeneration(generation) {
  return generation && active === generation && !generation.revoked.signal.aborted
    && await currentGrant() === generation.grant && active === generation;
}

// Only the live generation can reach the model or the teacher MCP using its private key.
const internal = createServer(async (req, res) => {
  const generation = active;
  const auth = generation && `Bearer ${generation.key}`;
  try {
    if (req.method !== 'POST' || !matchesSecret(req.headers.authorization, auth ?? '') || !generation) {
      return respond(res, 403);
    }
    const viaModel = req.url === '/model/responses';
    if (!viaModel && req.url !== '/mcp') return respond(res, 404);
    const body = await bodyOf(req);
    if (viaModel) {
      const data = JSON.parse(body);
      if (data.model !== model || !Array.isArray(data.input) || data.previous_response_id != null || data.conversation != null) {
        return respond(res, 403);
      }
    }
    if (!await authorizedGeneration(generation)) return respond(res, 403);
    const upstream = await fetch(viaModel ? provider : new URL('mcp', coachApi), {
      method: 'POST', body, redirect: 'error',
      signal: generation.revoked.signal,
      headers: {
        authorization: `Bearer ${viaModel ? modelKey : teacherToken}`,
        'content-type': 'application/json',
        accept: viaModel ? 'text/event-stream' : 'application/json, text/event-stream',
        ...!viaModel && req.headers['mcp-protocol-version'] && { 'mcp-protocol-version': req.headers['mcp-protocol-version'] },
      },
    });
    if (!await authorizedGeneration(generation)) {
      await upstream.body?.cancel();
      return respond(res, 403);
    }
    res.writeHead(upstream.status, { 'content-type': upstream.headers.get('content-type') ?? 'application/json', 'cache-control': 'no-store' });
    if (!upstream.body) return res.end();
    const stream = Readable.fromWeb(upstream.body);
    res.on('close', () => stream.destroy());
    stream.on('error', () => res.destroy());
    stream.pipe(res);
  } catch {
    if (res.headersSent) res.destroy();
    else respond(res, 503, '{"error":"InnoGrad authorization or upstream unavailable"}', { 'content-type': 'application/json' });
  }
});
await new Promise((resolve) => internal.listen(0, local, resolve));

const appPaths = new Set([
  'session/list', 'session/search', 'session/create', 'session/prompt', 'session/selectModel',
  'session/modelCatalog', 'session/initializeDefaultModel', 'session/rename', 'session/cancel',
  'session/updateQueue', 'session/page', 'session/events', 'session/observeEvent', 'session/observeProjections',
  'session/state', 'session/observeState', 'session/wait', 'session/follow', 'session/projections', 'session/control',
  'session/canOpenWorkspacePath', 'session/workspaceDesktop',
  'workspace/initializeDefault', 'workspace/follow', 'workspace/rename', 'workspace/insertSessionBefore',
  'workspace/archiveSession', 'workspace/unarchiveSession', 'workspace/pinSession', 'workspace/unpinSession',
  'remoteAccess/follow', 'account/watch', 'settings/describe', 'credentials/describe', 'web/listProviders',
  'agentPresets/list', 'permissionPresets/catalog', 'commands/list', 'skills/list', 'job/list', 'schedule/catalog',
  '$events', '$events/result',
]);

function publicRoute(path) {
  if (path.startsWith('/api/')) return appPaths.has(path.slice(5));
  return path === '/' || path.startsWith('/assets/') || path.startsWith('/locales/')
    || path.startsWith('/plugins/') && path !== '/plugins/events'
    || ['/favicon.ico', '/favicon.svg', '/manifest.webmanifest'].includes(path);
}

function trustedBrowser(req) {
  return req.headers.host === webOrigin.host && (!req.headers.origin || req.headers.origin === webOrigin.origin);
}

function proxyHeaders(req, generation) {
  const host = `${local}:${generation.port}`;
  const headers = { host, 'x-innograd-dsh-proxy': generation.webKey };
  if (req.headers.origin) headers.origin = `http://${host}`;
  for (const field of ['accept', 'content-type']) {
    if (req.headers[field]) headers[field] = req.headers[field];
  }
  return headers;
}

function permittedRequest(method, packet) {
  const input = packet?.payload?.args?.request;
  if (method === 'session/create') {
    return input && input.cwd === undefined && (input.agentPreset === undefined || input.agentPreset === 'standard');
  }
  if (method === 'session/prompt') {
    return Array.isArray(input?.content) && input.content.every((item) => item?.type === 'text' && typeof item.text === 'string');
  }
  if (method === 'session/selectModel') {
    return input?.provider === 'innograd-gateway' && input.model === model;
  }
  return true;
}

function proxyRequest(req, generation, target, body) {
  return new Promise((resolve, reject) => {
    const upstream = request({ host: local, port: generation.port, path: target,
      headers: proxyHeaders(req, generation), method: req.method, signal: generation.revoked.signal }, resolve);
    upstream.once('error', reject);
    upstream.end(body);
  });
}

const generationScript = (id) => `<script>(() => {
  const id = ${JSON.stringify(id)};
  let checking = false;
  async function check() {
    if (checking) return;
    checking = true;
    try {
      const response = await fetch('/teacher-scope', { cache: 'no-store' });
      if (!response.ok) throw new Error();
      if (await response.text() === id) return;
      document.body.replaceChildren();
      location.replace('/');
    } catch {
      document.body.replaceChildren(document.createTextNode('教师授权不可用，请重新登录 InnoGrad 后刷新。'));
    } finally { checking = false; }
  }
  setInterval(check, 1000);
  addEventListener('pageshow', check);
  document.addEventListener('visibilitychange', check);
})();</script>`;

const browser = createServer(async (req, res) => {
  try {
    if (!trustedBrowser(req)) return respond(res, 403);
    const url = new URL(req.url, 'http://dsh.local');
    if (url.pathname === '/teacher-scope') {
      const generation = await generationFor(req, false);
      return respond(res, 200, generation?.id ?? '');
    }
    if (!publicRoute(url.pathname) || !['GET', 'HEAD', 'POST'].includes(req.method)) return respond(res, 404);
    const page = url.pathname === '/';
    const rpc = url.pathname.startsWith('/api/');
    if (rpc !== (req.method === 'POST')) return respond(res, 405);
    const generation = await generationFor(req, page);
    if (!generation?.port) return respond(res, 409);
    const body = rpc ? await bodyOf(req) : undefined;
    if (rpc && !permittedRequest(url.pathname.slice(5), JSON.parse(body))) return respond(res, 403);
    if (!await authorizedGeneration(generation)) return respond(res, 409);
    const upstream = await proxyRequest(req, generation, page ? '/' : url.pathname + url.search, body);
    const chunks = [];
    for await (const chunk of upstream) chunks.push(chunk);
    if (await browserGrant(req) !== generation.grant || active !== generation) return respond(res, 409);
    const content = Buffer.concat(chunks);
    const type = upstream.headers['content-type'] ?? 'application/octet-stream';
    const output = page && type.startsWith('text/html')
      ? content.toString('utf8').replace('</head>', generationScript(generation.id) + '</head>') : content;
    respond(res, upstream.statusCode, output, { 'content-type': type, 'referrer-policy': 'no-referrer' });
  } catch {
    respond(res, 403, 'InnoGrad 教师授权不可用。');
  }
});

browser.on('upgrade', async (req, socket, head) => {
  const onError = () => socket.destroy();
  socket.on('error', onError);
  try {
    if (!trustedBrowser(req) || req.url !== '/api/remote.mux') return socket.destroy();
    const generation = await generationFor(req, false);
    if (!generation?.port || socket.destroyed) return socket.destroy();
    const upstream = new WebSocket(`ws://${local}:${generation.port}${req.url}`, { headers: proxyHeaders(req, generation) });
    await new Promise((resolve, reject) => {
      upstream.once('open', resolve);
      upstream.once('error', reject);
      upstream.once('close', reject);
      socket.once('close', () => upstream.terminate());
    });
    if (!await authorizedGeneration(generation) || socket.destroyed) return upstream.terminate();
    wsServer.handleUpgrade(req, socket, head, (client) => {
      const close = () => { client.terminate(); upstream.terminate(); };
      generation.sockets.add(client);
      generation.sockets.add(upstream);
      client.on('close', () => { generation.sockets.delete(client); close(); });
      upstream.on('close', () => { generation.sockets.delete(upstream); close(); });
      client.on('error', close);
      upstream.on('error', close);
      function relay(from, to, checkEndpoint) {
        let queue = Promise.resolve();
        from.on('message', (data, binary) => {
          queue = queue.then(async () => {
            if (await browserGrant(req) !== generation.grant || active !== generation) return close();
            if (checkEndpoint) {
              const frame = JSON.parse(data);
              if (frame.type === 'open' && (!appPaths.has(frame.endpoint) || !permittedRequest(frame.endpoint, frame))) return close();
            }
            if (to.readyState === WebSocket.OPEN) to.send(data, { binary });
          }).catch(close);
        });
      }
      relay(client, upstream, true);
      relay(upstream, client, false);
    });
  } catch {
    socket.destroy();
  }
});

browser.listen(publicPort, local);
await once(browser, 'listening');
console.log(`InnoGrad DSH Web: http://${local}:${browser.address().port}/`);
const monitor = setInterval(() => { if (active) void currentGrant().catch(() => {}); }, 1000);
for (const signal of ['SIGTERM', 'SIGINT']) {
  process.once(signal, () => {
    stopping = true;
    clearInterval(monitor);
    for (const generation of generations) revoke(generation);
    browser.close();
    internal.close();
    browser.closeAllConnections();
    internal.closeAllConnections();
    wsServer.close();
    setTimeout(() => process.exit(0), 6000).unref();
  });
}
