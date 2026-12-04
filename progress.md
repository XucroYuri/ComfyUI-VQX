# 开发进度

## 首个联调切片

- ComfyUI 注册类 `VQXLoadObservations` 接受 `path`。读取宿主输入目录下的结果文件，返回 `report` 与原始 `observations_jsonl`。示例工作流将 `report` 连到内置 `PreviewAny`。
- 随仓库附带的 [夹具](fixtures/vqx-observations.jsonl) 来自引擎的 `examples/dimensions/observations.jsonl`，包含 32 × 18 的成功项、同内容的两个来源和一条坏图错误。
- 八项标准库单元测试通过。隔离 ComfyUI `0.46.0`（`0072b8680`）与前端 `1.59.10` 提供节点注册、模板列表和模板文件，模板接口返回内容与工作流文件一致。用模板的节点与连线入队，内置小样回执为 `ok=1 | error=1`。浏览器画布导入尚未完成实测。生产服务在验证期间保持运行。
- 同一个隔离宿主通过 `/prompt` 排队真实 CLI JSONL，`/history/{prompt_id}` 返回 `ok=2 | error=1`，显示 `样图 甲.png` 的 37 × 19、`第二张.jpg` 的 8 × 57 和 `损坏.png` 的错误。把第二个输出接到文本预览后，回传内容与原文件逐字节相等，重复来源仍在原始记录内。
- 复跑同一个输入路径时，覆盖为空文件后得到零条记录提示。坏 JSON 和未知协议分别报告对应文件与行号。

复跑命令见 [README](README.md)。API 调用中，`VQXLoadObservations` 使用 `inputs.path`，`PreviewAny.inputs.source` 接 `["1", 0]` 时预览 `report`，接 `["1", 1]` 时预览原始 JSONL，其中 `"1"` 为加载节点的 ID。

## 下一里程碑

与引擎侧约定 `Manifest/v1` 和 `Job/v1` 的提交、状态、结果路径及错误语义，然后交付从本地批次提交到再次回读的 CPU 工作流。验收一次新批次和一次宿主重启后的回读，核对任务 ID、图像来源、成功计数和逐图错误。
