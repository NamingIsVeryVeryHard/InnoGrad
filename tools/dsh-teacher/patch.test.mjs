import assert from 'node:assert/strict';
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

const previousGuard = `
      if (!/^(?:mcp__teacher__)?(?:list_papers|retired_tool)$/.test(exec.name)) {
        return { reason: 'Only InnoGrad teacher queries are available' };
      }`;

for (const [scenario, previous] of [['fresh install', ''], ['upgrade', previousGuard.repeat(2)]]) {
  test(`standalone DSH patch allows only current teacher tools after ${scenario}`, async t => {
    const root = await mkdtemp(join(tmpdir(), 'teacher-dsh-'));
    t.after(() => rm(root, { recursive: true, force: true }));
    const patch = join(root, 'patch.mjs');
    await copyFile(new URL('./patch.mjs', import.meta.url), patch);
    const { patchInstallation, version } = await import(patch);
    const packages = join(root, 'node_modules', '@deepseek-ai');
    const bundles = {
      dsh: '',
      'dsh-host-webserver': 'const handle = async (req, res) => {\nthis.server.on("upgrade", (req, socket, head) => {\n//#endregion\nexport {',
      'dsh-client-connection': 'isAuthenticated(request, secure = false) {',
      'dsh-llm': 'iterator = dispatch(this.forAdapter(projectedOptions, adapter))[Symbol.asyncIterator]();',
      'dsh-tools': `export default { checkGuards(exec) {${previous}
        return exec.denial;
      } };`,
    };
    for (const [name, source] of Object.entries(bundles)) {
      const directory = join(packages, name);
      await mkdir(join(directory, 'lib'), { recursive: true });
      await writeFile(join(directory, 'package.json'), JSON.stringify({ version, type: 'module' }));
      await writeFile(join(directory, 'lib', 'index.js'), source);
    }
    const tools = join(packages, 'dsh-tools', 'lib', 'index.js');
    patchInstallation(root);
    const patched = await readFile(tools, 'utf8');
    patchInstallation(root);
    assert.equal(await readFile(tools, 'utf8'), patched);
    const { default: guard } = await import(tools);
    for (const name of ['query_papers', 'mcp__teacher__query_papers', 'list_papers', 'mcp__teacher__list_papers']) {
      assert.equal(guard.checkGuards({ name }), undefined, name);
      assert.equal(guard.checkGuards({ name, denial: 'other restriction' }), 'other restriction');
    }
    for (const name of ['retired_tool', 'mcp__teacher__retired_tool', 'mcp__other__list_papers', 'list_papers_extra', 'bash', ['list_papers']]) {
      assert.ok(guard.checkGuards({ name })?.reason, String(name));
    }
  });
}
