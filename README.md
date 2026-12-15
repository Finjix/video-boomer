# video-boomer

批量制作《无尽冬日》真人剧情广告。主创在当前对话里看画面、听声音、写脚本和决定怎么剪。Codex image_gen 生成画面参考，Lumos HappyWan 生成带同期声的视频，FFmpeg 负责剪辑、混音、字幕和导出。

## 准备

用系统 Python 运行，把 `ffmpeg` 和 `ffprobe` 加入 PATH。分析、听审和剪辑已有素材时，Python 只需安装 Pillow，无需登录。要生成新素材，再安装项目依赖并登录。

```powershell
python -m pip install -r requirements.txt
python -m boomer login
python -m boomer auth
```

视频生成用 Edge 或 Chrome 打开飞书扫码登录，与其他使用 `lumos-api` 的项目共享登录。生图用 Codex 应用的登录，无需单独的密钥。若找不到 `codex`，可设置 `CODEX_EXE`。

## 做一条片

项目可以传完整路径，也可用 `--data` 或 `VIDEO_BOOMER_DATA` 指定工作目录。以下命令从仓库根目录运行。示例和素材均为可选输入。

```powershell
$env:VIDEO_BOOMER_DATA = 'D:\本批剧情'
python -m boomer.drama new demo --direction 'D:\方向.txt' --sample-video 'D:\样片.mp4' --assets 'D:\角色' --aspect 16:9
python -m boomer.drama analyze demo
# 主创看示例、听同期声、选择素材，写 demo/script.json
python -m boomer.drama check demo
python -m boomer.drama images demo
# 主创在 Node REPL 用 film.references() 看原图，核对比例后用 film.noteReferences(...) 记录
python -m boomer.drama clips demo
# 听看新镜头，按需修正台词或切点，准备好项目 BGM
python -m boomer.drama final demo
```

- `check` 生成 `script.md`，有变更时保留一份脚本快照。输入错误和创作建议分开显示。无需审批文件。
- `images` 补齐各组首帧所需的场景、站位母版和封面，汇总到 `review/keyframes.jpg`。按[参考图检查](docs/drama-script-spec.md#参考图检查)看原图，核对同场人物和道具是否协调、表情和遮挡是否自然，允许适度夸张。新提交前会检查记录，换图或自动补图后需复看。
- `clips` 默认用 HappyWan 参考图片模式，上传本组人物定妆照（三视图）、场景空镜、站位母版和已有关键帧，提示词按图号指认。按地点和时长自动合组到 30 秒，手动分组和单拍可到 45 秒。切开后立即准备音画材料。`groups` 可预览分组。中断后重跑可续接已提交的任务。Lumos 请求失败时间隔 3 分钟重试，最多 3 次，仍失败的组跳过并在 `failed` 里报告。改稿后重拍某一镜用 `clips demo --shots S05 --solo --force`，去掉 `--solo` 会重拍该镜所在的整组。
- `final` 缺少剪辑表时会先建表，已有 `edl.json` 时沿用。要先看切点可运行 `edl demo`。修改台词、片段或 `review/edl_overrides.json` 后用 `final demo --rebuild` 重新剪辑并导出。`review demo` 只重新提取成片复核材料。

## 直接听原声

本地命令只准备可听的 WAV、联系表和时间草稿。主创通过原生音频输入核对实际对白、声线、首尾字、配乐和接缝。无需另配语音服务。

| 阶段 | 画面 | 声音 |
|---|---|---|
| `analyze` | `analysis/sample_sheets/*.jpg` | `analysis/sample_audio.wav` |
| `clips` 或 `qa` | `clips/S01.sheet.jpg` | `clips/S01.audio.wav`，含无台词镜头的环境声 |
| `final` 或 `review` | `review/final_sheet_*.jpg` | `review/final_audio/mix.wav` 和同目录逐镜 WAV，取自最终编码的 MP4 |

在 Codex Node REPL 中，从仓库根目录加载[听审助手](boomer/drama/listen.mjs)。以下每行可单独运行。

```js
const { openReview } = await import("./boomer/drama/listen.mjs")
const film = openReview(nodeRepl, "D:/本批剧情/demo")
await film.sample()
await film.clips("S01", "S02")   // 按镜号听原声、看带时间的联系表
await film.final()              // 连听成片
await film.final("S02")         // 单听一镜
await film.range(2.5, 4.2)      // 按成片时间连续听切点前后
await film.range(0, 1.2, "S02") // 按源片时间回听首字，样片用 "sample"
```

`clips/S01.qa.json` 的 `draft_lines` 来自剧本和音频能量，`matches_script: null` 表示待听。听后用 `film.note(...)` 批量记结果或直接编辑 JSON。`lines` 是听后校正，优先于草稿，`lines: []` 表示这镜确实没有对白。没有音轨、近静音或听者已标记不符时，剪辑不会套用脚本字幕。详见[脚本与听审格式](docs/drama-script-spec.md)。

## 批量和交付

```powershell
python -m boomer.drama variant demo demo_v --aspect 9:16
# 按新画幅调整构图，保留故事、台词和配乐
python -m boomer.drama check demo demo_v
python -m boomer.drama images demo demo_v --workers 6
# 分别核对两个画幅的参考图并记录
python -m boomer.drama clips demo demo_v --workers 6
python -m boomer.drama final demo demo_v --rebuild
```

生成任务共享 `--workers` 预算。默认成片上限 60 秒，全片 1.2 倍速，1080p、24 fps、H.264 CRF 22、AAC 192 kbps / 44.1 kHz，目标 −12 LUFS。成片含字幕、警示语，配置封面后加首帧和内嵌缩略图。视频和 SRT 在项目的 `final/`，工作目录根下另有一份 MP4。`review/final_review.md` 列出成片实测响度、节奏和可疑切点。

字体为思源黑体 SC Heavy（SIL OFL）。配乐用项目的 `bgm/library.json` 记录来源和授权。团队内部经验保留在本机 `%USERPROFILE%\.video-boomer\playbook-private.md`，不随公开仓库分发。

## 单独生成素材

```powershell
python -m boomer v2v "提示词" --video src.mp4 --duration 5 --aspect 9:16 --mode reference
python -m boomer i2v "提示词" --image a.png b.png --audio voice.mp3
python -m boomer frames first.png last.png --prompt "提示词"
python -m boomer image "提示词" --image ref.png --aspect 9:16 --out out.png
python -m boomer status <generation_id>
```

视频支持 `--duration 2–45` 或 `auto`、`--resolution 480P|720P|1080P`、`--no-audio`。`--no-wait` 只提交。默认下载到工作目录的 `output/`，也可用 `--out` 指定位置。

## 进一步阅读和验证

- [主创操作步骤](.claude/skills/drama-ad/SKILL.md) · [创作手册](docs/drama-playbook.md) · [脚本和听审格式](docs/drama-script-spec.md) · [HappyWan 接口与实测](docs/lumos-happywan.md)
- `python -m unittest discover -v` 运行本地测试。媒体测试通过 FFmpeg 生成短样本，听审助手测试使用 Node.js。测试不提交付费任务。
