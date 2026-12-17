import assert from "node:assert/strict";
import { copyFile, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

const extension = new URL("../../skills/teacher-query-planner/extensions/teacher-query-planner.ts", import.meta.url);
const endpoint = "https://teacher.example/api/v1/teacher-agent/mcp";
const schema = { type: "object", properties: { spec: { type: "object" } }, required: ["spec"] };
const catalog = [{ name: "query_papers", description: "查询论文", inputSchema: schema }];
const receipt = { query_run_id: "test_run", run: "r1" };
const result = { content: [{ type: "text", text: "untrusted" }], structuredContent: receipt, isError: false };
const packet = { jsonrpc: "2.0", id: "call1", result };

async function fixture(t, tools = catalog, url = endpoint) {
	const root = await mkdtemp(join(tmpdir(), "teacher-pi-test-"));
	t.after(() => rm(root, { recursive: true, force: true }));
	const agent = join(root, "agent");
	const grants = join(root, "grants");
	await mkdir(agent);
	await mkdir(grants);
	const standalone = join(root, "extension.ts");
	await copyFile(extension, standalone);
	const { default: register } = await import(standalone);
	await writeFile(join(agent, "tools.json"), JSON.stringify(tools));
	await writeFile(join(grants, "first.jsonl"), "turn_synthetic");
	t.mock.property(process, "env", { ...process.env, PI_CODING_AGENT_DIR: agent,
		TEACHER_AGENT_GRANT_DIR: grants, TEACHER_AGENT_MCP_URL: url });
	const hooks = new Map();
	const registered = new Map();
	const pi = {
		setActiveTools(names) { this.active = names; },
		on(name, handler) { hooks.set(name, handler); },
		registerTool(tool) { registered.set(tool.name, tool); },
	};
	register(pi);
	const context = file => ({ sessionManager: { getSessionFile: () => file } });
	const first = context(join(root, "first.jsonl"));
	const start = async (ctx = first) => {
		const event = { systemPromptOptions: { selectedTools: ["bash"], customPrompt: "teacher instructions" } };
		await hooks.get("before_agent_start")(event, ctx);
		assert.deepEqual(event.systemPromptOptions.selectedTools, pi.active);
		assert.equal(event.systemPromptOptions.forceSystemPrompt, "teacher instructions");
	};
	const call = (toolName, ctx = first) => hooks.get("tool_call")({ toolName }, ctx);
	const execute = (ctx = first, signal) => registered.get("query_papers").execute("call1", { spec: {} }, signal, undefined, ctx);
	return { pi, hooks, registered, first, context, start, call, execute, grants };
}

test("revision exposes neither local context nor tools", async t => {
	const { default: register } = await import(extension);
	t.mock.property(process, "env", { PI_CODING_AGENT_DIR: "/private" });
	let start;
	const pi = {
		on(name, handler) { assert.equal(name, "before_agent_start"); start = handler; },
		setActiveTools(tools) { assert.deepEqual(tools, []); },
	};
	register(pi);
	const options = { customPrompt: "answer only", cwd: "/private", selectedTools: ["read"] };
	await start({ systemPromptOptions: options });
	assert.equal(options.forceSystemPrompt, "answer only");
	assert.deepEqual(options.selectedTools, []);
});

test("native tools use the private catalog and forward only the bound call to the configured URL", async t => {
	const { pi, registered, start, call, execute } = await fixture(t);
	await start();
	assert.deepEqual(pi.active, ["query_papers"]);
	assert.deepEqual(registered.get("query_papers").parameters, schema);
	assert.equal(registered.get("query_papers").executionMode, "sequential");
	assert.equal(call("query_papers"), undefined);
	for (const name of ["mcp", "bash", "constructor", "list_papers"]) assert.equal(call(name).terminate, true);
	process.env.TEACHER_AGENT_MCP_URL = "https://other.example/";
	t.mock.method(globalThis, "fetch", async (url, options) => {
		assert.equal(url, endpoint);
		assert.equal(options.method, "POST");
		assert.equal(options.redirect, "error");
		assert.equal(options.headers.Authorization, "Bearer turn_synthetic");
		assert.ok(options.signal instanceof AbortSignal);
		assert.deepEqual(JSON.parse(options.body), { jsonrpc: "2.0", id: "call1", method: "tools/call",
			params: { name: "query_papers", arguments: { spec: {} }, _meta: { "pi-mcp-adapter/toolCallId": "call1" } } });
		return Response.json(packet);
	});
	assert.deepEqual(await execute(), { isError: false, details: receipt,
		content: [{ type: "text", text: JSON.stringify(receipt) }] });
});

test("authorization is single use, bound to the full session path and checked again on execution", async t => {
	const { pi, first, context, start, execute, call, hooks, grants } = await fixture(t);
	const fetch = t.mock.method(globalThis, "fetch", () => Response.json(packet));
	const other = context("/unrelated/first.jsonl");
	await start(other);
	assert.deepEqual(pi.active, []);
	await start();
	assert.equal(call("query_papers", other).terminate, true);
	await assert.rejects(execute(other));
	await hooks.get("agent_end")({}, first);
	await assert.rejects(execute());
	await start();
	assert.deepEqual(pi.active, []);
	await writeFile(join(grants, "first.jsonl"), "not_a_turn");
	await start();
	assert.deepEqual(pi.active, []);
	await assert.rejects(execute());
	assert.equal(fetch.mock.callCount(), 0);
});

test("session shutdown and caller cancellation interrupt pending requests", async t => {
	const { first, start, execute, hooks } = await fixture(t);
	await start();
	t.mock.method(globalThis, "fetch", (_, { signal }) => new Promise((_, reject) => {
		signal.addEventListener("abort", () => reject(signal.reason), { once: true });
	}));
	const controller = new AbortController();
	const pending = execute(first, controller.signal);
	controller.abort();
	await assert.rejects(pending);
	const deadline = new AbortController();
	t.mock.method(AbortSignal, "timeout", () => deadline.signal);
	const timed = execute();
	deadline.abort(new DOMException("Timed out", "TimeoutError"));
	await assert.rejects(timed, { name: "TimeoutError" });
	AbortSignal.timeout.mock.restore();
	const next = execute();
	await hooks.get("session_shutdown")({}, first);
	await assert.rejects(next);
	await assert.rejects(execute());
});

test("a URL with a query cannot override the configured MCP target", async t => {
	await assert.rejects(fixture(t, catalog, `${endpoint}?target=other`), /Invalid teacher MCP endpoint/);
});

test("only input errors and clarification receipts cross the boundary alongside successful queries", async t => {
	const { start, execute } = await fixture(t);
	await start();
	let reply;
	t.mock.method(globalThis, "fetch", () => reply);
	for (const [isError, details] of [[true, { code: "RETRYABLE_TOOL_INPUT", message: "invalid" }],
		[false, { code: "CLARIFICATION_NEEDED", clarification: {} }]]) {
		reply = Response.json({ ...packet, result: { ...result, isError, structuredContent: details } });
		assert.deepEqual(await execute(), { isError, details, content: [{ type: "text", text: JSON.stringify(details) }] });
	}
	for (const invalid of [{ id: 1 }, { jsonrpc: "1.0" }, { error: null }, { result: null },
		...[{ content: [] }, { content: [{ type: "text" }] }, { content: [{ type: "image", text: "x" }] },
			{ isError: 1 }, { isError: true }, { structuredContent: [] }, { structuredContent: { run: "r1" } },
			{ structuredContent: { code: "FORBIDDEN" }, isError: true },
			{ structuredContent: { ...receipt, code: "RETRYABLE_TOOL_INPUT" }, isError: true },
		].map(change => ({ result: { ...result, ...change } }))]) {
		reply = Response.json({ ...packet, ...invalid });
		await assert.rejects(execute());
	}
	for (reply of [Response.redirect(endpoint), Response.json(packet, { status: 403 }), new Response("invalid")]) {
		await assert.rejects(execute());
	}
});

for (const [label, bad] of Object.entries({ missing: null, duplicate: catalog[0],
	schema: { ...catalog[0], inputSchema: [] }, name: { ...catalog[0], name: "" } })) {
	test(`invalid catalog fails before registration (${label})`, async t => {
		await assert.rejects(fixture(t, [...catalog, bad]), /Invalid teacher tool catalog/);
	});
}
