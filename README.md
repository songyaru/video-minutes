# video-minutes 视频纪要流水线

输入一个或多个视频地址(B 站、YouTube 等 yt-dlp 支持的站点),自动产出**带时间戳的中文图文纪要**:语音转写与画面理解按时间顺序图文混排,关键帧内嵌、悬停显示对应文字,同时产出 Markdown 与自包含 HTML 阅读版。

> 中文 | [English](README.en.md)

## 特性

- **纯本地语音转写**:whisper.cpp(GPU 加速:Metal/CUDA/Vulkan 自动启用)。
- **画面理解走模型**:任何 OpenAI 兼容、支持图像输入的模型服务(本地 vLLM/llama.cpp/LM Studio/在线模型等均可)。
- **页面去重**:相邻帧灰度差分自适应阈值,静态画面只留一页。
- **图文混排 + 悬停气泡**:关键帧缩略图按时间轴与语音/画面文本混排;悬停图片显示该帧显示区间内的完整转写原句。
- **批量与资源**:支持视觉并发、ASR 并发、失败隔离、断点续跑。
- **浏览器插件**:`extension/` 里带一个 Chrome 扩展,在视频页点一下就排队生成,跑完弹通知直接打开纪要。

## 流程

```
视频地址 ─→ fetch(下载+元数据) ─→ asr(本地转写)
              │                      │
              └→ frames(抽帧+页面去重)┘
                       │
                       ▼
              vlm(分段视觉纪要,并发闸)
                       │
                       ▼
              report(总述+图文混排 md/html)
```

## 依赖

- Python 3.10-3.12
- [ffmpeg](https://ffmpeg.org/):抽帧、缩略图、抽音轨用。
- [yt-dlp](https://github.com/yt-dlp/yt-dlp):开源工具，从源站把视频下载下来的工具,流水线靠命令行调用它。
- [whisper-cli](https://github.com/ggml-org/whisper.cpp):本地语音转写,GPU 加速(Metal/CUDA/Vulkan)。macOS: `brew install whisper-cpp`;Linux/Windows 见项目说明。
- Python 包:`requirements.txt`(运行时只要 numpy;pytest 是跑 `tests/` 的开发依赖)
- 一个 OpenAI 兼容的多模态推理模型，要求支持图像输入

## 安装

> **也可以全部交给 AI 助手**:把本仓库地址发给你的 AI 编程助手(Qoder、Claude Code、Cursor 等),说一句"帮我安装这个仓库,并给一条测试视频生成纪要"——它会照本 README 完成克隆、跑安装脚本、填端点配置、试跑全流程。

一键安装(检测系统依赖 → 建 venv → 装包 → 生成配置 → 冒烟测试,幂等可重跑):

```bash
bash install.sh                                      # macOS / Linux(已实测)
powershell -ExecutionPolicy Bypass -File install.ps1 # Windows(未在实机验证)
```

手动安装:

```bash
brew install ffmpeg yt-dlp whisper-cpp   # macOS;Linux 见上面依赖一节的安装命令
git clone <repo-url> && cd video-minutes
uv venv --python 3.12 .venv        # 或 python3.12 -m venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp pipeline.env.example pipeline.env   # 按注释修改
# 下载 whisper 模型(只需一次)
mkdir -p ~/models/whisper.cpp
curl -L -o ~/models/whisper.cpp/ggml-small.bin "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-small.bin"
```

> Windows 说明:`install.ps1` 与 `install.sh` 逻辑对齐,但未经实机测试;中文输出若报错,设环境变量 `PYTHONIOENCODING=utf-8`;venv 的 Python 在 `.venv\Scripts\python.exe`。

## 配置

所有可调项都在 `pipeline.env`(模板见 `pipeline.env.example`),常用的:

| 配置 | 说明 |
| --- | --- |
| `VM_ENDPOINT` / `VM_MODEL` | 多模态端点地址与模型 id |
| `VM_FRAME_STEP` / `VM_FRAME_SCALE` | 抽帧间隔(秒)与送模型的帧宽 |
| `VM_SEGMENT_SEC` | 每次视觉请求覆盖的秒数 |
| `VM_ASR_MODEL` / `VM_ASR_BEAM` | 转写模型与 beam(1 快、5 稳、2 折中);`VM_ASR_MODEL_PATH` 可指定 GGML 模型路径 |
| `VM_ASR_LANG` | 转写语言:`zh` 固定 / `auto` 自动检测 |
| `VM_REPORT_DIGEST_MAX_CHARS` | 总述素材字符预算,超了按段瘦身(先砍画面条目再砍要点尾部) |
| `VM_VISION_GATE` / `VM_ASR_GATE` | 端点段级并发 / 本地 CPU 并发(单个 batch 进程内的闸) |
| `VM_WORK_ROOT` | 产物根目录 |
| `VM_DEDUP*` | 页面去重开关与阈值 |

## 使用

```bash
# 单条(薄壳:便利参数转环境变量,实际编排由 batch.py 执行)
.venv/bin/python run.py "https://www.bilibili.com/video/BVxxxx"

# 批量(带闸、失败隔离、断点续跑)
.venv/bin/python batch.py "<url1>" "<url2>" ...
```

run.py 的便利参数:`--seg/--step/--asr-model/--asr-beam/--max-height` 覆盖对应配置;`--only N --work <目录>` 只重跑某一段视觉纪要;`--skip fetch frames asr vlm report` 跳过步骤。

**断点续跑与重试**:batch.py 每一步都按"文件在且口径对"检查——`video.json`、`frames.json`、`asr.json`、`seg_NN.json`、`minutes.md` 已存在且段长/抽帧参数一致就跳过,只补缺的部分。换了 `VM_SEGMENT_SEC` 或 `VM_FRAME_STEP`,口径不符的段与帧自动重跑,段数缩水时尾部旧段文件清掉。换 ASR beam 要手动删 `asr.json` 整条重跑(段边界随 beam 漂移)。服务与插件里的「重试」同语义:不删产物,续跑补缺;补不回来就删掉该任务(进回收站)重新生成。

产物布局(`VM_WORK_ROOT`,默认 `~/video-minutes`),终稿与中间文件同在一个视频目录:

```
~/video-minutes/
└── <视频名>/
    ├── video.json / video.mp4 / audio_16k.wav
    ├── frames/                  # 原图与 frames.json;thumb/ 下是 640px 缩略图
    ├── asr.json / asr_transcript.txt
    ├── segments/                # 每段视觉纪要 seg_NN.json(.raw.txt 是模型原话)
    ├── vlm_log/                 # 每段的端点调用记录(token 总账)
    └── minutes.md / minutes.html / minutes.json   # 终稿
```

HTML 与 Markdown 按相对路径引用目录内的帧和视频,整个文件夹拷走或打开都能直接看。

## 浏览器插件(可选)

插件只当遥控器:地址识别、提交任务、看进度、跑完弹通知。真正的下载、转写、抽帧、模型调用都还在本机流水线上,所以**本机要先装好依赖并起一个小服务**。

```bash
.venv/bin/python3 server.py  # 用安装时建好的 venv,默认 http://127.0.0.1:8790
```

服务没起时插件弹窗会直接显示这条启动命令,起好后提示自动收起。

装扩展:Chrome 打开 `chrome://extensions` → 右上角打开「开发者模式」→「加载已解压的扩展程序」→ 选本仓库的 `extension/` 目录。

用法:

- 打开视频页点扩展图标,地址默认取当前标签页,也可直接粘贴别的地址,点「生成纪要」。
- 任意链接上右键「加入视频纪要队列」,不用切走当前页。
- 任务区以目录里的纪要为主数据:已完成的按目录列卡,提交过的任务附五段进度(取片 / 抽帧 / 转写 / 视觉 / 汇总)、用时与日志尾巴。
- 在跑的任务点「取消」:停进程、标为已取消,记录与产物目录都留着,之后可「重试」(续跑补缺)也可「删除」。
- 已完成/已取消的任务与纪要点「删除」:目录移进回收站(`.trash`),可还原也可彻底删除。
- 生成完了 Chrome 会弹通知,点一下在新标签页打开纪要 HTML。
- 折叠的「切换模型(可选)」一节可以临时把看画面的模型换掉(接口地址 / 模型 ID / 密钥三个字段,留空即沿用本机默认,带一个从该地址拉模型列表的按钮),只影响之后提交的任务,不改 `pipeline.env`。

安全边界:服务默认监听 `127.0.0.1:8790`;部署在局域网另一台机器上(比如专门的计算节点)时用 `VM_SERVER_HOST=0.0.0.0` 让别的机器的插件来连——服务本身没有鉴权,读写范围限制在产物目录内(路径穿越已挡),它还能在那台机器上起流水线进程,所以**别把端口转发到公网**。

## 自检

```bash
# 回归测试:合成视频 + mock 端点,不需要真模型,几十秒跑完
.venv/bin/python -m pytest tests/ -q

# 全链路:真视频、真模型、真下载,改完流水线后的最终验收
.venv/bin/python run.py "<测试视频地址>"
```

## 站点说明

- **B 站**:游客可取到 480p 左右;大会员画质需 `VM_COOKIES` 把你的会员账号登录后的 cookies 复制进去。
- **小红书**:`xhslink.com` 短链会跳登录页,需先解析出 `www.xiaohongshu.com/discovery/item/<笔记id>?xsec_token=...` 直链再喂;yt-dlp 有专属提取器、免登录可解析;小红书只给单一合流格式(无分离音视频轨),格式选择器已带兜底。
- **其他**:任何 yt-dlp 支持的站点理论上都可以,画质与格式取决于源。
- 部分平台的 AI 字幕可能与视频内容不符;本流水线不下载平台字幕,转写一律走本地 whisper.cpp(GPU 加速)。

## 免责声明

请仅处理你有权访问的内容,并遵守各平台的服务条款;由此产生的任何滥用行为与作者无关。

## License

[MIT](LICENSE)