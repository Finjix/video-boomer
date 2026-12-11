# video-boomer

批量生成 AI 剧情视频的工作流。视频来自 Lumos（Legil）的 HappyWan（图生视频、视频生视频），用户通过飞书扫码登录获得权限；图片用 Codex 内置的 image_gen（`imagegen` skill，无头运行 `codex exec`，走 Codex 应用的 ChatGPT 登录，不需要 API key）。

## 准备

运行环境和依赖都用系统级的，不建虚拟环境：

```
python -m pip install -r requirements.txt
```
另需系统 PATH 中的 ffmpeg / ffprobe。扫码登录需要本机装有 Microsoft Edge 或 Google Chrome。

## 使用

```
python -m boomer login          # 弹出飞书二维码，扫码登录
python -m boomer auth           # 查看登录状态（登录由 lumos-api 包管理，与 video-reskin 共用一份）
python -m boomer v2v "提示词" --video src.mp4 --duration 5 --aspect 9:16 [--mode reference|edit|extend]
python -m boomer i2v "提示词" --image a.png b.png [--audio voice.mp3]
python -m boomer frames first.png last.png --prompt "提示词"
python -m boomer image "提示词" [--image ref.png] --aspect 9:16 --data D:\工作目录 [--out out.png]
python -m boomer status <generation_id>
```
生成命令会上传素材、提交、轮询并把结果下载到工作目录的 `output/`（工作目录用 `--data DIR` 指定，`--out` 可改输出路径）；`--no-wait` 只提交。视频选项：`--duration 2-45` 或 `auto`（模型定时长）、`--resolution 480P/720P/1080P`（默认 1080P）、`--no-audio`。`image` 调用 Codex 生图（约 1 分钟一张），输出按画幅居中裁成精确比例；找不到 Codex 时用环境变量 `CODEX_EXE` 指向 `codex.exe`（默认用 PATH 上的 `codex`，或已安装的 Codex 应用里最新版本自带的那个）。

接口细节和实测特性（同期声、24fps、背景动态、语速等）见 [docs/lumos-happywan.md](docs/lumos-happywan.md)。`probe/` 中是探测脚本：`drive.py` 驱动页面并拦截提交请求（不消耗额度），`capture.py` 记录页面接口调用。

## AI 剧情买量视频工作流

流程：给出方向 → 主 agent 拆解示例、发散创意、先用大白话写通故事再写分镜并自审（创作文件规范见 [docs/drama-script-spec.md](docs/drama-script-spec.md)）→ 盲读：不带上下文的子代理只读观众能看到的画面和台词，复述故事，通过了才开始生成 → Codex image_gen 生成场景空镜、站位母版（每个地点一张主机位全景，人物按站位图站好，同地点首帧都参考它）、首帧关键帧和封面 → HappyWan 首帧生视频（含同期声；同一地点连续的镜头合成一次生成，再按硬切切开）→ 逐镜质检：主 agent 看抽帧联系表，Gemini 只转写台词并给出时间（每组生成完就质检）→ ffmpeg 合成成片 → 每秒 2 帧抽帧终审（主 agent 逐张看，Gemini 逐镜盲转写台词，再开一个新子代理只看联系表和字幕做成片盲看）。Gemini 只做语音转写，创意和画面判断都由主 agent 完成。成片规格：≤60 秒（剧情多长就多长），整体 1.2 倍速，1080p，24fps，CRF 22，AAC 192kbps 44.1kHz，-12 LUFS；带字幕、警示语贴片和 BGM，封面内嵌。转横竖版按原脚本用另一画幅重新生成（`variant` 命令复制脚本，主 agent 只改构图字段），剧情、台词和 BGM 不变；横竖版可以并发出。

```
python -m boomer.drama new demo --direction D:\方向.txt --sample-video D:\示例视频.mp4 --assets D:\角色 --aspect 16:9
python -m boomer.drama analyze demo           # 示例视频抽帧联系表 + 台词转写；主 agent 据此写 analysis/*.json
                                               # 主 agent 写 concepts.md、script.json
python -m boomer.drama check demo              # 机械检查 + script.md 审阅表 + review/viewer.md 盲读材料，每次存一版 script.v<N>.json
# 开一个新子代理盲读 review/viewer.md，结果记进 review/blind_script.md（结论：通过）后 images 才会跑
python -m boomer.drama variant demo demo_v --aspect 9:16   # 要竖版时：复制脚本，主 agent 按 9:16 改构图后再 check
python -m boomer.drama images demo demo_v      # 空镜、站位母版、首帧、封面一次画完，生成 review/keyframes.jpg
python -m boomer.drama clips demo demo_v       # 片段组生成、切开，并逐镜质检
python -m boomer.drama edl demo demo_v
python -m boomer.drama final demo demo_v       # 渲染，并自动做成片审核（review）
```
每条命令都要加 `--data D:\工作目录`（上面为简洁省略了），或者把项目写成完整路径。生成和剪辑命令可以一次写多个项目（一条片的两个画幅、或一批片），它们并发运行、共用 `--workers`。

- 完整步骤和各环节的审阅要点见 [.claude/skills/drama-ad/SKILL.md](.claude/skills/drama-ad/SKILL.md)。
- 创作规范见 [docs/drama-playbook.md](docs/drama-playbook.md)，创作文件格式见 [docs/drama-script-spec.md](docs/drama-script-spec.md)。
- 工作目录：没有固定位置，每次由用户指定。项目、临时文件和成片都在 `<工作目录>/<name>/` 下，不放进仓库。每条命令加 `--data <工作目录>`，或者把项目写成完整路径（`D:\工作目录\demo`，工作目录取它的上一级），也可以设环境变量 `VIDEO_BOOMER_DATA`；都没给时命令报错退出。`final` 还会把成片复制一份放在工作目录根下，方便查看。
- 仓库是公开的：团队内部资料（飞书内部文档、组长反馈）提炼的经验只放在本机的 `%USERPROFILE%\.video-boomer\playbook-private.md`，主 agent 写脚本前自己读，不要写进仓库。

资源：
- 字体：思源黑体 SC Heavy（SIL OFL）。
- 警示语贴片：`assets/overlay/`。
- BGM：仓库不带曲库。每个项目用用户提供的曲目，或现找免费开源曲目（CC0 优先，CC BY 需署名），放在 `<工作目录>/<name>/bgm/`，授权记录在同目录 `library.json`。
- 成片台词里至少提到一次「无尽冬日」（哪一镜都行），结尾不固定口号镜头。
- Gemini key（只用于语音转写）：`python -m boomer gemini-key <key>`（DPAPI 加密存储），也可以用环境变量 `GEMINI_NEON_KEY` 提供。
