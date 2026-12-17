import assert from "node:assert/strict";
import { copyFile, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
const extension = new URL("../../skills/teacher-query-planner/extensions/teacher-query-planner.ts", import.meta.url);

const endpoint = "https://teacher.example/api/v1/teacher-agent/mcp";
const query = { server: "innograd_teacher", tool: "query_papers", args: { spec: {} } };
const invalidArguments = {
	block: true,
	reason: "TEACHER_QUERY_ARGS_INVALID: args 必须是 JSON 对象或其 JSON 字符串。",
};

async function fixture(testContext) {
	const directory = await mkdtemp(join(tmpdir(), "teacher-mcp-test-"));
	testContext.after(() => rm(directory, { recursive: true, force: true }));
	const standalone = join(directory, "teacher-query-planner.ts");
	await copyFile(extension, standalone);
	const { default: register } = await import(standalone);
	const adapter = join(directory, "adapter.mjs");
	await writeFile(adapter, `
		export function registerMcpServer({ pi, name, definition }) {
			const registration = { name, definition, disposed: false, async dispose() { this.disposed = true; } };
			pi.registrations.push(registration);
			return registration;
		}
	`);
	await writeFile(join(directory, "first.jsonl"), "first-token", { mode: 0o600 });
	await writeFile(join(directory, "second.jsonl"), "second-token", { mode: 0o600 });
	testContext.mock.property(process, "env", {
		...process.env,
		TEACHER_AGENT_GRANT_DIR: directory,
		TEACHER_AGENT_MCP_URL: endpoint,
		TEACHER_AGENT_MCP_ADAPTER: adapter,
	});
	const hooks = new Map();
	const pi = {
		registrations: [],
		setActiveTools(names) { this.active = names; },
		on(name, handler) { hooks.set(name, handler); },
		registerTool() { assert.fail("the adapter already registers mcp"); },
	};
	register(pi);
	const sessionContext = name => ({ sessionManager: { getSessionFile: () => join("/sessions", name) } });
	const start = async ctx => {
		const event = { systemPromptOptions: { selectedTools: ["other"] } };
		await hooks.get("before_agent_start")(event, ctx);
		assert.deepEqual(event.systemPromptOptions.selectedTools, pi.active);
	};
	const call = (ctx, input = query, toolName = "mcp") => hooks.get("tool_call")({ toolName, input }, ctx);
	return { pi, hooks, sessionContext, start, call };
}

test("teacher MCP registration uses the originating session's grant and disposes it", async testContext => {
	const { pi, hooks, sessionContext, start, call } = await fixture(testContext);
	const first = sessionContext("first.jsonl");
	const second = sessionContext("second.jsonl");
	await start(first);
	assert.deepEqual(pi.active, ["mcp"]);
	assert.deepEqual(pi.registrations[0].definition, {
		url: endpoint, httpTransport: "streamable-http", lifecycle: "lazy",
		headers: { Authorization: "Bearer first-token" },
	});
	assert.equal(pi.registrations[0].name, "innograd_teacher");
	assert.equal(call(first), undefined);
	assert.equal(call(second).block, true);
	await start(second);
	assert.equal(pi.registrations[0].disposed, true);
	assert.equal(pi.registrations[1].definition.headers.Authorization, "Bearer second-token");
	assert.equal(call(first).block, true);
	await hooks.get("agent_end")({}, second);
	assert.equal(pi.registrations[1].disposed, true);
	assert.equal(call(second).block, true);
	await start(sessionContext("ungranted.jsonl"));
	assert.deepEqual(pi.active, []);
	assert.equal(pi.registrations.length, 2);
});

test("all nine flat tools forward only the supplied arguments within the granted turn", async testContext => {
	const { hooks, sessionContext, start, call } = await fixture(testContext);
	const session = sessionContext("first.jsonl");
	const other = sessionContext("second.jsonl");
	await start(session);
	const tools = {
		summarize_papers: { year: 2026, group_by: "grade" },
		list_papers: { subject: "student", page: 2 },
		get_student_portrait: { student_number: "00123" },
		list_software_copyrights: { registration_status: "registered" },
		list_research_projects: { student_role: "lead" },
		list_competitions: { award_level: "国家级一等奖" },
		list_academic_exchanges: { participation_mode: "talk" },
		summarize_scholarships: { group_by: "title" },
		list_scholarships: { task_id: null, subject: "application" },
	};
	for (const [tool, args] of Object.entries(tools)) {
		const input = { server: query.server, tool, args: JSON.stringify(args) };
		assert.equal(call(other, input).terminate, true);
		assert.equal(call(session, input), undefined);
		assert.deepEqual(input.args, args);
		assert.equal(call(session, input), undefined);
	}
	for (const tool of ["list_unknown", "summarize_competitions", "constructor", ["list_papers"]]) {
		assert.equal(call(session, { server: query.server, tool, args: {} }).terminate, true);
	}
	for (const args of [null, [], "[]", "null", "invalid"]) {
		assert.deepEqual(call(session, { ...query, tool: "list_papers", args }), invalidArguments);
	}
	await hooks.get("agent_end")({}, session);
	assert.equal(call(session, { ...query, tool: "list_papers", args: {} }).terminate, true);
});

test("teacher MCP tool hook denies foreign targets and lets the model repair inner arguments", async testContext => {
	const { pi, hooks, sessionContext, start, call } = await fixture(testContext);
	const session = sessionContext("first.jsonl");
	await start(session);
	for (const rejected of [
		{ ...query, server: "other" }, { ...query, tool: "other" },
		{ ...query, mode: "call" }, { server: query.server, tool: query.tool },
	]) {
		assert.equal(call(session, rejected).terminate, true);
	}
	assert.equal(call(session, query, "query_papers").terminate, true);
	assert.equal(call(session), undefined);
	for (const args of [
		null, [], '{"spec":{"page":NaN}}', '{"spec":', "{}", { year: 2026 },
		{ patch: {} }, '{"patch":{"set_filters":[]}}', '{"spec":{},"patch":{}}',
		{ spec: {}, extra: true }, { spec: {}, all_students: "true" }, { spec: null }, { spec: [] }, { spec: "{}" },
	]) {
		assert.deepEqual(call(session, { ...query, args }), invalidArguments);
	}
	const spec = { operation: "list", filters: [{ field: "degree", operator: "eq", value: "博士" }] };
	const input = { ...query, args: JSON.stringify({ spec }) };
	assert.equal(call(session, input), undefined);
	assert.deepEqual(input.args, { spec });
	const next = { ...query, args: { spec: {} } };
	assert.equal(call(session, next), undefined);
	assert.deepEqual(next.args, { spec: {} });
	assert.equal(call(session, { ...query, args: { spec, all_students: true } }), undefined);
	await hooks.get("session_shutdown")({}, session);
	assert.equal(pi.registrations[0].disposed, true);
});
