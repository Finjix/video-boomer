# video-boomer

批量制作《无尽冬日》真人剧情广告。主创在当前对话里写故事和分镜、看画面、决定怎么剪，程序负责其余的事：

- **参考图**　程序按脚本画站位图，Lumos 的 Nano Banana 3 画道具、空景、站位母版和关键帧，主创逐张审核。
- **片段**　Lumos 的 Seedance 2.6 照着定妆照和这些图生成 720p 带同期声的视频。
- **听和看**　本机 Qwen3-ASR 听台词，OpenCV 的人脸和文字检测给看片提示。
- **成片**　FFmpeg 剪辑、混音、加字幕和封面，本机显卡 x2 超分，导出 2K、24 fps 的 MP4。

## 文档

| 看什么 | 在哪 |
|---|---|
| 从方向到交付的步骤、怎么审 | [剧情视频工作流](.claude/skills/drama-ad/SKILL.md) |
| 故事、对白、镜头和生成的经验 | [创作手册](docs/drama-playbook.md) |
| 脚本字段、记录格式、参考图、重试和导出的规则 | [项目文件说明](docs/drama-script-spec.md) |
| Seedance 2.6 和 Nano Banana 3 的接口与实测 | [Lumos 接口](docs/lumos-seedance26.md) |

## 准备

用系统 Python，把 `ffmpeg` 和 `ffprobe` 加入 PATH。超分和听审要 NVIDIA 显卡，先装 CUDA 版 PyTorch，再装依赖并登录：

```powershell
python -m pip install -r requirements.txt
```

```powershell
python -m pip install -r requirements-asr.txt
```

```powershell
python -m boomer login
```

登录用 Edge 或 Chrome 打开飞书扫码，与其他使用 [lumos-api](https://github.com/Finjix/lumos-api) 的项目共享，`python -m boomer auth` 可检查。只有生成视频和参考图需要登录；只分析素材时装 Pillow 就够。

模型在首次使用时下载，除语音识别外都校验哈希：

| 用途 | 大小 | 位置 | 改位置的环境变量 |
|---|---|---|---|
| 语音识别 Qwen3-ASR | 约 6 GB，8 GB 显存够用 | ModelScope 缓存 | `VIDEO_BOOMER_ASR_MODEL`、`VIDEO_BOOMER_ASR_ALIGNER` |
| 人脸和文字检测 | 约 40 MB | `%USERPROFILE%\.cache\video-boomer\vision` | `VIDEO_BOOMER_VISION_DIR` |
| x2 超分 | 约 64 MB | `%USERPROFILE%\.cache\video-boomer\sr` | `VIDEO_BOOMER_SR_DIR` |

## 做一条片

从仓库根目录运行。每批片子的工作目录用 `VIDEO_BOOMER_DATA` 或 `--data` 指定，也可以直接传项目完整路径。样片和角色图都可省略。

```powershell
$env:VIDEO_BOOMER_DATA = 'D:\本批剧情'
python -m boomer.drama new demo --direction 'D:\方向.txt' --sample-video 'D:\样片.mp4' --assets 'D:\角色'
python -m boomer.drama analyze demo
# 主创写 demo/script.json
python -m boomer.drama check demo              # 查脚本，画站位图
python -m boomer.drama stills demo             # 画参考图，审过的用 --ok 认可，再跑下一轮
python -m boomer.drama clips demo              # 生成片段
python -m boomer.drama listen demo             # 听台词
python -m boomer.drama look demo               # 看画面
python -m boomer.drama note demo heard.json    # 记录听到和看到的
python -m boomer.drama final demo              # 剪辑、导出、准备复核材料
```

其他命令：`groups` 预览每次生成，`qa` 准备已有视频的听看材料，`pick` 在返工的各版里选一版，`edl` 只剪不导出，`cover` 预览封面，`review` 重做复核材料，`variant` 转横竖版。`python -m boomer.drama --help` 列出全部参数。

配乐放在项目的 `bgm/`，用 `library.json` 记录来源和授权。字体为思源黑体 SC Heavy（SIL OFL）。团队内部经验只留在本机 `%USERPROFILE%\.video-boomer\playbook-private.md`，不进公开仓库。

## 单独生成视频

不经过剧情流水线，直接用 Seedance 2.6：

```powershell
python -m boomer v2v "提示词" --video src.mp4
python -m boomer i2v "提示词" --image a.png b.png --audio voice.mp3 --duration 5 --aspect 9:16
python -m boomer status <generation_id>
```

- `v2v` 参考 1–10 段视频（每段 2–30 秒），可带图片；`i2v` 参考 1–30 张图片。两者都可带最多 10 段音频。
- `--duration` 4–30 秒，默认 5；`--aspect` 默认 16:9，可选 `adaptive`；`--resolution` 默认 `720p`，可选 `1080p`、`4k`，不做超分；`--no-audio` 关闭同期声。
- 下载到工作目录的 `output/`，或用 `--out` 指定。`--no-wait` 只提交；`--timeout` 限定本地等待秒数。
- 每 60 秒查询一次，一直等到出结果。服务端确认超时失败后隔 3 分钟重提，最多 3 次，可能产生新费用。

## 测试

```powershell
python -m unittest discover -v
```

用 FFmpeg 合成短样本，生成服务和识别模型都是模拟的，不提交付费任务。只有一项测试在文字检测模型已下载时用真模型。
