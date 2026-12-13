---
name: codex2api-image
description: Generate, edit, batch, resume and verify images through the user's codex2api gateway. Use for codex2api workflows and explicit GPT Image 2.6 Sunburst model control, including high-detail portraits (max), exact canvases and existing jobs.
---

# Codex2API Image

通过 codex2api 的 API Key 接口处理图片。CLI `0.5.0`，按 [codex2api v3.2.9](https://github.com/james-6-23/codex2api/releases/tag/v3.2.9) 及其图片队列扩展核对。只用 Skill + CLI；不需要 MCP Server。

## 必守边界

- 不改用 Codex 原生 imagegen；不管理账号、修改后台设置或部署服务。
- 默认服务 `http://127.0.0.1:8080/v1`。用 `CODEX2API_*` 进程变量或专用 `.env`。已授权复用当前 Codex 本机网关时，可显式使用 `--codex-local`，从活动回环提供商成对读取地址和凭据，不落盘、不回显、不混用 `OPENAI_*`。
- 默认原样发送提示词。`--clean-background` 和 `--auto-retry` 均须用户明确要求；重试不改提示词、模型、质量或格式。
- 不请求透明背景；“无背景”按干净纯色背景处理。Pillow 只用于解码校验，不在本 skill 内修图、扩图、缩放或重新编码。
- 只保存到新文件；不得覆盖已有产物或逃出指定输出目录。批量输入、代码、脚本和依赖变更仍遵守用户的跨文件确认规则。

## 路由选择

| 需求 | 命令 | 关键约束 |
|---|---|---|
| 常规文生图 / 编辑 | `auto` / `auto --image FILE` | 首选；单张默认 Images，有参考图自动选 edits；服务端决定是否原生 |
| 明确选择端点 | `--route auto\|images\|job` | 不切换后台设置。`generate/edit` 仍默认同步，`job` 子命令固定异步 |
| 精确画布，例如 1920×1080 | `job run --size 1920x1080` | 保留目标尺寸，服务端处理上游尺寸适配；不在客户端向下取整 |
| 一个任务多张、2K/4K 别名、超分或存储策略 | `auto` 或 `job run` | 每任务 1–4 张，走队列；不静默更换模型 |
| 多个独立任务 | `batch` | 先整批预检，再执行；默认并发 2，账号较少时使用 1–2 |
| 单次状态 / 批量结果 | `job status ID` / `job results ID ...` | 只读，批量最多 500 个 ID，不取回输入图或输出文件 |
| 继续等待已提交任务 | `job wait ID` | 使用创建时的同一 API Key；成功后下载，不重新提交 |
| 取回已结束任务的已有图片 | `job download ID` | 不等待、不生成；失败或取消任务的图片仅作为恢复结果 |
| 签名资源下载 / 本地检查 | `asset save` / `info` | 不向资源 URL 发送 API Key；完整解码校验后报告实际尺寸 |

首次使用或网关更新后先执行 `doctor` 和 `models --details`。健康、鉴权、目录可见性和实际出图能力分别报告。`images_mode_assumption` 是客户端参数校验配置，不是后台开关的探测结果。没有明确授权不以真实出图试探能力。

## 模型与尺寸

- 默认 `gpt-image-2.6-sunburst` + `max`。优先保留人物细节，不自动切换到 Flare、无后缀型号或较低质量。用户显式指定其他型号、质量、比例或尺寸时按要求执行。质量不是分辨率，不将 `max` 自动解释成 4K。
- 2.5 Flare/Sunburst 和 2.6、2.6 Flare/Sunburst 支持 `auto/low/medium/high/xhigh/max`。旧版 `gpt-image-2` 需显式指定 `--quality high` 或其他受支持档位，不自动降级。
- `--model` 是图像模型；文本驱动由服务端配置，本 skill 不修改该全局设置。
- `auto` 加显式 `--size WIDTHxHEIGHT` 走 Job 保证画布。原生同步使用基础模型及合法像素值，不用 `-2k/-4k` 或 URL 返回。只有确认服务端使用桥接时才以 `--images-mode bridge` 校验。

## 最短流程

```powershell
$skill = Join-Path $HOME ".codex/skills/codex2api-image"
$output = Join-Path (Get-Location) "portrait-new.png"
Set-Location -LiteralPath $skill
uv run --locked codex2api-image doctor
uv run --locked codex2api-image models --details
uv run --locked codex2api-image auto --prompt 'A studio portrait in soft daylight' --out $output --dry-run
# 检查预演的模型、质量、请求路径和输出路径；正式生成时去掉 --dry-run。
```

先核对参数时加 `--dry-run`：它不读取认证配置、不联网、不写图片。编辑预演只输出参考图占位符。生成 / 编辑 / job / batch 的详细示例见 [命令说明](references/commands.md)。

## 失败与验收

- `--auto-retry` 只对可恢复读取错误，或带有效 `Retry-After` 的 429/503，执行有限退避；默认最多 3 次。401/403、明确拒绝和结果未知的 POST 超时均不自动重发。
- Job 的请求、排队、执行和下载预算独立。默认排队 900 秒、执行每张 900 秒、整组下载 900 秒；执行从首次观察到 running 开始计时。`--queue-timeout`、`--execution-timeout`、`--download-timeout` 可调整，超时或中断等待不取消服务端任务。
- 等待时仅在状态或数量变化后向 stderr 输出 JSON 行进度，stdout 保留最终 JSON；`--no-progress` 可关闭进度。`job status` 返回 0 只代表本次查询正常，必须结合 status/terminal 判断是否已完成。
- 已取得 job ID 后只处理原任务。等待失败用 `job status/wait` 续查；下载失败或失败/取消任务已有图片时用 `job download`，不重新生成。公开 `/v1` 接口尚无取消路由，不借用后台管理接口。
- 保存后核对 `images[]` 的尺寸和格式、`observations[]` 的记录质量、`differences` 中的差异。`null` 表示未报告；`requested_model`、`sent_model`、`response_model`、`driver_model` 及 `observations[].image_model` 不可混用。`ok` 只表示命令是否成功。`quality_status` 为 `mismatch` 时必须明确告知请求和返回质量不一致；`unreported` 时不可声称质量达标，不自动重生成。随后目视验收内容。
- 部分成功、服务端警告或 job 精确尺寸不符均保留已保存文件并返回非零退出码。失败/取消任务即使已恢复图片也保持 `ok=false` 和原失败状态，不能报告“全部完成”。
- 默认不删除服务端图片。仅明确授权消费 `delete_after_read` 结果时才用 `job download --ack`。保留脱敏错误、任务 ID 和已保存路径，不将认证和限流问题归因于提示词。

## 按需参考

- [commands.md](references/commands.md)：CLI、批量 JSON、依赖维护和退出码。
- [api-map.md](references/api-map.md)：同步 / 异步参数、模型与资源职责。
- [prompting.md](references/prompting.md)：原意保留和参考图角色。
- [troubleshooting.md](references/troubleshooting.md)：排队、限流、错误分类、结果恢复与验证边界。
