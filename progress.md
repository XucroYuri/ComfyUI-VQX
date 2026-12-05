# 开发进度

## 首个联调切片

- ComfyUI 注册类 `VQXLoadObservations` 接受 `path`。读取宿主输入目录下的结果文件，返回 `report` 与原始 `observations_jsonl`。示例工作流将 `report` 连到内置 `PreviewAny`。
- 随仓库附带的 [夹具](fixtures/vqx-observations.jsonl) 来自引擎的 `examples/dimensions/observations.jsonl`，包含 32 × 18 的成功项、同内容的两个来源和一条坏图错误。
- 八项标准库单元测试通过。隔离 ComfyUI `0.46.0`（`0072b8680`）与前端 `1.59.10` 提供节点注册、模板列表和模板文件，模板接口返回内容与工作流文件一致。用模板的节点与连线入队，内置小样回执为 `ok=1 | error=1`。浏览器画布导入尚未完成实测。生产服务在验证期间保持运行。
- 同一个隔离宿主通过 `/prompt` 排队真实 CLI JSONL，`/history/{prompt_id}` 返回 `ok=2 | error=1`，显示 `样图 甲.png` 的 37 × 19、`第二张.jpg` 的 8 × 57 和 `损坏.png` 的错误。把第二个输出接到文本预览后，回传内容与原文件逐字节相等，重复来源仍在原始记录内。
- 复跑同一个输入路径时，覆盖为空文件后得到零条记录提示。坏 JSON 和未知协议分别报告对应文件与行号。

复跑命令见 [README](README.md)。API 调用中，`VQXLoadObservations` 使用 `inputs.path`，`PreviewAny.inputs.source` 接 `["1", 0]` 时预览 `report`，接 `["1", 1]` 时预览原始 JSONL，其中 `"1"` 为加载节点的 ID。

## WD 标签与混合文件联调

- `VQXLoadObservations` 可按输入顺序读取尺寸及 WD 标签结果。同一个资产的两种观察都参与计数。显示 `bad_hands`、`bad_anatomy`、`watermark`，原始端口保留日志空白、行尾和额外字段。
- 18 项测试覆盖尺寸兼容、WD 合法端点、超大整数、指数溢出、字段缺失、检测器与维度不匹配，以及诊断行号。20,000 行尺寸夹具的两种读取实现返回相同结果。30 对测量的中位时间从 99.357 ms 降到 75.514 ms。[基准数据](../VQX(vision_quality_evaluation_engine)/benchmarks/round-11-reader.json)
- 在隔离的 ComfyUI `0.46.0` CPU 进程中成功入队真实 WD 文件、同路径换入的尺寸和 WD 混合文件，以及原尺寸示例。两个文本端口同时接入 `PreviewAny`，混合文件显示 `ok=2 | error=2`，三个任务的原始端口都回传与输入逐字节相同的 JSONL。进程已关闭。[节点说明](README.md)

## 尺寸批次与重启恢复

- `VQX Submit Batch` 扫描输入目录下的图片，持久化清单并同步运行 CPU 检测。`VQX Batch Results` 可用 ID 独立查询数据库进度，并回读最近发布的观察。重复提交复用同一批次目录，显式续跑跳过扫描。模板把状态和逐图报告接到 `PreviewAny`。[批次工作流](example_workflows/vqx-run-dimensions-batch.json)
- 隔离 ComfyUI 0.46.0 从模板接口取出工作流并排队。正常用例含一个成功与一个逐图错误，重复提交与重启后回读一致。中断用例在第一项提交后退出宿主，重启查询得到 1 项成功、1 项待处理且报告未发布。用同一个 ID 续跑后两项成功，原始端口与独立检测逐字节一致。[联调证据](../VQX(vision_quality_evaluation_engine)/benchmarks/round-12-comfy-verification.json)

- 支持 `expected_batch` 的引擎核对检测实际使用的清单后才打开状态库。显式续跑的清单解析与身份计算从两次减至一次，重复提交从三次减至两次。清单在选定 ID 与进入检测之间被替换时，回归验证拒绝写库与发布。旧引擎继续支持原有提交和续跑。隔离宿主重启及旧报告摘要复核通过。[基准](../VQX(vision_quality_evaluation_engine)/benchmarks/round-33-comfy-batch-binding.json) · [宿主验证](../VQX(vision_quality_evaluation_engine)/benchmarks/round-33-comfy-verification.json)

- 支持 `scan_batch` 的引擎从写入的条目计算暂存批次 ID，提交只重新解析最终目录的清单。新增权限回归覆盖可写但无法重新打开的暂存清单。并发两个等价但排版不同的提交保留首份清单。2,048 项单来源的重新扫描提交中位耗时 112.482 → 100.629 ms。实际宿主中断、重启及旧引擎兼容测试通过。[节点基准](../VQX(vision_quality_evaluation_engine)/benchmarks/round-34-comfy-submit.json) · [宿主验证](../VQX(vision_quality_evaluation_engine)/benchmarks/round-34-comfy-verification.json)

## 观察报告逐行读取

- 普通对象行跳过整行空白检查和默认解码器的空白查找。尺寸行复用已验证的整数值，WD 和错误行按原格式显示。仍保留原始行、第一处错误及 Python 更改整数位数限制后的诊断。三版 Python 各核对 5,700 个不同输入，新增三项回归覆盖错误顺序和解析边界。[读取回归](tests/test_observations.py)
- 本机 ComfyUI Python 的 44 组交错实测中，20,000 条混合报告的读取中位耗时从 118.127 降到 110.282 ms。2,048 项单来源批次的完整结果节点从 15.330 降到 13.991 ms，512 项四来源从 10.886 降到 9.998 ms。三路输出与冻版一致，隔离宿主的中断恢复通过。[原始样本](../VQX(vision_quality_evaluation_engine)/benchmarks/round-43-observation-replay.json)

## 下一里程碑

扩展到 WD 的批次提交与查询，并验证异步调度与取消。
