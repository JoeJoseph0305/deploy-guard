# deploy-guard

> A pre-deploy safety gate for DevOps and AI-agent workflows — PASS / WARN / BLOCK before you ship.

**部署前安全检查工具。** 让 AI agent 或人在执行部署之前，先跑一道安全门：检查 git 工作区、环境变量、Docker Compose 配置、磁盘空间和端口占用，给出 **PASS / WARN / BLOCK** 结论和回滚清单。结论为 BLOCK 时，部署必须停下来等人工处理。

零运行时依赖，Python ≥ 3.10。

## 为什么需要它

AI agent 执行运维操作越来越常见，但最常见的部署事故其实很低级：

- `.env` 里还是 `changeme` 占位值就上了生产
- 镜像用了 `:latest`，回滚时根本不知道上一版是什么
- 工作区有未提交的改动，线上跑的和仓库里的不是同一份代码
- 容器开了 `privileged: true`，没人注意到
- 磁盘快满了、端口被占了，部署到一半才失败

deploy-guard 把这些检查固化成一个命令和明确的退出码，agent 可以根据退出码自动决定「继续 / 停下问人」。

## 安装

```bash
git clone https://github.com/JoeJoseph0305/deploy-guard.git
cd deploy-guard
pip install .          # 提供 deploy-guard 命令
# 或者不安装，直接在仓库目录运行：
python -m deploy_guard --help
```

## 用法

```bash
# 基本用法：在项目目录里检查
deploy-guard --project /srv/myapp \
  --require-env DATABASE_URL \
  --require-env API_KEY \
  --port 8080

# JSON 格式，方便 agent / CI 解析
deploy-guard --project /srv/myapp --require-env DATABASE_URL --format json

# 报告同时写入文件
deploy-guard --project /srv/myapp --output report.md
```

| 参数 | 说明 | 默认值 |
| --- | --- | --- |
| `--project DIR` | 项目目录 | 当前目录 |
| `--env-file PATH` | env 文件（相对路径按项目目录解析） | `<project>/.env` |
| `--require-env KEY` | 必填环境变量，可重复 | 无 |
| `--compose-file PATH` | Compose 文件（相对路径按项目目录解析） | 自动探测 `docker-compose.yml/yaml`、`compose.yml/yaml` |
| `--port N` | 要求空闲的端口，可重复 | 无 |
| `--min-disk-gb N` | 最低可用磁盘空间（GiB） | 2 |
| `--allow-dirty` | git 工作区不干净时降级为 WARN | 关（默认 BLOCK） |
| `--format` | `markdown` 或 `json` | `markdown` |
| `--output FILE` | 报告同时写入文件 | 无 |

## 检查项

| 检查 | BLOCK | WARN |
| --- | --- | --- |
| git 工作区 | 有未提交改动（`--allow-dirty` 时降级） | — |
| env 文件 | 有必填项时文件不存在；必填项缺失 / 为空 / 是占位值（`changeme`、`your_...`、`xxx`、`<...>`，含 URL 内嵌如 `postgres://u:changeme@db`） | 无必填项时文件不存在；env 文件被 git 跟踪（密钥泄露风险） |
| Compose 文件 | 显式指定但不存在；没有顶层 `services:`；`privileged: true` | 自动探测不到文件；镜像未固定版本（`:latest` 或无 tag）；`network_mode: host` |
| 磁盘 | 可用空间低于 `--min-disk-gb` | 无法读取磁盘信息 |
| 端口 | `--port` 指定的端口无法绑定（被占用） | — |

不是 git 仓库时，git 检查会标记为 SKIP 并说明原因，不影响结论。

> **说明**：Compose 检查是无 YAML 依赖的逐行启发式扫描，能抓常见风险模式，但不做完整 YAML / Compose 语义校验。它是安全门，不是配置验证器。

## 结论与退出码

| 结论 | 含义 | 退出码 |
| --- | --- | --- |
| ✅ PASS | 所有检查通过，可以部署 | 0 |
| ⚠️ WARN | 有风险项，人工确认可接受后才部署 | 1 |
| ⛔ BLOCK | 有阻断项，禁止部署，修复后重跑 | 2 |

## 示例输出

PASS 场景：

```markdown
# deploy-guard 部署前检查报告

- 项目目录：`/srv/myapp`
- 结论：✅ **PASS**（exit code 0）

## 检查结果

| 状态 | 检查项 | 说明 |
| --- | --- | --- |
| ✅ PASS | `git` | Git working tree is clean |
| ✅ PASS | `env:DATABASE_URL` | Required env key present: DATABASE_URL |
| ✅ PASS | `compose:latest` | All images use pinned tags |
| ✅ PASS | `disk` | Free disk space 42.0 GiB >= required 2 GiB |

## 回滚清单

- [ ] 记录当前线上版本：git commit、镜像 tag / digest、部署时间
- [ ] 备份数据库与关键配置（.env、compose 文件），确认备份可恢复
- [ ] ...
```

BLOCK 场景（占位密钥 + 特权容器 + 未固定镜像）：

```markdown
- 结论：⛔ **BLOCK**（exit code 2）

| 状态 | 检查项 | 说明 |
| --- | --- | --- |
| ⛔ BLOCK | `env:SECRET` | Required env key still has a placeholder value: SECRET |
| ⛔ BLOCK | `env:DATABASE_URL` | Required env key missing: DATABASE_URL |
| ⚠️ WARN | `compose:latest` | Unpinned / :latest image(s): myapp:latest |
| ⛔ BLOCK | `compose:privileged` | privileged: true found — container gets full host access |
```

`examples/` 目录里有一份示例 Compose 和 `.env.example`（占位值已明确标注），可以直接体验 BLOCK 结论：

```bash
python -m deploy_guard --project examples --env-file .env.example \
  --require-env DATABASE_URL --require-env POSTGRES_PASSWORD
```

## AI agent 应该如何使用结论

把 deploy-guard 作为部署流程的强制前置步骤，并按退出码行动：

- **退出码 0（PASS）**：可以继续部署；部署后按报告里的回滚清单做健康检查。
- **退出码 1（WARN）**：停下来，把 WARN 项原样汇报给人，得到明确批准后才能继续；不要自行判断「应该没事」。
- **退出码 2（BLOCK）**：禁止部署。修复 BLOCK 项（或请人修复）后重新运行 deploy-guard，直到结论不再是 BLOCK；不要用 `--allow-dirty` 等参数绕过检查来「让它通过」。

用 `--format json` 时，报告包含 `verdict`、`exit_code`、`checks`（每项的 `name` / `status` / `message`）和 `rollback_checklist`，agent 可直接解析并引用具体检查项向人汇报。

## 开发

```bash
python -m unittest discover -s tests -v
```

CI 在 Python 3.10 / 3.11 / 3.12 上运行测试。

## License

[MIT](LICENSE) © JoeJoseph0305
