import { readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

export const version = '0.2.2-rc.5';

export function patchInstallation(root) {
  const packages = join(root, 'node_modules', '@deepseek-ai');
  function checked(name) {
    const entry = join(packages, name);
    if (realpathSync(entry) !== entry || JSON.parse(readFileSync(join(entry, 'package.json'))).version !== version) {
      throw new Error(`Expected a private copy of ${name}@${version}`);
    }
    return entry;
  }
  function change(name, replacements) {
    const entry = checked(name);
    const file = join(entry, 'lib', 'index.js');
    if (realpathSync(file) !== file) throw new Error(`Expected a private bundle for ${name}`);
    const input = readFileSync(file, 'utf8');
    let output = input;
    for (const [before, after] of replacements) {
      if (output.includes(after)) continue;
      if (output.split(before).length !== 2) throw new Error(`Unexpected bundle for ${name}`);
      output = output.replace(before, after);
    }
    if (output !== input) writeFileSync(file, output);
  }

  const dsh = checked('dsh');
  change('dsh-host-webserver', [
    ['const handle = async (req, res) => {', `const handle = async (req, res) => {
      if (!innogradProxyRequest(req)) {
        res.writeHead(403);
        res.end();
        return;
      }`],
    ['this.server.on("upgrade", (req, socket, head) => {', `this.server.on("upgrade", (req, socket, head) => {
      if (!innogradProxyRequest(req)) return socket.destroy();`],
  ]);
  change('dsh-host-webserver', [[
    '//#endregion\nexport {', `//#endregion
function innogradProxyRequest(req) {
  const expected = process.env.INNOGRAD_DSH_WEB_KEY;
  const supplied = req.headers['x-innograd-dsh-proxy'];
  if (!expected || supplied !== expected) return false;
  return true;
}
export {`,
  ]]);
  change('dsh-client-connection', [[
    'isAuthenticated(request, secure = false) {',
    `isAuthenticated(request, secure = false) {
      const headers = request.headers;
      const key = typeof headers.get === 'function' ? headers.get('x-innograd-dsh-proxy') : headers['x-innograd-dsh-proxy'];
      if (process.env.INNOGRAD_DSH_WEB_KEY && key === process.env.INNOGRAD_DSH_WEB_KEY) return true;`,
  ]]);
  change('dsh-llm', [[
    'iterator = dispatch(this.forAdapter(projectedOptions, adapter))[Symbol.asyncIterator]();',
    `if (projectedOptions.provider !== 'innograd-gateway') throw new Error('InnoGrad teacher model route is required');
      iterator = dispatch(this.forAdapter(projectedOptions, adapter))[Symbol.asyncIterator]();`,
  ]]);
  change('dsh-tools', [[
    'checkGuards(exec) {', `checkGuards(exec) {
      if (!/^(?:mcp__teacher__)?(?:query_papers|summarize_papers|list_papers|get_student_portrait|list_software_copyrights|list_research_projects|list_competitions|list_academic_exchanges|summarize_scholarships|list_scholarships)$/.test(exec.name)) {
        return { reason: 'Only InnoGrad teacher queries are available' };
      }`,
  ]]);
  return join(dsh, 'lib', 'bin.js');
}
