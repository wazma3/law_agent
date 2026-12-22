# 部署与接口手册

## 一、运行模式

应用仅依赖 Python 3.10+ 标准库。请从项目根目录执行 `python -B -m app --open`。开发模式启动时生成三个随机口令：`lawyer`（律师）、`viewer`（只读成员）、`admin`（管理员）。在终端找到相应角色，复制其后的口令登录，退出后再切换身份。口令随服务重启而变化；页面不通过浏览器存储保存身份。退出是清空本页，不是吊销已复制的口令。

Windows 默认数据库在 `%LOCALAPPDATA%\JuLi\juli.db`，避免在映射盘使用 SQLite WAL。其他平台默认 `var/juli.db`，相对当前工作目录解析。使用本地磁盘；不要让多个主机共享同一个数据库文件。`python -B server.py --check` 会验证配置和语料、创建目录、执行数据库迁移并初始化演示身份，不会启动 HTTP 或调用模型。日常停止使用 `Ctrl+C`。

### 配置

原生启动读取进程环境变量，**不会自动加载** `.env`。[配置示例](.env.example) 仅用于参考。Compose 从 `.env` 读取 `APP_PORT`、`APP_ENV` 和 `APP_DEMO_TOKENS`，其余配置见 [Compose 文件](compose.yaml)。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_HOST`、`APP_PORT` | `127.0.0.1`、`8765` | 原生仅建议使用回环地址。容器内监听所有接口，但仅向宿主机回环发布。 |
| `APP_DATABASE_PATH` | 见上文 | `:memory:` 仅供临时演示，进程退出数据即丢失。 |
| `APP_ENV` | `development` | `restricted` 要求显式配置角色口令，不会生成或输出临时口令。没有生产模式。 |
| `APP_DEMO_TOKENS` | 空 | `角色:随机值` 以英文逗号分隔；仅启用指定角色。角色不能重复，值必须唯一，长度 24–256，允许字母、数字和 `._~-`。可分别用 `python -c "import secrets; print(secrets.token_urlsafe(24))"` 生成。不要提交实际值。 |
| `APP_MAX_BODY_BYTES` | `1200000` | 请求上限，允许 1024–1200000 字节。 |
| `APP_REQUEST_TIMEOUT_SECONDS` | `5` | 请求体读取的套接字空闲超时，非整个任务的硬截止时间。 |
| `APP_MODEL_PROVIDER` | `offline` | 另一选项是 `openai-compatible`，仅允许本机推理服务。 |
| `APP_MODEL_NAME`、`APP_MODEL_PORT`、`APP_MODEL_TIMEOUT` | 空、`11434`、`10` | 启用本机选证时必须给出模型名称。超时单位为秒。 |

### 容器

```bash
docker compose up --build
docker compose ps
docker compose down
```

Compose 默认发布 `127.0.0.1:8765`。镜像按运行文件白名单拷贝，使用非 root 用户、只读根文件系统与命名卷 `/data`。停止容器不会删除卷。开发模式临时口令会出现在容器日志，**仅限单人本机**。需要避免口令输出时使用 `restricted` 并妥善管理运行环境。不要将容器日志发到公开仓库。

### 可选模型

原生模式可对接已经运行、无需鉴权的本机兼容服务。例如在 PowerShell 中令 `$env:APP_MODEL_PROVIDER='openai-compatible'`、`$env:APP_MODEL_NAME='实际的本机模型名'`，按需设置端口再重启。只有勾选模型选证且有引用时，才向 `127.0.0.1:<端口>/v1/chat/completions` 发送问题及最多 20 条已授权摘录，每条最多 320 字。只接收至多 3 个互不重复的候选 ID，不采纳模型生成的法律意见。模型失败标记 `fallback`，无证据时 `skipped`，未启用时 `off`。本机模型也可能保存请求，请另查其日志策略。容器的回环地址不是宿主机；默认 Compose 仅使用离线模式。

## 二、权限与归档

| 能力 | 管理员、律师 | 只读成员 |
| --- | --- | --- |
| 新建个人研究或案件 | 可以 | 不可以 |
| 创建案件研究 | 还需 owner / editor 身份 | 不可以 |
| 查看案件归档 | 需当前是成员 | 需当前是成员 |
| 管理成员 | 仅该案 owner | 不可以 |
| 全局审计 | 仅管理员 | 不可以 |

新库的案件 A 由管理员负责，律师可编辑，观察员只读；案件 B 仅管理员可见。再建案件默认仅创建者可见。只有案件 A 使用 `demo_case_a` 扩展语料，其他案件使用公共语料、独立的共享档案。`scope` 不授予权限。角色、成员关系均由服务端读取；用户停用后无法继续认证。成员移除后，下次读取列表或详情会重新鉴权，不能撤回此前已查看、缓存或下载的报告。

- 未归档：本页最近 8 次报告保留在 JavaScript 内存，刷新或退出后清除。输入框和附件会保留到主动清除或退出。审计记录仍保存在数据库中。
- 归档：保存问题、时间、所属范围、用户 ID 和完整报告 JSON。报告可能包含整段甚至全部材料原文、文件名和核对提示，不另存原始附件。个人报告只有创建者能读；案件报告可供当前成员阅读。清空本页不会删除数据库档案。下载含所有领域，不受页面筛选影响。
- 审计：写入任务状态、耗时、归档标记、请求 ID、成员变更、档案读取和部分拒绝事件；不存储口令、问题正文或证据正文。`run.create` 成功表示流程返回，具体任务仍可能是无证据或阻断。
- SQLite 使用外键、WAL 和 `PRAGMA user_version`。v1 建立用户、案件、成员、报告及审计表，v2 增加初始化标记和成员索引。新版本库拒绝降级打开。归档和对应审计同一事务提交。首次迁移前请停服备份整个数据库目录（含存在的 WAL 文件），恢复时在停服状态下使用同一份完整快照。没有自动清理、加密、灾备和合规留存策略。

## 三、HTTP 接口

除健康检查、工作台和虚构合同示例外，均需 `Authorization: Bearer <当前身份口令>`。POST 使用 UTF-8 的 `application/json` 对象。服务端生成 `X-Request-ID`；业务响应包含 `request_id`，读取归档时，外层是本次读取 ID，内层是原研究 ID。

| 方法和路径 | 用途 |
| --- | --- |
| `GET /api/health` 或 `/api/v1/health` | 数据库及语料状态、版本、配置模式；不保证模型在线。 |
| `GET /api/v1/me` | 当前用户、可见案件和模型模式。 |
| `GET /api/v1/cases`、`POST /api/v1/cases` | 查看案件或以 `{"name":"虚构争议"}` 创建。 |
| `GET /api/v1/cases/{id}/members` | 负责人查看可配置身份与当前权限。 |
| `POST /api/v1/cases/{id}/members` | `{"user_id":"demo-viewer","role":"viewer"}`；支持 `editor`、`viewer`、`remove`。不能变更负责人自己或将只读账号升为编辑者。 |
| `POST /api/v1/runs` | 返回 `{"run":{...},"request_id":"..."}`。 |
| `POST /api/analyze` | 保留旧接口的扁平报告格式，但也必须提供口令。 |
| `GET /api/v1/runs?case_id=case-a&limit=20` | 两个参数可选，默认取最近 20 条可见归档。 |
| `GET /api/v1/runs/{id}` | 返回可见归档；无权读取或不存在均为 404。 |
| `GET /api/v1/audit?limit=100` | 管理员查看近期事件。列表的 limit 均为 1–100。 |

创建研究的示例请求体：

```json
{
  "question": "审阅合同并查找延期交付的法规和类案",
  "case_id": "case-a",
  "as_of": "2025-06-30",
  "files": [{"name": "虚构合同.txt", "text": "第一条 乙方应于六月底交付设备。"}],
  "archive": false,
  "use_model": false
}
```

`question` 必填，最多 4000 字。可同时发送 `material`、`label` 和最多 8 个 `files`；所有正文合计最多 50000 字。浏览器按单文件 1 MiB、UTF-8 文本检查。附件名仅作显示，不作为文件路径。`as_of` 留空为服务器当天。`case_id` 不指定时默认个人研究；兼容值 `scope=demo_case_a` 映射到案件 A，仍需该案写权限。

错误体含 `error` 和 `request_id`。常见状态：400 参数无效、401 口令错误、403 无权限、404 资源不可见、408 读取超时、413 过大、415 非 JSON、503 存储或健康检查不可用。

## 四、验证范围

`python -B -m unittest -v` 使用临时库和本机模拟模型端点。`python -B evaluate_retrieval.py --k 5 --json` 输出[固定标签诊断](docs_检索评测.md)。可选浏览器测试需要 Node 22、`playwright-core@1.52.0` 和本机 Chrome，指定 `CHROME_BIN` 后运行 `node tests/workbench.cjs`，临时服务使用 18849 端口。应用运行无需 Node。

这不是公网部署方案：HTTP 服务为 Python 标准库实现，不含 TLS、多租户、组织身份源、分布式任务队列、数据库加密或独立防篡改审计。不要接入真实客户资料。
