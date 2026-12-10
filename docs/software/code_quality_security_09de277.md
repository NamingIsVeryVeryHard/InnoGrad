# InnoGrad 安全专项审查报告（09de277）

本次安全专项审查针对 `origin/main` 提交 `09de277`，使用 `bettermorn/agent-web-security` 仓库的 `CodeSecuritySKILL.md` 与同仓扫描器，技能版本为 `14f59a6`。本报告独立于 [教师工作台分支代码质量报告](code_quality.md)，不更新旧报告中的 Pylint 与 Radon 指标。维护者应优先处理跨主机传输凭证和 MCP 请求体上限，再确认部署环境已启用登录失败冷却。文中给出的补丁与配置供维护者采用，审查期间未修改应用代码。

## 审查范围与扫描结果

浏览器请求由 FastAPI 接收会话 Cookie，写操作校验 CSRF token。附件下载按用户、指导关系和提交版本检查可见性。教师 DSH 服务另有 Node 代理，负责校验教师授权并携带服务端凭证访问模型与 MCP。FastAPI 自身也注册了 MCP 路由。主程序与 `InnoGrad-portable-20261104` 使用不同的后端源码，便携版的 Compose 文件在其自身目录下构建镜像。

技能扫描器检查了整个工作树，返回 16 条中危提示，高危和严重提示均为 0。16 条提示的构成如下：

- 9 条来自当前前端的 `innerHTML` 使用。
- 6 条来自便携版前端的 `innerHTML` 使用。
- 1 条来自 [test_auth_controls.py](../../backend/tests/integration/test_auth_controls.py#L23) 第 23 行的测试口令常量。

前端命中包含静态登录模板、清空容器、使用 `esc()` 转义后的字段以及接收组合 HTML 的弹窗，仅凭这些命中不能判定存在可利用的 XSS。主程序的聊天 Markdown 渲染经过 DOMPurify 净化。扫描器跳过构建目录、第三方 vendor 目录和超长行，未对历史包中的二进制产物做内容审查。

## 审查发现与修复建议

### 1. 教师代理允许跨主机明文发送凭证（高，跨主机 HTTP 配置下）

[serve.mjs](../../tools/dsh-teacher/serve.mjs#L34) 第 34 行接受任意主机的 `http:` 地址。同文件 [第 55 行](../../tools/dsh-teacher/serve.mjs#L55) 向 InnoGrad 发送教师 Bearer 凭证，[第 223 行](../../tools/dsh-teacher/serve.mjs#L223) 向配置的模型端点发送模型凭证和请求内容。当端点配置为跨主机明文网络地址时，具有链路可见性的一方可能截获这些数据。仓库代码证实该配置会被接受，现场部署是否使用此类配置未知。

在现有 URL 校验之后、首次发起网络请求之前加入以下检查。该检查保留本机开发和本机 TLS 代理的回环连接，并且仅允许显式回环 IP 使用 HTTP，以避免依赖主机名解析。

```js
const loopbackHosts = new Set(['127.0.0.1', '[::1]']);
for (const endpoint of [app, provider, webOrigin]) {
  if (endpoint.protocol === 'http:' && !loopbackHosts.has(endpoint.hostname)) {
    throw new Error('跨主机连接必须使用 HTTPS');
  }
}
```

回归验收应覆盖模型端点、应用端点和浏览器 Origin 三项配置。分别断言远端 HTTP 地址在启动阶段被拒绝，HTTPS 和显式回环 HTTP 通过校验，并确认拒绝时未发起网络请求。当前已执行的 68 项 Python 回归测试未覆盖该 Node 启动路径。

### 2. MCP 在读取 JSON 前缺少请求体上限（中）

[api.py](../../backend/app/teacher_agent/api.py#L42) 第 42 行允许请求在不带 Bearer 凭证时进入协议处理。`handle_mcp` 在 [第 285 行](../../backend/app/teacher_agent/api.py#L285) 完整读取并解析请求体，随后再按方法分派。初始化和能力发现属于协议设计，业务工具另有授权校验。当部署入口未限制请求体大小时，单个请求可让进程为任意长度的消息分配内存，影响同一服务实例上的其他用户。DSH 内部代理的 16 MiB 限制仅覆盖经过该代理的请求。

将 `handle_mcp` 中的 `json.loads(await request.body(), ...)` 替换为以下代码，并保留现有的外层 `try/except`。1 MiB 为建议的控制消息上限，部署前应核对合法客户端的最大消息体积。

```python
        body = bytearray()
        async for chunk in request.stream():
            if len(chunk) > 1024 * 1024 - len(body):
                return _error(None, -32600, "Request body too large", status=413)
            body.extend(chunk)
        packet = json.loads(body, parse_constant=_parse_constant)
```

回归验收可在 [test_teacher_agent_mcp.py](../../backend/tests/integration/test_teacher_agent_mcp.py) 中使用本地 ASGI 测试夹具和较小的可配置阈值，验证阈值内的合法消息正常处理，跨多个分块累计超限时返回 413 且不调用业务工具。现有协议回归已通过，修复后的边界行为尚未验证。

### 3. 登录失败冷却依赖显式配置（中，缺少入口限流时）

[access.py](../../backend/app/access.py#L80) 第 80 行为登录失败次数提供默认值 10，未配置的冷却时长则返回 `None`。同文件 [第 339 行](../../backend/app/access.py#L339) 仅在次数与冷却时长均有值时记录锁定计数。新部署若沿用示例配置，系统仍会写入失败审计日志，但应用层不会在连续失败后暂停该账号登录。[test_auth_controls.py](../../backend/tests/integration/test_auth_controls.py#L90) 第 90 行在测试默认阈值前显式设置了冷却时长。

当前主程序后端可在部署环境中直接启用以下配置，然后重启 API 服务。60 秒取自现有回归测试场景，实际冷却时长按部署策略选定。

```dotenv
AUTH_FAILURE_LIMIT=10
AUTH_COOLDOWN_SECONDS=60
```

便携版 [main.py](../../InnoGrad-portable-20261104/backend/app/main.py#L184) 第 184 行使用独立的旧登录实现，不读取上述环境变量。若实际部署便携版，应更新包内后端及配套数据库迁移，或在唯一反向代理入口实施登录限流，并针对实际发布的镜像完成验证。当前主程序回归测试已覆盖失败阈值、并发请求和冷却结束后的恢复。

## 已执行的定向回归

在新工作树的 `backend` 目录中，复用原工作区现有的 Python 虚拟环境，执行了以下既有定向测试。结果为 68 项通过，伴随 3 条依赖弃用警告。

```sh
python -m pytest -p no:cacheprovider -q \
  tests/integration/test_auth_controls.py tests/integration/test_audit_scope.py \
  tests/unit/test_teacher_agent_external_privacy.py tests/integration/test_teacher_agent_mcp.py \
  tests/integration/test_dsh_teacher_mcp.py
```

测试文件位于 [test_auth_controls.py](../../backend/tests/integration/test_auth_controls.py)、[test_audit_scope.py](../../backend/tests/integration/test_audit_scope.py)、[test_teacher_agent_external_privacy.py](../../backend/tests/unit/test_teacher_agent_external_privacy.py)、[test_teacher_agent_mcp.py](../../backend/tests/integration/test_teacher_agent_mcp.py) 和 [test_dsh_teacher_mcp.py](../../backend/tests/integration/test_dsh_teacher_mcp.py)。

## 验证边界

本次审查仅覆盖本地源代码、静态规则扫描与上述 68 项既有定向回归。以下项目不在本次验证范围内：

- 未检查生产网关、现场 TLS 配置或运行中的线上服务。
- 未执行第三方依赖漏洞数据库审计。
- 未对文中的修复代码片段或环境变量配置执行修复后验收。
