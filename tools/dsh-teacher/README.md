# 独立 DSH 教师入口

此启动器支持 DeepSeek Harness `0.2.2-rc.5`。每个启动器服务一位 InnoGrad 教师。浏览器必须先登录 InnoGrad。DSH 页面使用同一浏览器主机名，启动器按浏览器 Cookie 和服务端教师 Bearer 凭据核对身份与当前指导范围。

## 启动

1. 在专用安装目录安装 `@deepseek-ai/dsh@0.2.2-rc.5`。启动器修改此目录中的运行包。使用独立副本，保留已有 DSH 及其会话目录。
2. 配置以下环境变量。通过部署环境的秘密配置注入 Bearer 和模型凭据。

   | 环境变量 | 值 |
   | --- | --- |
   | `DSH_TEACHER_INSTALL` | 含固定版本 `node_modules` 的专用安装目录 |
   | `DSH_TEACHER_STATE` | 供此启动器独占的私有状态目录 |
   | `INNOGRAD_ORIGIN` | InnoGrad 的 HTTP 或 HTTPS Origin |
   | `INNOGRAD_TEACHER_TOKEN` | 此教师的当前 InnoGrad 会话 Bearer |
   | `DSH_TEACHER_MODEL_URL` | 模型网关完整的 OpenAI Responses 请求 URL |
   | `DSH_TEACHER_MODEL_KEY` | 模型网关凭据 |
   | `DSH_TEACHER_MODEL` | 模型网关中的模型 ID |
   | `DSH_TEACHER_PORT` | 启动器监听端口，默认 `18259` |
   | `DSH_TEACHER_WEB_ORIGIN` | 浏览器看到的 Origin，默认 `http://127.0.0.1:18259` |

3. 使用与固定版 DSH 兼容的 Node.js 执行 `node tools/dsh-teacher/serve.mjs`。使用受限的本地服务账号运行。只将此启动器的端口提供给教师浏览器，撤下旧 DSH Web 入口并保留旧会话目录。若经 HTTPS 代理访问，将 `DSH_TEACHER_WEB_ORIGIN` 设为代理的 Origin，保留请求的 Host 与 Origin，并转发 WebSocket。
4. 教师在同一主机名登录 InnoGrad 后访问 DSH 页面。教师 Bearer 失效后更新凭据并重启入口。

## 会话切换

浏览器读取历史、订阅及实际模型请求均经过启动器的当前授权检查。指导范围改变时，启动器断开旧流，在原 Web 地址初始化新的 DSH 上下文。页面会清空旧会话，教师可从当前授权范围重新查询。切换不会重用旧模型上下文。无可信授权范围的旧 DSH 会话与新入口隔离。

原 DSH 会话文件及各次启动产生的旧状态目录继续留存。此集成不修改会话保留期限。启动器重启时也会创建新上下文。旧对话、附件、导出、终端、任意目录和提供方设置由服务操作方管理，教师入口只开放聊天所需的接口。
