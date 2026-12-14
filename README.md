# video-minutes 视频纪要流水线

输入一个或多个视频地址(B 站、YouTube 等 yt-dlp 支持的站点),自动产出**带时间戳的中文图文纪要**:语音转写与画面理解按时间顺序图文混排,关键帧内嵌、悬停显示对应文字,同时产出 Markdown 与自包含 HTML 阅读版。

> Turn one or more video URLs into timestamped Chinese minutes: local speech-to-text plus a multimodal LLM's segment-wise visual understanding, interleaved chronologically with embedded keyframes, as Markdown and a self-contained HTML reading version.

## 特性

- **纯本地语音转写**:faster-whisper,不出网(模型权重只经 HF 镜像下载一次)。
- **画面理解走自己的端点**:任何 OpenAI 兼容、支持图像输入的模型服务(本地 vLLM/llama.cpp/LM Studio 等均可)。
- **页面去重**:相邻帧灰度差分自适应阈值,静态画面只留一页,token 省 2-3 倍。
- **图文混排 + 悬停气泡**:关键帧缩略图按时间轴与语音/画面文本混排;悬停图片显示该帧显示区间内的完整转写原句(md 用 title 气泡,HTML 用右侧气泡)。
- **批量与资源闸**:视觉并发闸、ASR 并发闸、磁盘水位、失败隔离、断点续跑。
- **不确定就标注**:模型看不清的地方进 `unclear` 清单,不猜、不补全。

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

- Python 3.10-3.12(更新的版本 ctranslate2/onnxruntime 可能没有轮子)
- [ffmpeg](https://ffmpeg.org/)(抽帧、缩略图、音轨)
- [yt-dlp](https://github.com/yt-dlp/yt-dlp)(取片;需在 PATH)
- Python 包:`requirements.txt`(faster-whisper、av<15、requests)
- 一个 OpenAI 兼容的多模态推理端点(支持图像输入)

## 安装

```bash
git clone <repo-url> && cd video-minutes
uv venv --python 3.12 .venv        # 或 python3.12 -m venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp pipeline.env.example pipeline.env   # 按注释修改
```

## 配置

所有可调项都在 `pipeline.env`(模板见 `pipeline.env.example`),常用的:

| 配置 | 说明 |
| --- | --- |
| `VM_ENDPOINT` / `VM_MODEL` | 多模态端点地址与模型 id |
| `VM_FRAME_STEP` / `VM_FRAME_SCALE` | 抽帧间隔(秒)与送模型的帧宽 |
| `VM_SEGMENT_SEC` | 每次视觉请求覆盖的秒数 |
| `VM_ASR_MODEL` / `VM_ASR_BEAM` | 转写模型与 beam(1 快、5 稳、2 折中) |
| `VM_VISION_GATE` / `VM_ASR_GATE` | 端点段级并发 / 本地 CPU 并发 |
| `VM_WORK_ROOT` | 产物根目录 |
| `VM_DEDUP*` | 页面去重开关与阈值 |

推理模型若默认开启思考(输出预算被思考吃掉),设 `VM_DISABLE_THINKING=1`;不同服务端写法不同,常见为 `chat_template_kwargs.enable_thinking=false`。

## 使用

```bash
# 单条
.venv/bin/python run.py "https://www.bilibili.com/video/BVxxxx"

# 批量(带闸、失败隔离、断点续跑)
.venv/bin/python batch.py "<url1>" "<url2>" ...
```

产物布局(`VM_WORK_ROOT`,默认 `~/video-minutes`):

```
~/video-minutes/
├── <视频名>.md        # 终稿(图片链接已重写,顶层直接可渲染)
├── <视频名>.html      # 自包含阅读版(右侧悬停气泡,字体与正文一致)
└── <视频名>/          # 中间文件
    ├── video.json / asr.json / frames/ / segments/ / minutes.json ...
```

断点续跑:任一阶段产物已存在即跳过;某条视频某阶段失败只记一笔,不拖别的 job。

## 站点说明

- **B 站**:游客可取到 480p 左右;大会员画质需 `VM_COOKIES`。
- **小红书**:`xhslink.com` 短链会跳登录页,需先解析出 `www.xiaohongshu.com/discovery/item/<笔记id>?xsec_token=...` 直链再喂;yt-dlp 有专属提取器、免登录可解析;小红书只给单一合流格式(无分离音视频轨),格式选择器已带兜底。
- **其他**:任何 yt-dlp 支持的站点理论上都可以,画质与格式取决于源。
- 部分平台的 AI 字幕可能与视频内容不符,本流水线一律以本地转写为准。

## 已知局限

- 转写速度受本地 CPU 限制(约为实时的 5-10 倍,视机器与模型而定)。
- 小字号代码、密集公式、快速操作在抽帧宽度与间隔的限制下会被压平或跳过——这属于抽帧密度的极限,不是模型漏看;想更细就调小 `VM_FRAME_STEP`。
- 视觉端点只吃图,不会替你把看不清的幻灯片补全,`unclear` 是特性不是缺陷。
- 转写分段边界随 beam 变化:换 beam 必须整条重跑,旧时间戳不跨 beam 复用。

## 免责声明

请仅处理你有权访问的内容,并遵守各平台的服务条款;由此产生的任何滥用行为与作者无关。

## License

[MIT](LICENSE)