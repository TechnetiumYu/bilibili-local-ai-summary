# BiliAI：B站视频本地转写、总结与论证审查

BiliAI 会在 B站视频页面右下角加入“AI 总结”按钮。点击后，本地服务优先读取视频现成字幕；没有字幕时只下载音频，使用本机 Qwen3-ASR 转写，再由本地 Qwen 文本模型生成报告。

报告包含：

- 按原视频顺序压缩的主要内容，而不只是结论；
- 按真实时间段列出的全部独立论点；
- 每条论点对应的论据、论据类型、隐含前提和合理性判断；
- 整体论证结构、主要风险、可执行建议及仍需核实的内容；
- 原视频观看建议和一条可编辑、可复制的推荐评论；
- 完整转写以及可点击跳转的时间锚点。

所有音频、转写和报告默认只保存在本机。模型不会复制到每个任务目录。

## 支持范围

当前朋友测试版面向：

- 64 位 Windows 10/11；
- Microsoft Edge；
- NVIDIA 显卡，至少 10GB 显存，建议 12GB以上；
- 至少 20GB 可用磁盘空间；
- 可访问 B站、PyPI、PyTorch和 Hugging Face 的网络。

两个 Qwen 模型合计约 9GB。首次安装依赖和模型会耗费较长时间。纯 CPU 和低显存显卡尚未作为正式支持环境。

## 从全新 Windows 开始安装

### 1. 下载源码

在 GitHub 仓库页面点击 `Code → Download ZIP`，完整解压到一个长期保留的目录。不要在压缩包内部直接运行，也不要在安装后移动该目录，因为本机启动器会记录它的位置。

### 2. 安装 Miniconda

从 [Miniconda 官方页面](https://docs.conda.io/projects/miniconda/en/latest/) 安装 64 位 Windows 版本。安装后打开 “Anaconda PowerShell Prompt”。

创建专用环境：

```powershell
conda create -n biliai python=3.13 -y
conda activate biliai
```

### 3. 运行初始化脚本

在已经激活 `biliai` 环境的终端中进入源码目录，然后运行：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\setup_windows.ps1
```

脚本会：

1. 检查 Python、NVIDIA显卡、显存和磁盘空间；
2. 安装 CUDA版 PyTorch 与运行依赖；
3. 让你选择模型、缓存和报告的保存目录；
4. 从 Qwen 官方 Hugging Face 仓库下载两个模型；
5. 生成不会提交到 GitHub 的 `config.json`；
6. 编译并注册 Edge 官方支持的本机消息启动器。

有 D 盘时，默认工作目录是 `D:\BiliAIWorkspace`；没有 D 盘时默认放在当前用户的本地应用数据目录。可以在脚本提示时输入其他绝对路径。

如果已经自行准备好了模型，可先运行：

```powershell
.\setup_windows.ps1 -SkipModels
```

随后修改 `config.json` 中的两个 `model_path`，分别指向 `Qwen3-ASR-1.7B` 和 `Qwen3-1.7B`。

### 4. 加载 Edge 扩展

1. 打开 `edge://extensions`；
2. 开启“开发人员模式”；
3. 点击“加载解压缩的扩展”；
4. 选择源码目录中的 `extension` 文件夹；
5. 刷新已经打开的 B站视频页面。

扩展使用固定 ID `dbcgkkldbcoahmmnmflfpfjfglbeicgb`，因此不同电脑上的本机启动器可以使用同一份安全配置。

## 使用

打开任意形如 `https://www.bilibili.com/video/BV...` 的视频页面，点击右下角“AI 总结”。

- 本地服务未运行时，扩展会自动在后台启动它；
- 新报告会自动打开；
- 报告首页是 <http://127.0.0.1:8765>；
- 需要手动启动时运行 `start.bat` 或 `start.ps1`；
- 需要停止服务时运行 `stop.ps1`。

普通短视频通常较快。长视频会按约 6000 字分块压缩，并逐时间段审查论点，以避免一次性长输入造成显存溢出；一小时、论点密集的视频可能需要十几分钟。

## 文件位置

每个任务保存在：

```text
<工作目录>\jobs\<任务ID>\
  audio.m4s       # 无现成字幕时下载的音频
  transcript.txt  # 完整转写
  summary.md      # 内容总结与论证审查
  comment.txt     # 推荐评论
  job.json        # 视频和任务信息
  error.log       # 失败时的错误堆栈
```

模型保存在 `<工作目录>\models`，不会复制进任务目录。删除某个视频的全部处理结果时，停止服务后删除对应任务 ID 文件夹，再重新启动服务。

## 模型与分析提供者

默认按以下顺序尝试：

1. 配置了 `OPENAI_API_KEY` 时使用 OpenAI Responses API；
2. 配置了 `DEEPSEEK_API_KEY` 时使用 DeepSeek 兼容 API；
3. 本地 `Qwen3-1.7B`；
4. 本地 Ollama；
5. 全部失败时生成明确标记的规则提要。

不配置任何 API Key 时会直接使用本地模型。API Key 只应保存在 Windows 用户环境变量中，不能写入扩展、`config.json`、报告或 GitHub。可运行 `configure_api_keys.ps1` 配置可选 API，再运行 `test_gpt.ps1` 测试 OpenAI连接。

## 常见问题

### 点击按钮显示 `Failed to fetch`

先刷新 B站页面并重新加载扩展。如果本机启动器没有安装，激活 `biliai` Conda环境后重新运行：

```powershell
.\install_native_host.ps1
```

也可以先运行 `start.bat`，再访问 <http://127.0.0.1:8765/api/health>。

### 报告出现 CUDA out of memory

关闭其他占用显存的程序后重试。当前版本会对长转写分层处理，但显存低于 10GB 仍可能失败。

### Hugging Face 模型下载失败

重新运行 `scripts\download_models.py` 即可复用已经下载的文件：

```powershell
python .\scripts\download_models.py --model-root "你的模型目录"
```

### ASR 识别有错字

现有字幕优先于本地 ASR。没有字幕时，Qwen3-ASR 默认按120秒分块，时间戳为粗粒度锚点；人名、产品名和同音词仍可能需要人工核对。

## 安全与隐私

- HTTP服务只绑定 `127.0.0.1`；
- 服务只接受 `bilibili.com/video/BV...` 链接；
- 本机消息启动器只允许固定扩展 ID请求“启动服务”；
- 仓库不包含模型、任务数据、浏览器数据、API Key或构建私钥；
- 使用者应遵守网站条款、版权规则及模型许可证，不应传播无权分发的音频或转写。

## 卸载

先运行：

```powershell
.\stop.ps1
.\uninstall_native_host.ps1
```

然后在 Edge 中移除扩展并删除源码目录。模型和报告不会自动删除；如不再需要，可手动删除所配置的工作目录。

## 开源组件

本项目代码采用 MIT License。Qwen模型、PyTorch、Transformers以及其他依赖各自适用其原始许可证，模型不包含在本仓库中。
