import json
import os
import re
import sqlite3


MCP_PATH = "/api/v1/teacher-agent/mcp"
TURN_PATH = re.compile(r"/api/v1/teacher-agent/conversations/[^/]+/turns")


def run_id(data):
    value = data.get("query_run_id") if isinstance(data, dict) else None
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]+", value) else None


class ReceiptTrace:
    def __init__(self, output, invalid_receipt, suite='paper'):
        self.suite = suite
        self.output = output
        self.invalid_receipt = invalid_receipt
        self.calls = 0
        self.paper_calls = 0
        self.injected = False
        self.receipts = 0
        self.query_turns = 0
        self.turns = []
        self.tags = {}
        self.pending = []
        self.abandoned = set()
        self.committed = set()
        self.valid = True

    def tag(self, identifier):
        return self.tags.setdefault(identifier, f"run-{len(self.tags) + 1}")

    def emit(self, event, **fields):
        with (self.output / "trace.jsonl").open("a", encoding="utf-8") as stream:
            print(json.dumps({"event": event, **fields}), file=stream)

    def mcp(self, request, packet, status):
        from app.teacher_agent.mcp_tools import TOOL_NAMES

        if request.get('method') == 'tools/list':
            self.emit('tools', tools=packet.get('result', {}).get('tools', []))
        if request.get("method") != "tools/call":
            return False
        self.calls += 1
        self.paper_calls += request['params']['name'] in {'query_papers', 'summarize_papers', 'list_papers'}
        receipt = packet.get("result") or {}
        data = receipt.get("structuredContent") or {}
        identifier = run_id(data)
        valid = (status == 200 and request["params"]["name"] in TOOL_NAMES
                 and packet.get("id") == request.get("id") and "error" not in packet)
        success = valid and receipt.get("isError") is False
        query = success and data.get("code") is None and identifier is not None
        clarification = success and data.get("code") == "CLARIFICATION_NEEDED" and "query_run_id" not in data
        retry = valid and receipt.get("isError") is True and data.get("code") == "RETRYABLE_TOOL_INPUT"
        self.valid &= query or retry or clarification
        inject = query and self.invalid_receipt and not self.injected
        if inject:
            self.injected = True
            self.abandoned.add(identifier)
            receipt.update(structuredContent={}, content=[{"type": "text", "text": "{}"}])
        elif query:
            if data.get('run') == 'r1' and self.pending:
                self.emit('attempt_restarted', abandoned=[self.tag(value) for value in self.pending])
                self.abandoned.update(self.pending)
                self.pending.clear()
            self.valid &= data.get('run') == f'r{len(self.pending) + 1}'
            self.receipts += 1
            self.pending.append(identifier)
        self.emit("mcp_response", status=status, query=query, retry=retry, receipt_injected=inject,
                  tool=request['params']['name'], arguments=request['params'].get('arguments', {}),
                  data=receipt.get('structuredContent'),
                  clarification=clarification, run_tag=self.tag(identifier) if query else None)
        return inject

    def turn(self, request, packet, status):
        natural = request.get("input", {}).get("mode") == "natural_language"
        identifiers = [run_id(result) for result in packet.get("results", [])]
        if natural and status == 200:
            self.query_turns += 1
            if identifiers:
                self.valid &= all(identifiers) and run_id(packet.get('result')) in identifiers
            else:
                chat = self.suite == 'rpc' and len(self.turns) in (2, 3)
                self.valid &= (self.suite == 'agent' or chat) and bool(packet.get('turn', {}).get('messages'))
            self.valid &= self.pending == identifiers == packet.get('turn', {}).get('run_ids')
            self.committed.update(identifiers)
        elif natural:
            self.abandoned.update(self.pending)
        if natural:
            self.pending.clear()
        self.turns.append((status, packet.get("code")))
        self.emit("turn_http", status=status, natural_language=natural,
                  invalid_output=packet.get("code") == "INVALID_PLANNER_OUTPUT",
                  run_tags=[self.tag(value) for value in identifiers if value])

    def verify_database(self, db_path):
        with sqlite3.connect(db_path) as connection:
            saved = {row[0] for row in connection.execute('SELECT id FROM query_run')}
            def contains_literal(value):
                if isinstance(value, list):
                    return any(map(contains_literal, value))
                return isinstance(value, dict) and (
                    'text' in value or value.get('component') == 'Followup' or any(map(contains_literal, value.values()))
                )

            no_literal = all(
                not contains_literal(turn.get('messages')) and not contains_literal(turn.get('answer'))
                for row in connection.execute('SELECT turns_json FROM query_conversation')
                for turn in json.loads(row[0])
            )
            self.emit('no_literal_or_followup_in_index', valid=no_literal)
        valid = self.committed <= saved and self.abandoned.isdisjoint(saved) and no_literal
        self.valid &= valid
        self.emit('query_storage', committed=len(self.committed), abandoned=len(self.abandoned), valid=valid)

    def verify(self):
        expected = 3 if os.getenv("VISUAL_LIVE_SCREENSHOTS") else 6
        if self.invalid_receipt:
            passed = self.valid and self.injected and not self.receipts and self.turns == [(502, "INVALID_PLANNER_OUTPUT")]
        elif self.suite == 'rpc':
            passed = (self.valid and not self.pending and self.query_turns == 3 and self.receipts > 0
                      and self.turns == [(200, None), (409, "TURN_CANCELLED"), (200, None), (200, None)])
        elif self.suite == 'agent':
            rows = self.output / 'turns.jsonl'
            completed = [json.loads(line) for line in rows.read_text().splitlines()] if rows.exists() else []
            expected = sum(row['action'] == 'send' for row in completed)
            passed = (self.valid and not self.pending and expected > 0 and self.query_turns == expected
                      and len(self.turns) == expected and all(status == 200 for status, _ in self.turns))
        else:
            passed = (self.valid and not self.pending and self.query_turns == expected
                      and len(self.turns) == expected and all(status == 200 for status, _ in self.turns))
        summary = {"mcp_calls": self.calls, "query_receipts": self.receipts, "turns": len(self.turns),
                   "query_turns": self.query_turns, "receipt_injected": self.injected, "passed": passed}
        (self.output / "trace-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(json.dumps(summary), flush=True)
        return passed


class BoundaryCapture:
    def __init__(self, app, trace):
        self.app = app
        self.trace = trace

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or scope["method"] != "POST"
                or not (scope["path"] == MCP_PATH or TURN_PATH.fullmatch(scope["path"]))):
            return await self.app(scope, receive, send)
        request = bytearray()
        response = bytearray()
        start = None

        async def observe_request():
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get('body', b'')
                marker = self.trace.output / 'inject-invalid-input'
                if scope['path'] == MCP_PATH and marker.exists() and not request and not message.get('more_body'):
                    payload = json.loads(chunk)
                    if payload.get('method') == 'tools/call':
                        marker.unlink()
                        args = payload['params'].setdefault('arguments', {})
                        self.trace.emit('input_fault', original=dict(args))
                        args['invalid_parameter'] = True
                        chunk = json.dumps(payload).encode()
                        message = {**message, 'body': chunk}
                request.extend(chunk)
            return message

        async def observe_response(message):
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
                return
            if message["type"] != "http.response.body":
                return await send(message)
            response.extend(message.get("body", b""))
            if message.get("more_body"):
                return
            body = bytes(response)
            if request:
                payload = json.loads(request)
                packet = json.loads(body) if body else {}
                if scope["path"] != MCP_PATH:
                    self.trace.turn(payload, packet, start["status"])
                elif self.trace.mcp(payload, packet, start["status"]):
                    body = json.dumps(packet).encode()
                    headers = [(k, v) for k, v in start["headers"] if k != b"content-length"]
                    start = {**start, "headers": headers + [(b"content-length", str(len(body)).encode())]}
            await send(start)
            await send({**message, "body": body})

        await self.app(scope, observe_request, observe_response)
