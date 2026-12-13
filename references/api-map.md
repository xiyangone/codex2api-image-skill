# API Map

基线：[codex2api v3.2.9](https://github.com/james-6-23/codex2api/releases/tag/v3.2.9) 及其队列扩展。运行版本、部署开关、模型目录和实际出图权限需分别核实。

外部 GPT Images 的原生模式由网关 `codex_images_native_enabled` 决定。公开模型目录没有此开关，客户端的 `--images-mode` 只负责提交前校验，不能切换服务。异步 Job 使用 Responses 图片工具，不继承原生 Images 开关。

## 路由职责

| 路由 | 认证 | 职责 |
|---|---|---|
| GET /health | 服务健康检查 | 存活和汇总状态，不证明模型权限 |
| GET /v1/models | API Key | 当前 key 可见的模型目录；不是全部内置模型清单，不证明真实出图可用 |
| POST /v1/images/generations | API Key | 同步文生图 |
| POST /v1/images/edits | API Key | 同步编辑；JSON `images[].image_url` |
| POST /v1/images/jobs | API Key | 异步生成 / 编辑；返回 202 与数值 `job.id` |
| GET /v1/images/jobs/:id | 创建时的同一 API Key | 任务状态和资产；其他密钥返回 404 |
| GET /v1/images/jobs/:id/result | 同一 API Key | 精简状态和资产，不返回原始请求 |
| POST /v1/images/jobs/results | 同一 API Key | 批量只读查询，1–500 个任务 ID |
| GET /v1/images/jobs/:id/output | 同一 API Key | Base64 结果，本 CLI 不通过它获取消费型资产 |
| POST /v1/images/jobs/:id/ack | 同一 API Key | 显式确认清理 delete_after_read 资产，默认不调用 |
| /p/img/... | 签名 URL | 下载资源，不附带 API Key |

Batch 是 CLI 的并发编排，不是独立的服务端 Batch API。

`job status` 读取完整详情并仅输出脱敏字段。`job run` 使用已提交数量，`job wait` 从完整详情恢复数量，后续用精简接口轮询，终态用完整详情核对。公开 `/v1` 没有取消接口，不借用后台权限。

## 本地队列与状态契约

- 排队与执行分开；内存调度窗口和持久化队列容量不是同一个限制。服务端可配置排队上限、等待时间；客户端只控制本次等待预算。
- 状态为 queued → running → succeeded/failed/cancelled。重启只恢复未执行的受管队列项；已运行或来源不明的任务不自动重放。客户端同样不因轮询、下载或服务重启而再次 POST。
- GET 响应包含 `job.id`、`status`、`requested_outputs`、`completed_outputs` 和 `assets`。客户端校验查询 ID 一致性，使用进度字段；缺少 requested_outputs 时从 params_json.n 读取请求数，不拿实际保存数量猜测请求数量。
- succeeded 也可能有 warning 或数量不足；failed/cancelled 也可能保留资产。状态、数量、实际文件分别报告，恢复资产不改变任务终态。
- 客户端采用独立且有限的请求、排队、执行、下载预算，具体参数见 commands.md；计时/等待中断不发送取消请求。

模型目录由当前 key 的账号范围、分组、通道与模型允许/拒绝策略共同筛选。目录缺少图片模型不能证明源码不支持图片；需报告可见范围限制，不能自动放开权限或用真实生成请求探测账号。

## 参数映射

| 参数 | 同步 generate/edit | 异步 job |
|---|---|---|
| prompt/model/quality/output_format/background | 支持 | 支持 |
| style | 不保证上游采用；自动路由选 Job | 服务端追加风格 |
| size | Image 2 系列须为 16 倍数；不自动取整 | 保留准确画布；严格尺寸默认开启，服务端适配上游尺寸 |
| n | CLI 仅接受 1；使用 batch 或 job 生成多张 | 1–4 |
| response_format/moderation/output_compression | 原生只接受 b64_json；桥接可选 url；压缩只用于 JPEG/WebP | 不传递，显式使用时报错 |
| upscale/strict_size/upscale_fit | CLI 将这些控制统一放在 Job，原生拒绝网关别名和 fit | 支持 2k、4k、none，fit 为 pad 或 cover |
| storage_mode/retention_seconds | 不支持 | legacy、temporary、delete_after_read，后两者可指定保留秒数 |
| 输入图 | images 数组 | input_images 数组 |
| 参考图元数据 | input_images_manifest | input_images_manifest |

GPT Image 2 系列的上游尺寸总像素不超过 8,294,400，长短边比例不超过 3:1。Job 的准确画布以服务端生成结果为准，若超分或尺寸保证未落实，应保留图并报告警告，不能在客户端偷偷修图。

## 模型、质量与文本驱动

默认 `gpt-image-2.6-sunburst`、`max`。2.5 的 flare/sunburst 以及 2.6 的基础版、flare/sunburst 均可请求 auto、low、medium、high、xhigh、max。支持日期快照，`-2k/-4k` 是网关分辨率别名，不是独立的原生上游型号。旧 `gpt-image-2` 只使用前四档。

[Sunburst](https://developers.openai.com/api/docs/models/gpt-image-2.6-sunburst) 面向精细构图和编辑；[Flare](https://developers.openai.com/api/docs/models/gpt-image-2.6-flare) 面向快速迭代。不要把网关目录中的无后缀型号视为 Sunburst 的同义词。原生 Images 由部署的上游执行；公开 API 的能力声明不等于该上游对每个参数的保证。

桥接请求的图像模型进入图片工具。文本驱动的选择属于网关：系统设置 → CODEX_IMAGES_MAIN_MODEL → 内置默认。通用 `model` 不等于上游报告的图片模型，`assets[].model` 也不证明实际图像引擎。分别记录请求、实发、驱动、通用响应与图片字段；缺失值不猜测。

## 错误与任务结果

- 瞬时限流、调度队列满等可能返回 429/503；Retry-After 并非总会出现。HTTP 状态、错误 code/type 与实际响应头共同决定能否有限退避；已受理的 queued 任务只继续读取原 ID。
- 401/403、明确内容拒绝和 POST 的未知结果不能自动重发。服务端已进行调度 / 重试，客户端不再堆叠提示词或降档重试链。
- Job 保存 `error_kind`、`status_code`、`upstream_body` 和成功警告 `warning`。成功状态仍可能只完成部分图片。
- 默认查询不加 `include_cache=1`；避免下载未使用的 Base64 缓存。已返回的 cache_b64_json 可用于保存，否则下载 proxy_url/url。
- 资产中 requested_size 与 actual_size 是诊断元数据；最终报告仍以本地文件完整解码得到的宽高为准。

图片 token 计费和后台用量统计由服务端维护。CLI 可保留同步响应中的 usage，不根据模型名自行计算或承诺费用。
