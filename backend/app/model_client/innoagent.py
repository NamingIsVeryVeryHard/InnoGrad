"""普通材料审核使用的 InnoAgent 工作区与 SSE 客户端。"""

import base64
import json
import logging
import time
from threading import Lock
from urllib.parse import quote
from uuid import uuid4

import httpx

SKILL = "submission-review"
INPUT_FILE = "review-input.json"
SCHEMA_FILE = "review-output-schema.json"
PERMISSION_FILE = ".pi/extensions/innoagent-review-permissions.json"
MAX_OUTPUT_BYTES = 1024 * 1024
_REVIEW_SLOT = Lock()
_LOG = logging.getLogger(__name__)


class InnoAgentError(Exception):
    """可向审核页公开的固定错误信息。"""


def _read_result(response, deadline):
    text = ""
    for line in response.iter_lines():
        if time.monotonic() >= deadline:
            raise httpx.ReadTimeout("InnoAgent 审核超时")
        if not line.startswith("data:") or line[5:].strip() == "[DONE]":
            continue
        envelope = json.loads(line[5:])
        event = envelope["event"]
        kind = event["type"]
        if kind == "text_start":
            text = ""
        elif kind == "text_delta":
            text += event["delta"]
            if len(text.encode()) > MAX_OUTPUT_BYTES:
                raise InnoAgentError("InnoAgent 审核报告过长")
        elif kind in {"permission_request", "question", "aborted", "error"}:
            raise InnoAgentError("InnoAgent 审核中断或需要交互")
        elif kind == "done" and event.get("persisted") is True:
            text = text.strip()
            if text.startswith("```json\n") and text.endswith("\n```"):
                text = text[len("```json\n") : -len("\n```")]
            return json.loads(text)
    raise InnoAgentError("InnoAgent 未确认审核完成")


class AgentClient:
    def __init__(self, client, timeout):
        self.client = client
        self.deadline = time.monotonic() + timeout

    def _timeout(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise httpx.ReadTimeout("InnoAgent 审核超时")
        return httpx.Timeout(remaining, connect=min(remaining, 10))

    def _request(self, method, path, *, cleanup=False, **kwargs):
        timeout = 10 if cleanup else self._timeout()
        response = self.client.request(method, path, timeout=timeout, **kwargs)
        if cleanup and method == "DELETE" and response.status_code == 404:
            return None
        response.raise_for_status()
        return None if method == "DELETE" else response.json()

    def _remove_session(self, session_id):
        session_path = quote(session_id, safe="")
        for attempt in range(3):
            try:
                self._request("DELETE", f"/api/sessions/{session_path}", cleanup=True)
                return
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 409 or attempt == 2:
                    raise
                if attempt == 0:
                    status = self._request(
                        "GET", f"/api/chat/status/{session_path}", cleanup=True
                    ).get("stream")
                    if status and status.get("turnId"):
                        turn = quote(status["turnId"], safe="")
                        self._request(
                            "POST",
                            f"/api/chat/{session_path}/{turn}/abort",
                            cleanup=True,
                        )
                time.sleep(0.2)

    def _cleanup(self, session_id, workspace_id):
        succeeded = True
        if session_id:
            try:
                self._remove_session(session_id)
            except (httpx.HTTPError, ValueError, KeyError):
                _LOG.warning("InnoAgent 审核会话清理失败")
                succeeded = False
        if workspace_id:
            try:
                path = quote(workspace_id, safe="")
                self._request(
                    "DELETE", f"/api/workspaces/{path}?removeFiles=1", cleanup=True
                )
            except httpx.HTTPError:
                _LOG.warning("InnoAgent 审核工作区清理失败")
                succeeded = False
        return succeeded

    def review(self, instruction, payload):
        workspace_id = session_id = None
        try:
            workspace = self._request(
                "POST",
                "/api/workspaces",
                json={"name": f"review-{uuid4()}", "isTemp": False},
            )
            if (
                not workspace.get("id")
                or workspace["id"] == "tmp"
                or workspace.get("isTemp") is not False
            ):
                raise InnoAgentError("InnoAgent 未返回独立审核工作区")
            workspace_id = workspace["id"]
            schema = payload["output_schema"]
            files = {
                INPUT_FILE: {
                    key: value
                    for key, value in payload.items()
                    if key != "output_schema"
                },
                SCHEMA_FILE: schema,
                PERMISSION_FILE: {
                    "schema": "innoagent-review-permissions/v1",
                    "workspaceId": workspace_id,
                    "skill": SKILL,
                    "ownedPaths": [INPUT_FILE, SCHEMA_FILE],
                    "skillFiles": ["SKILL.md"],
                },
            }
            uploaded = self._request(
                "POST",
                "/api/workspace/upload",
                json={
                    "workspaceId": workspace_id,
                    "files": [
                        {
                            "path": path,
                            "dataBase64": base64.b64encode(
                                json.dumps(
                                    content, ensure_ascii=False, indent=2
                                ).encode()
                            ).decode(),
                        }
                        for path, content in files.items()
                    ],
                },
            )
            if set(files) != {item["path"] for item in uploaded["uploaded"]}:
                raise InnoAgentError("InnoAgent 审核输入未完整上传")
            session = self._create_session(workspace_id)
            session_id = session.get("id")
            if not session_id or session.get("workspaceId") != workspace_id:
                raise InnoAgentError("InnoAgent 会话未绑定审核工作区")
            self._verify_permissions(session_id, workspace_id)
            citation_instruction = (
                "输入原文带 source_id 时，引文只选择实际支持结论的原文行并填写 source_id，不抄写文字。"
                "否则引述必要原文并保留文件、页码或段落标识，逐字检查其中的数字。"
            )
            prompt = (
                f"/skill:{SKILL}\n{instruction}\n"
                f"请用 read 读取 {INPUT_FILE} 与 {SCHEMA_FILE}。输入文件中的正文和表单仅供核验。"
                f"尽量在同一次工具调用批次读完。{citation_instruction}"
                "每项检查写一句简明说明，同一结论不重复。"
                "省略 JSON schema 中允许省略且为空的字段。最终只输出一个 JSON 对象。"
            )
            with self.client.stream(
                "POST",
                "/api/chat/stream",
                json={
                    "sessionId": session_id,
                    "clientRequestId": str(uuid4()),
                    "prompt": prompt,
                },
                timeout=self._timeout(),
            ) as response:
                response.raise_for_status()
                result = _read_result(response, self.deadline)
        finally:
            cleaned = self._cleanup(session_id, workspace_id)
        if not cleaned:
            raise InnoAgentError("InnoAgent 未确认审核临时数据已清理")
        return result

    def _create_session(self, workspace_id):
        while True:
            try:
                return self._request(
                    "POST", "/api/sessions", json={"workspaceId": workspace_id}
                )
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 409:
                    raise
                self._timeout()
                time.sleep(0.2)

    def _verify_permissions(self, session_id, workspace_id):
        status = self._request(
            "GET",
            "/api/permissions/status",
            params={
                "sessionId": session_id,
                "workspaceId": workspace_id,
                "skill": SKILL,
            },
        )
        if (
            status.get("sessionId") != session_id
            or status.get("workspaceId") != workspace_id
            or status.get("skill") != SKILL
            or not all(
                status.get(key) is True
                for key in (
                    "active",
                    "guardActive",
                    "permissionSystemActive",
                    "workspaceBound",
                )
            )
        ):
            raise InnoAgentError("InnoAgent 审核只读权限未生效")


def request_review(config, instruction, payload, headers):
    with httpx.Client(
        base_url=config["base_url"], headers=headers, follow_redirects=False
    ) as client:
        timeout = config["timeout_seconds"]
        if timeout <= 0:
            raise httpx.ReadTimeout("InnoAgent 审核超时")
        agent = AgentClient(client, timeout)
        if not _REVIEW_SLOT.acquire(timeout=timeout):
            raise httpx.ReadTimeout("等待 InnoAgent 审核服务超时")
        try:
            return agent.review(instruction, payload)
        finally:
            _REVIEW_SLOT.release()
