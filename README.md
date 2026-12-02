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
生成命令会上传素材、提交、轮询并把结果下载到 `output/`；`--no-wait` 只提交。视频选项：`--no-audio`、`--enhance`（提示词优化默认关闭）。

接口细节见 [docs/lumos-magi2.md](docs/lumos-magi2.md)。`probe/` 中是探测脚本：`drive.py` 驱动页面并拦截提交请求（不消耗额度），`capture.py` 记录页面接口调用。
