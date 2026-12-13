# 故障处理与验证边界

## 四层证据分开记录

1. `/health` 成功：传输和健康入口可达。
2. `models` 成功：当前 API Key 能读取自身可见目录，不等于有图片模型权限。
3. 图片请求被接受 / job 可查询：该次业务请求状态可读。
4. 图片已下载并完整解码：文件存在且尺寸、格式可确认；内容质量仍需目视验收。

没有账号时，不自动执行生图、登录、发码或账号探测。可完成 dry-run、单元测试、类型检查和模拟接口验证，但不能声明端到端生图通过。

## 认证配置

默认读取专用配置：显式命令参数 → CODEX2API_* 进程变量 → 指定文件或 skill 的 .env。默认服务地址为 http://127.0.0.1:8080/v1。不使用 OPENAI_* 后备值；这避免将本地密钥发往其他工具遗留的服务地址。

显式 `--codex-local` 只使用当前 Codex 活动提供商的本机回环连接信息。它不能与其他连接参数混用，也不会将凭据写进项目。执行 `doctor` 查看当前环境、服务健康、认证和默认模型可见性，不产生图片请求。

明确指定的 env 文件不存在、密钥缺失或为空时直接报错。配置对象、错误体与日志不得泄露密钥。不要把 API Key 直接放进 shell 命令历史。

## 分类处理

| 现象 | 处理 |
|---|---|
| 401/403 | 检查专用 API Key 和权限，不重试提示词 |
| 429/503 + Retry-After | 用户启用 auto-retry 后有限退避；等待超过剩余预算时停止并报告 |
| 503 但没有可用退避信息、无账号、额度已耗尽 | 报告服务 / 账号池状态，不盲目连续生成 |
| 明确内容拒绝、image_output_rejected、policy_* | 保留脱敏证据并停止，不换话术或降档尝试 |
| POST 连接 / 读取超时，未拿到可靠结果 | outcome_unknown；不能判断是否已经受理，不自动重发 |
| models 中没有图片模型 | 报告当前 key 可见目录缺少目标模型；账号范围、分组、通道或模型策略都可能影响，不直接判定版本不支持、不自动探测生成 |
| job 持续 queued | 任务已受理但尚未取得执行容量；先 job status，不重复提交，也不把排队当作提示词失败 |
| job 等待超时 | 根据 error.phase 区分 queue/execution；保留 job_id，用同一 Key 执行 job status/wait，调整对应预算，不新建任务 |
| 中断 job wait | 只结束本次客户端等待，服务端任务未取消；按报告的 ID 续查 |
| job 成功但 warning 非空或图片数不足 | 保留已保存文件，报告部分成功，退出码非零 |
| job failed/cancelled 但 asset_count 大于零 | 显式 job download 取回已有图片；返回非零及原错误，不能称为生成成功 |
| job 下载失败或 phase=download | 用 job download 重新读取现有任务并取得资源；不要再次 job run |
| 请求 max 但返回 medium | 先查看 `requested_model`、`requested_quality` 和 `observations[].quality_source`。`quality_status=mismatch` 表明返回值与请求不符，不能从通用响应型号推断实际引擎或降档原因。保留成品，未经授权不重发。 |
| job 物理尺寸不符 | 保留原图，报告期望与实际尺寸，不本地缩放 |
| 输出已存在、路径越界或文件无效 | 拒绝写入；修正位置后下载已有任务，不重生成 |
| 图片 URL 重定向 | 客户端不会携带凭据追随重定向；先核对资源地址和服务反代配置 |

原生模式拒绝网关别名、URL 返回、遮罩与部分流式参数。精确尺寸和 2K/4K 别名使用 `auto` 或 `job run`。旧 Image 2 请显式指定 `--quality high` 等受支持档位。`max` 是请求值，必须核对 `observations` 和 `differences`。文本驱动属于服务端，不能当作实际图片模型。

本地图片队列扩展将排队与执行分开。CLI 默认排队 900 秒、执行每张 900 秒、整组下载 900 秒，不再共用一个 900 秒总预算；显式 execution-timeout 是整个任务的值。服务端允许长时间排队不意味着客户端必须等待 24 小时。公开 API 没有取消路由，不猜测路径或借用后台接口取消。

## 错误报告

命令异常在 stderr 输出 JSON 错误行；包含可用的 route、status_code、error_kind、body、retry_after、job_id、outcome_unknown 和 attempts。任务错误另提供 phase、当前状态/进度或 next_command 等恢复信息。响应体会脱敏，超大错误体可能截断。

默认进度也是 stderr JSON 行，带 `event=job_progress`，只有状态或数量变化才输出；解析时逐行处理，或用 --no-progress 关闭。stdout 保留一次最终结果。job status 的查询结果、job download 的资产恢复结果以及批量结果都在 stdout；失败/取消状态或警告仍返回 1。batch 的最终结果按输入顺序排列，failed 大于零时退出码为 1。

保存失败不触发第二次生成。部分落盘时报告 saved 或 partial_path；不要把残缺文件作为成功产物。

## 文件验证

info 和保存流程使用 Pillow 校验结构后重新打开并完整解码，拒绝截断图片；支持 PNG、JPEG、WebP、GIF。单个下载 / 校验文件上限 64 MiB，动画最多 256 帧，并启用解压炸弹告警拦截。

实际格式不符时调整文件扩展名而不重新编码，最终路径以 saved 为准。文件存在检查之外，还使用排他创建防止并发覆盖。输出不得经过符号链接或目录连接，也不能逃出指定目录。

## 维护验证

```powershell
uv run --locked python -B -m unittest discover -s tests -v
uv run --locked pyright
```

离线测试使用合成图片、临时目录和模拟 HTTP；不需要账号或真实图片请求。测试通过不替代真实出图及视觉验收。
