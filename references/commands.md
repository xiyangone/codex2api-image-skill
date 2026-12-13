# CLI 命令与维护

以下示例从素材目录切换到默认技能路径；非默认安装请直接定位到含 SKILL.md 的目录。只使用锁定依赖。

```powershell
$outDir = Join-Path (Get-Location) 'images'
$inputDir = Get-Location
Set-Location -LiteralPath (Join-Path $HOME '.codex/skills/codex2api-image')
uv run --locked codex2api-image --version
uv run --locked codex2api-image auto --help
```

## 配置与公共选项

- `--base-url` / `CODEX2API_BASE_URL`：明确选择服务，默认 `http://127.0.0.1:8080/v1`。
- `--env-file` / `CODEX2API_IMAGE_ENV_FILE`：选择配置文件，默认 skill 的 `.env`；明确指定但不存在会报错。
- `CODEX2API_API_KEY`：进程值优先于文件。`--api-key` 也可显式覆盖，但不要把密钥放进命令历史或文档。
- 不读取通用 `OPENAI_*`。显式 `--codex-local` 可使用 `$CODEX_HOME/config.toml`（默认 `~/.codex/config.toml`）中活动提供商的回环 `/v1` 地址和 `experimental_bearer_token`。不读取登录令牌，不能混用 `--base-url`、`--api-key`、`--env-file`。没有对应配置时使用独立的 `CODEX2API_*` 配置。
- `--timeout`：默认 900 秒，限制一次 HTTP 请求及其重试预算。同步 generate/edit 仍共享请求与下载预算；异步 job 不再将它当作排队、执行、下载的总时长。
- `--auto-retry`：明确启用有限失败恢复；`--max-attempts` 默认 3，包含首次请求。不开启时只有一次请求。
- `--dry-run`：适用于 auto、generate、edit、job submit/run 和 batch；完全不需要密钥，不联网、不创建输出文件。

默认 `gpt-image-2.6-sunburst`、质量 `max`、尺寸 `auto`、格式 `png`。质量档位 `auto/low/medium/high/xhigh/max`；2.5/2.6 系列支持后两档，旧 Image 2 需显式选择前四档。另有 `--output-format png|jpeg|webp`、`--background auto|opaque`、`--style`、`--clean-background`。
同步专用：原生只接受 `--response-format b64_json`。确认网关已切到桥接时使用 `--images-mode bridge`，可指定 `--response-format url` 或档位别名。另支持 `--moderation auto|low`、JPEG/WebP 的 `--output-compression 0..100`，实际上游能力需独立确认。
Job 参数：`--n 1..4`、`--upscale 2k|4k|none`、`--strict-size/--no-strict-size`、`--upscale-fit pad|cover`。`--storage-mode legacy|temporary|delete_after_read` 默认不传；后两者可设置 `--retention-seconds 60..31536000`，网关默认 7200 秒。

## 自动路由

首选 `auto`，或在 `generate/edit/batch` 显式传 `--route auto`。单张默认同步；带输入图选择编辑。要求具体尺寸、多个输出、超分、分辨率别名、风格或存储策略时走 Job。保留 `generate/edit` 默认同步及 `job` 固定异步语义。可通过 `--route images` 强制选择同步端点或 `--route job` 选择队列，不在失败后自动换路重发。

```powershell
uv run --locked codex2api-image doctor
uv run --locked codex2api-image models --details
uv run --locked codex2api-image auto --prompt 'Studio portrait' --out "$outDir/portrait.png" --dry-run
uv run --locked codex2api-image auto --size 1600x800 --prompt 'Panoramic clouds' --out "$outDir/clouds.png" --dry-run
```

`doctor` 只读探测健康和目录。已授权使用当前本机网关时，在相应子命令后加 `--codex-local`。普通 `models` 继续按行返回 ID；`--details` 只显示可见图片模型，能力为客户端规则，不证明账号可用。

## 模型目录与同步请求

```powershell
uv run --locked codex2api-image models
uv run --locked codex2api-image generate --prompt 'A small orange cat by a sunny window' --model gpt-image-2.6-sunburst --quality max --size 1024x1024 --out "$outDir/cat-new.png"
uv run --locked codex2api-image edit --prompt 'Replace only the background with clean light gray' --image "$inputDir/source.png" --model gpt-image-2.6-sunburst --quality max --out "$outDir/edited-new.png"
```

Job 额外限制参考图共 32 MiB、单张不超过 4000 万像素；远程 URL 的内容由网关检查。重复 `--image` 添加参考图，最多 16 张，每张本地 / data URL 图片不超过 20 MiB。第一张是编辑目标。`--manifest "$inputDir/references.json"` 可传入角色元数据：

```json
[
  {"index": 0, "filename": "source.png", "role": "source", "label": "编辑目标"},
  {"index": 1, "filename": "face.png", "role": "identity", "label": "脸部参考"}
]
```

索引从 0 开始，必须唯一且对应输入图。元数据不改提示词；每张参考图的实际用途仍需在用户提示词中写清楚。

## 精确尺寸、多图与续查

```powershell
uv run --locked codex2api-image job run --prompt 'A quiet landscape wallpaper' --model gpt-image-2.6-sunburst --size 1920x1080 --n 2 --strict-size --upscale-fit pad --out "$outDir/wallpaper-new.png"
$job = uv run --locked codex2api-image job submit --prompt 'A quiet landscape' --n 2 | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Job submission failed' }
$jobId = $job.job_id
uv run --locked codex2api-image job status $jobId
uv run --locked codex2api-image job results $jobId
uv run --locked codex2api-image job wait $jobId --out-dir "$outDir/job-$jobId-new"
uv run --locked codex2api-image job download $jobId --out-dir "$outDir/job-$jobId-recovered"
```

`job run/wait/download` 必须明确指定 `--out` 或 `--out-dir`，两者不能并用。单张使用给定文件名；多张与 `--out` 配合时保存为 `stem-001.ext`、`stem-002.ext` 等。`--out-dir` 使用经过目录边界校验的服务端文件名。所有续查和下载使用创建任务时的同一 API Key。

- `job status` 只查询一次：输出 job_id、status、terminal、requested_outputs、completed_outputs、asset_count 及警告/错误，不下载图片或输出提示词、参考图、密钥元数据和原始 params_json。
- `job results ID ...` 调用一次只读批量接口（1–500 个 ID），按首次出现的顺序报告，缺失项列入 `missing_ids`。精简结果不推测请求张数。
- `job wait` 恢复时先读取要求的数量，随后通过 `/result` 轮询，终态再核对完整详情。只轮询现有任务，成功后下载。失败或取消时停止，报告已有资产数量及恢复入口，不自动下载失败结果。
- `job download` 只读取已结束任务并下载现有资产，不轮询、不重新提交。对 succeeded 正常验收；对 failed/cancelled，即使图片完整保存，仍返回 1，报告 `ok=false`、原状态和错误。活跃任务不下载，避免拿到仍变化的结果集。
- 等待超时后可先 `job status`，再 `job wait`；下载失败或需要取回失败/取消任务的图片时用 `job download`。这些操作均不发起新的生成。部分文件已存在时指定新的输出名或目录，不覆盖已有产物。

`job download` 默认走签名资源；`--delivery output` 以 JSON Base64 获取非消费型结果，受客户端 96 MiB JSON 上限约束。`delete_after_read` 不走此入口，避免在本地落盘前清理。只有用户明确授权消费时使用 `--ack`，文件完整保存、数量、尺寸及质量核对无异常后才确认。默认从不调用 ack，过期策略仍由服务端执行。

### 独立等待预算与进度

| 选项 | 默认值 | 范围 |
|---|---|---|
| `--timeout` | 900 秒 | 提交、查询及其重试的请求预算；单次轮询请求还上限 30 秒；资源请求同时受剩余下载预算限制 |
| `--queue-timeout` | 900 秒 | 本次调用等待任务开始的预算，不消耗执行预算 |
| `--execution-timeout` | 900 秒 × requested_outputs | 首次观察到 running 后的等待预算；显式值是整个任务的预算，不再乘张数 |
| `--download-timeout` | 900 秒 | 整组资产共用的独立下载预算，不按文件重置 |
| `--poll-interval` | 2 秒 | 两次状态查询间隔 |
| `--progress` / `--no-progress` | 开启 | 仅在状态或数量变化时向 stderr 输出一行 JSON |

排队/执行选项用于 job run/wait；下载选项也用于 job download。所有时间参数必须为正数且有限；batch 使用相同选项，仅作用于其中的 job 行，每个任务分别计时。

```powershell
uv run --locked codex2api-image job wait $jobId --queue-timeout 1800 --execution-timeout 3600 --download-timeout 600 --no-progress --out-dir "$outDir/job-$jobId-resumed"
```

进度行包含 `event: job_progress`、job_id、status 和两项输出数量，不污染 stdout 的最终 JSON。并发 batch 进度按 job_id 区分，最终结果仍按输入顺序。启用进度时 stderr 是 JSON Lines 流，不应整体当作单个 JSON 解析。

客户端预算不改变服务端任务：超时或 Ctrl+C 中断等待后保留 job ID，无取消请求、无重提交；再次 wait 会建立新的本地等待预算。不要将服务端允许的最长排队时间理解为客户端必须一直等。

## 批量任务

批量示例的相对输入路径按 CLI 工作目录解析。未给 `mode` 时自动路由；单行可用 `mode` 指定 `auto/generate/edit/job`，用 `route` 显式选择端点。行内选项覆盖公共默认值。

```json
{
  "jobs": [
    {"mode": "generate", "prompt": "A small orange cat", "model": "gpt-image-2.6-sunburst", "quality": "high", "out": "cat.png"},
    {"mode": "edit", "prompt": "Replace only the background", "images": ["source.png"], "out": "edited.png"},
    {"mode": "job", "prompt": "A quiet wallpaper", "size": "1920x1080", "n": 2, "strict_size": true, "upscale_fit": "pad", "out": "wallpaper.png"}
  ]
}
```

```powershell
uv run --locked codex2api-image batch --input "$inputDir/batch.json" --out-dir "$outDir/batch-new" --dry-run
uv run --locked codex2api-image batch --input "$inputDir/batch.json" --out-dir "$outDir/batch-new" --concurrency 2
```

同步命令仍可显式选路。输出必须是目录内的相对名称，不能使用绝对路径、`..` 或重复目标。

整批先校验提示词、图片、参数与输出路径，再发送请求；空批次或任一输入不合法时不提交任何任务。结果按输入顺序排列。每行可设置 JSON 布尔值 `auto_retry`、`clean_background` 以及 `input_images_manifest`；未知字段会报错。

## 下载与校验

```powershell
$assetUrl = Read-Host '有效的签名资源 URL'
uv run --locked codex2api-image asset save --url $assetUrl --out "$outDir/asset-new.png"
uv run --locked codex2api-image info "$outDir/asset-new.png"
```

保存全部返回图片。若响应格式与指定扩展名不符，使用实际格式对应的扩展名并报告真实路径；不会重新编码图片。文件和 data URL 均须通过完整图片解码校验。

## 结果与退出码

保存报告包含 `saved[]`、`images[]`（路径、格式、宽高、字节数）、`model`（请求模型）、`requested_n/completed_n`、`warning`；提交/生成还包含尝试记录。Job 另有 job_id、status、terminal、requested_outputs、completed_outputs、asset_count。`completed_n` 是实际保存数，不能与服务端完成数混为一谈。

- `0`：保存命令成功且输出完整；成功的 dry-run、提交受理也为 0。status 的 0 表示查询正常且未报告失败/警告，queued/running 仍未完成。
- `1`：请求 / 配置 / 文件失败、部分成功、job 尺寸不符、服务端警告或失败/取消任务恢复。已保存文件保留。
- `2`：CLI 参数解析错误。

命令异常为 stderr 中的 JSON 错误行；状态查询结果、批量结果及已有图片恢复报告在 stdout JSON 中。失败任务下载成功也不是生成成功，不要只看 HTTP 200、文件存在或单一 ok 字段，需同时核对状态和数量。

`quality_status` 独立于文件保存是否成功：`matched` 表示所有已返回的质量字段都匹配且无缺项，`mismatch` 表示至少一项不同，`unreported` 表示证据不足，`not_requested` 表示未指定固定质量。`quality_source` 标明每张图的值来自结果项、任务资产还是响应顶层。

提交结果的 `route/route_reason/elapsed_ms` 描述客户端选择和耗时。`differences` 列出返回质量、模型或尺寸与请求的差异；`observations` 不包含签名链接。同步尺寸差异或记录质量不符不等同于请求失败，需告知用户，不能直接重发。未提供的字段为 `null`。

## 项目依赖维护

运行依赖只有 Pillow（解码验证）；开发依赖统一放在 `dependency-groups.dev`，不再维护 dev extra。Python 要求 `>=3.11`；更新项目依赖不自动升级全局 uv 或 Python。

v0.5.0 使用 Pillow 13、Pyright 1.1.414，开发环境采用 uv 0.13.15 和 Python 3.15.3。克隆后在仓库根目录使用锁文件同步；依赖升级命令只用于维护。

以下维护命令会修改锁文件或虚拟环境，执行前遵守用户的写入范围确认：

```powershell
uv lock --upgrade
uv sync --locked --group dev
uv run --locked python -B -m unittest discover -s tests -v
uv run --locked pyright
```

需要只读查看升级候选时使用 `uv lock --upgrade --dry-run`。普通调用使用 `uv run --locked`，不应临时安装未声明依赖。
