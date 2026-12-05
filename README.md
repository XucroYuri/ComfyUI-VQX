# ComfyUI-VQX

在 ComfyUI 画布上查看 VQX 引擎生成的图像尺寸、WD 标签分数和单图错误。节点读取 `Observation/v1` JSONL，使用 ComfyUI 自带的 `Preview as Text` 展示结果。

## 打开示例工作流

1. 将本仓库放到 ComfyUI 的 `custom_nodes/ComfyUI-VQX`，或在该位置创建指向仓库的目录链接。启动宿主后可在 `VQX` 分类找到 `VQX Load Observations`。节点只使用 Python 标准库。
2. 在 ComfyUI 的 **Browse Templates** 中打开 **ComfyUI-VQX** 下的 **vqx-read-image-dimensions**，也可将 [工作流 JSON](example_workflows/vqx-read-image-dimensions.json) 拖到画布。示例使用 `example://dimensions` 直接读取 [随仓库附带的引擎输出](fixtures/vqx-observations.jsonl)。[ComfyUI 官方模板入口](https://docs.comfy.org/custom-nodes/workflow_templates)
3. 点击 **Run**。`Preview as Text` 显示 `ok=1 | error=1`，成功项为 `tile.png` 的 `32 × 18`，失败项为 `truncated.png` 的解码报错。

## 回读自己的结果

使用已安装的 VQX 引擎生成观察文件，将 `COMFY_INPUT_DIR` 设为宿主实际使用的输入目录。WD 检测需要本地 ONNX 模型及词表，将 `WD_MODEL_DIR` 设为它们所在的目录。

```bash
COMFY_INPUT_DIR=/path/to/ComfyUI/input
WD_MODEL_DIR=/path/to/wd-model
vqx scan ./images --out ./manifest.jsonl
vqx detect --manifest ./manifest.jsonl --detector dimensions \
  --out "$COMFY_INPUT_DIR/vqx-observations.jsonl"
vqx detect --manifest ./manifest.jsonl --detector wd-tags --model-dir "$WD_MODEL_DIR" \
  --out "$COMFY_INPUT_DIR/vqx-wd.jsonl"
```

把工作流的 `path` 改为 `vqx-observations.jsonl` 或 `vqx-wd.jsonl` 后运行。也可填写 `vqx/batch.jsonl` 这样的输入目录相对路径。每次排队都会重新读取文件，同名文件更新后可直接再次运行。

| 节点输出 | 内容 |
| --- | --- |
| `report` | 观察记录的成功和失败计数。逐行显示原始像素宽高、WD 分数或错误。文件标签优先使用 `source`，其次是 `sources` 中第一个可用路径，最后使用 `asset`。 |
| `observations_jsonl` | 完整的 UTF-8 JSONL 文本，保留原字段、顺序、空白与换行。可接入第二个 `Preview as Text` 查看。 |

尺寸行使用 `detector=dimensions`、`dimension=image.size` 和整数 `width`、`height`。WD 行使用 `detector=wd-tags`、`dimension=image.tag_signals`，成功值包含 `[0, 1]` 范围内的 `bad_hands`、`bad_anatomy` 和 `watermark`。两种观察可按任意顺序出现在同一文件中，计数按记录计算，同一资产可有多项观察。模型分数用于人工复核。

每行使用 `schema=Observation/v1` 和 SHA-256 资产 ID。失败行用 `value=null` 和非空 `error`，仍作为结果展示。空文件或仅含空白行的文件显示零条记录。无效 UTF-8、JSON、未知协议或必需字段不符合约定时，本次运行停止并显示文件名和行号。

## 在节点中运行尺寸批次

在 ComfyUI 使用的 Python 环境中安装支持 `Job/v1` 的当前 VQX 引擎。将 `VQX_ENGINE_DIR` 设为引擎仓库路径，在该 Python 环境执行 `python -m pip install "$VQX_ENGINE_DIR"`。尺寸批次只需要基础依赖。把要检测的图片目录放在 ComfyUI `input` 下。

1. 在 **Browse Templates → ComfyUI-VQX** 打开 **vqx-run-dimensions-batch**，或拖入 [批次工作流](example_workflows/vqx-run-dimensions-batch.json)。在 **VQX Submit Batch** 的 `directory` 填入相对于 `input` 的目录并排队。试用模板时，可将引擎的 `examples/dimensions/images` 复制到 `input/vqx-example`。
2. 节点在这次 ComfyUI 队列中同步运行 CPU 检测，返回 `batch`。**VQX Batch Results** 显示 `Job/v1` 与逐图报告。`ok` 是已提交成功的资产数，`pending` 包含尚未成功的资产。`report_available` 表示已经发布过报告。逐图错误出现后，该批次仍可续跑。
3. 以后只查询时，在独立的 **VQX Batch Results** 节点粘贴完整 `sha256:…` ID，并将 `job_status` 或 `report` 接到 **Preview as Text**。需要恢复检测时，将同一 ID 填到 **VQX Submit Batch** 的 `resume_batch`。续跑使用原清单与已提交的成功项。要扫描当前目录内容，清空 `resume_batch` 再排队。

批次文件放在 ComfyUI 的 `output/vqx-batches/<摘要>/` 下，包含 `manifest.jsonl`、`state.sqlite` 和发布后的 `observations.jsonl`。重启后保留目录和引擎运行环境即可继续。首次运行中断并且未看到 ID 时，可从输出目录的批次子目录名加上 `sha256:` 恢复 ID。`job_status` 的计数反映查询时的数据库进度，`report` 和 `observations_jsonl` 来自最近一次完整发布。

支持 `scan_batch` 的引擎在生成暂存清单时计算批次 ID。检测通过 `expected_batch` 用最终目录中实际读取的清单核对该 ID，再打开 SQLite。清单或检测设置变化导致 ID 不匹配时，检测保留已有状态库和报告。较早的 `Job/v1` 引擎继续使用独立身份查询。

## 复跑验证

在仓库根目录执行单元测试。

```bash
python3 -B -m unittest discover -s tests -v
```

在本机的现有 ComfyUI Python 环境启动隔离 CPU 实例。以下命令在仓库内建立临时目录，复制宿主入口以使用独立的路径配置，回环端口使用 `8319`。

```bash
VQX_REPO=$(pwd -P)
VQX_HOST=/mnt/AIGC/apps/comfyui/ComfyUI
mkdir -p -- "$VQX_REPO/.smoke"
VQX_RUN=$(mktemp -d "$VQX_REPO/.smoke/host.XXXXXX")
mkdir -p -- "$VQX_RUN"/{input,custom_nodes,launch,tmp,cache,config,data,state}
ln -s -- "$VQX_REPO" "$VQX_RUN/custom_nodes/ComfyUI-VQX"
cp -- "$VQX_HOST/main.py" "$VQX_RUN/launch/main.py"
XDG_CACHE_HOME="$VQX_RUN/cache" XDG_CONFIG_HOME="$VQX_RUN/config" \
XDG_DATA_HOME="$VQX_RUN/data" XDG_STATE_HOME="$VQX_RUN/state" TMPDIR="$VQX_RUN/tmp" \
PYTHONPATH="$VQX_HOST" "$VQX_HOST/.venv/bin/python3" -B "$VQX_RUN/launch/main.py" \
  --base-directory "$VQX_RUN" --cpu --offline --disable-assets \
  --database-url 'sqlite:///:memory:' --disable-auto-launch --listen 127.0.0.1 --port 8319 \
  --disable-all-custom-nodes --whitelist-custom-nodes ComfyUI-VQX
```

打开 `http://127.0.0.1:8319/` 并按上文运行模板。回读真实引擎产物时，在第二个终端将结果文件复制到本次运行目录的 `input` 子目录，再修改节点的 `path`。结束时在宿主终端按 Ctrl+C。

已在 ComfyUI `0.46.0`（`0072b8680`）、前端 `1.59.10`、Python `3.13.12` 上验证两个模板的 CPU 队列和模板接口，包括中断后重启并续跑尺寸批次。示例依赖宿主内置的 `PreviewAny`。浏览器画布导入尚未完成实测。[开发进度](progress.md)
