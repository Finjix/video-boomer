# video-boomer

批量生成 AI 剧情视频的工作流。生成能力来自 Lumos（Legil）：视频用 Magi-2（图生视频、视频生视频），图片用 GPT-Image-2.6，用户通过飞书扫码登录获得权限。

## 准备

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```
扫码登录需要本机装有 Microsoft Edge 或 Google Chrome。

## 使用

```
.venv\Scripts\python -m boomer login          # 弹出飞书二维码，扫码登录
.venv\Scripts\python -m boomer auth           # 查看登录状态
.venv\Scripts\python -m boomer v2v "提示词" --video src.mp4 --duration 5 --aspect 9:16
.venv\Scripts\python -m boomer i2v "提示词" --image a.png b.png [--audio voice.mp3]
.venv\Scripts\python -m boomer frames first.png last.png --prompt "提示词"
.venv\Scripts\python -m boomer image "提示词" [--image ref.png] --aspect 9:16 --resolution 2K
.venv\Scripts\python -m boomer status <generation_id>
```
生成命令会上传素材、提交、轮询并把结果下载到数据目录的 `output/`（见下文“数据目录”）；`--no-wait` 只提交。视频选项：`--no-audio`、`--enhance`（提示词优化默认关闭）。

接口细节和实测特性（同期声、25fps 重复帧、片尾静止帧等）见 [docs/lumos-magi2.md](docs/lumos-magi2.md)。`probe/` 中是探测脚本：`drive.py` 驱动页面并拦截提交请求（不消耗额度），`capture.py` 记录页面接口调用。

## AI 剧情买量视频工作流

流程：给出方向 → Gemini-neon 发散创意并写分镜，主 agent 审阅 → GPT-Image-2.6 生成场景空镜、首帧关键帧和封面 → Magi-2 首帧生视频（含同期声；同一地点连续的镜头合成一次生成，再按硬切切开）→ Gemini 质检和对齐台词 → ffmpeg 合成成片 → 每秒 2 帧抽帧终审。成片规格：≤40 秒（剧情多长就多长），整体 1.1 倍速，1080p，25fps，CRF 22，AAC 192kbps 44.1kHz，-12 LUFS；带字幕、警示语贴片和 BGM，封面内嵌。

```
.venv\Scripts\python -m boomer.drama new demo --direction D:\方向.txt --sample-video D:\示例视频.mp4 --assets D:\角色 --aspect 16:9
.venv\Scripts\python -m boomer.drama analyze demo
.venv\Scripts\python -m boomer.drama concepts demo
.venv\Scripts\python -m boomer.drama script demo --concept C1 --notes-file <data_dir>\demo\review\concepts.md
.venv\Scripts\python -m boomer.drama plates demo && .venv\Scripts\python -m boomer.drama keyframes demo && .venv\Scripts\python -m boomer.drama cover demo
.venv\Scripts\python -m boomer.drama clips demo && .venv\Scripts\python -m boomer.drama qa demo
.venv\Scripts\python -m boomer.drama edl demo && .venv\Scripts\python -m boomer.drama final demo   # final 之后自动做每秒 2 帧的成片审核（review）
```

- 完整步骤和各环节的审阅要点见 [.claude/skills/drama-ad/SKILL.md](.claude/skills/drama-ad/SKILL.md)。
- 创作规范见 [docs/drama-playbook.md](docs/drama-playbook.md)。
- 数据目录：项目、临时文件和成片都在 `<data_dir>/<name>/` 下（`%APPDATA%\video-boomer\settings.json` 的 `data_dir`，本机为 `D:\ai 成片`；环境变量 `VIDEO_BOOMER_DATA` 可覆盖），不放进仓库。`final` 还会把成片复制一份放在数据目录根下，方便查看。
- 仓库是公开的：团队内部资料（飞书内部文档、组长反馈）提炼的经验只放在本机的 `%APPDATA%\video-boomer\playbook-private.md`，Gemini 会自动读到，不要写进仓库。

资源：
- 字体：思源黑体 SC Heavy（SIL OFL）。
- 警示语贴片：`assets/overlay/`。
- BGM：仓库不带曲库。每个项目用用户提供的曲目，或现找免费开源曲目（CC0 优先，CC BY 需署名），放在 `<data_dir>/<name>/bgm/`，授权记录在同目录 `library.json`。
- 成片最后一镜固定为主角喊「无尽冬日启动」（单独一镜）。
- Gemini-neon key：`.venv\Scripts\python -m boomer gemini-key <key>`（DPAPI 加密存储），也可以用环境变量 `GEMINI_NEON_KEY` 提供。
