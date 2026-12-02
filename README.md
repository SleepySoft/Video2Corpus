# Video2Corpus

把本地音视频和有权处理的网络视频转换成可离线打开、点句回听的语言学习包。优先使用已有字幕；没有可用原文字幕时，可选择本地 faster-whisper 模型转写。译文缺失不影响生成原文学习包。

## 开发环境快速开始

安装 Python 3.11+，并准备同一目录下的 FFmpeg（含 `libmp3lame` 编码器）和 ffprobe。工具已在 `PATH` 时可省略 `--ffmpeg-bin`。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\video2corpus.exe run .\lesson.mp4 --subtitle .\lesson.en.srt --source-language en --output .\library --ffmpeg-bin C:\Tools\ffmpeg\bin
```

使用 UTF-8 的 SRT 或 WebVTT。若已有中文字幕，添加 `--target-subtitle .\lesson.zh.srt`；目标语默认为 `zh-Hans`。旁挂字幕需要与本地媒体版本一致，且由使用者明确选择轨道。源字幕未指定语言时记为未知，不从文件名猜测。

WebVTT 样式标签不会进入学习正文；已有可靠的一对一译文对齐时，保留对应的原文字幕边界，不因合句而丢失译文。

结果目录包含 `study.html`、`audio.mp3`、`source.srt`、`corpus.json` 和 `manifest.json`；有可用译文时另有目标语 SRT。移动时请移动整个结果目录，不要只复制网页。网页不需要启动应用或服务器。

## 转写、补译和恢复

- **离线 ASR：** 安装 `-e ".[asr]"`，运行时传入 `--asr-model C:\Models\faster-whisper-tiny`。该目录需要有完整的 CTranslate2 模型文件（包括 `model.bin` 和 `tokenizer.json`），模型不随程序下载。默认用 CPU，原文语言可自动检测。
- **可选补译：** 只有指定 `--ollama-model MODEL` 才会连接 `127.0.0.1:11434`，且使用已安装的本地模型。程序不启动 Ollama，不提供云翻译。模型未启动或结果不完整时，保留原文与有效译文。
- **恢复：** 用 `video2corpus resume [RUN_ID]` 重跑上次参数并复用已校验产物；`video2corpus retry-translation [RUN_ID] --ollama-model MODEL` 可启用或更换补译模型。默认状态目录为 `%LOCALAPPDATA%\Video2Corpus`，可用 `--workspace` 指定。修改输入、模型或字幕后，下次运行会按当前文件和配置重新判断可复用的阶段。旧发布目录不会被覆盖。

## Windows 桌面

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[desktop,asr,online,package]"
.\.venv\Scripts\videostudy.exe
```

### 打包 Windows 便携版

克隆后，在仓库根目录用 Windows x64、64 位 Python 3.11（已验证 3.11.2）和 PowerShell 构建。首次构建需要联网访问 PyPI、GitHub 和 Hugging Face，并使用 Windows 自带的 `curl.exe`、`tar.exe`：

```powershell
py -3.11-64 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\packaging\requirements-windows.txt
.\packaging\build-windows.ps1 -PortableZip
```

打包默认使用仓库的 `.venv`，不使用系统的 `python`，也不要求先安装本项目。使用其他虚拟环境时可传 `-Python`。脚本会检查解释器和依赖，并在生成 ZIP 前用打包后的 EXE 启动一次测试窗口，不读取或改动日常设置。

正式打包固定生成 `dist\VideoStudy\` 和 `dist\VideoStudy-Windows-x64.zip`；省略 `-PortableZip` 则只构建程序目录。重新打包前请关闭正在从目标目录运行的旧版。如果曾直接运行构建目录里的 EXE，请先把其中的 `output\` 移到安全位置：打包脚本发现该目录会停止，避免覆盖学习包。`-DistPath .\dist\workbench` 可用于需要与正式产物并存的临时测试包。

脚本从上游下载固定版本的 FFmpeg 9.1 Essentials，以及固定修订的 Whisper Tiny（CTranslate2）和 M2M100 418M INT8（CTranslate2），逐文件验证模型资产的 SHA-256，并验证 FFmpeg 压缩包的 SHA-256。默认缓存位于 `build\release-models\` 和 `build\release-ffmpeg\`，有效缓存会复用。仅提前准备模型可运行 `.\packaging\fetch-models.ps1 -Destination .\build\release-models`；如要使用自己的 FFmpeg，可传 `-FFmpegBin C:\Tools\ffmpeg\bin`。

Git 只保存源码和构建配方，不保存权重、缓存或二进制发布包。此流程复现默认依赖和模型版本，不保证生成的 ZIP 逐字节相同。解压整个目录后运行 `VideoStudy.exe`，不要单独搬运 EXE；默认转写和补译不需要再下载模型。脚本用于本机构建；对外分发前，还需核对随包工具和 Python/Qt 依赖的再分发条款并随附所需声明和材料。当前没有安装向导或自动更新。

**便携版开箱即用：** 「输出与模型设置…」里的两个模型字段均可留空。没有可用原文字幕时，内置 Whisper Tiny 在 CPU 上转写；没有可用译文时，内置 M2M100 INT8 在 CPU 上补译。带原文字幕时请选择对应的原文语言（未标明语言的字幕不会自动猜测语种）；没有字幕时，转写可自动检测。默认支持英、日到简体中文，基础译文质量因语种与素材而异。网络导入本身仍需联网。

**进阶配置（可选）：**

- **提高转写准确度：** 下载 CTranslate2 格式的 `faster-whisper-base` 或 `faster-whisper-small`。在「本地语音识别模型」选择含 `model.bin` 和 `tokenizer.json` 的完整目录；大模型通常耗时更长。当前转写仍用 CPU，未提供 GPU 开关。清空设置可切回 Tiny。
- **换用更强的翻译模型：** 安装并启动 Ollama，例如运行 `ollama pull qwen2.5:3b`，然后在「本地 Ollama 模型名」填 `ollama list` 中的模型名。若需 GPU，按 Ollama 的硬件支持配置；可用 `ollama ps` 查看模型实际用到的设备。平台或手工译文优先；Ollama 未补齐的条目仍用基础模型。已有学习包可选中「重试补译」；清空 Ollama 设置后重试不会沿用旧模型，有内置翻译模型时会用它补译。

桌面使用方式：

1. 多选文件、添加目录（含子目录），或把文件和目录拖入窗口。也可每行粘贴一个网络链接并点击「解析链接」。预览只查元数据：Bilibili 视频默认选择链接指定的 P，未指定则选 P1；同一视频的其他分 P 可单独勾选。合集默认不勾选；在合集内勾选视频后，同一分 P 的独立勾选会暂时停用，取消合集中的勾选则恢复原状态。所选合集视频按平台顺序排在批次中首次出现该合集的位置。合集内的多 P 视频取 P1，其他 P 仍可单独选。确认「加入队列」后才创建去重后的任务，「开始勾选项」才会下载。
2. 选好原文语言和待处理条目后点击「开始勾选项」。本地可用 `视频名.en.srt` / `视频名.srt` 作为原文、`视频名.zh-Hans.srt` 作为默认译文；本地和在线条目都能用「指定字幕」覆盖。平台不提供原文语言时，可明确选择语言以匹配字幕轨，否则便携版会尝试内置 ASR。
3. 队列按顺序处理，单项失败不会阻塞后续项。每行显示当前阶段、处理量和估算进度；下载按字节，音频与转写按媒体时长，补译按已处理句数。总量未知时不虚报阶段百分比。底部进度按本批任务等权汇总，失败项计入已处理但不会显示为成功。
4. 学习包默认保存在项目根目录的 `output\`，便携版保存在 EXE 同级的 `output\`，例如 `output\003 - 视频标题\`。编号是任务处理时的列表行号，跳过未勾选项不会重排编号。同名的新结果会加 ` (2)` 等后缀，不覆盖旧包；内容不变时可复用原包。旧的默认用户目录不再用于新输出，旧包不自动迁移；仍可在「输出与模型设置…」指定其他目录。点击每行「打开目录」可定位该结果，双击可打开学习页。缓存和设置位置不变，队列列表本身不跨重启保存。

网络导入使用 yt-dlp，优先支持公开 Bilibili 视频、分 P、合集及可直接下载的媒体链接。只处理有权下载的媒体，不导入 Cookie，不绕过登录、付费、DRM 或地区限制。可用性受平台和网络影响；界面会报告解析或下载失败。当前 CLI 保留单文件处理，批量入口在桌面。

## 验证与边界

```powershell
$env:VIDEO2CORPUS_TEST_FFMPEG_BIN = 'C:\Tools\ffmpeg\bin'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

内封字幕、人工校订和 Anki 尚未实现。原始设计和验收标准见 [design.md](./docs/design.md)。
