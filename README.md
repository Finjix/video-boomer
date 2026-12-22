# video-boomer

独立视频命令 `i2v` 和 `v2v` 默认每 60 秒查询一次，持续等待原任务。服务端明确超时失败后，每隔 3 分钟重新提交，单次命令最多重提 3 次，可能产生新费用。`--timeout` 可指定本地等待秒数，本地超时不会重提。`--no-wait` 仅提交一次。请同步更新 `lumos-api`。

批量制作《无尽冬日》真人剧情广告。主创在当前对话里看画面、写脚本和决定怎么剪，本机 Qwen3-ASR 替主创听声音，OpenCV 的人脸和文字检测给看片提示。Lumos 的 Nano Banana 3 按脚本画每个地点的空景、站位母版、变化后的状态母版和每组首镜的关键帧，主创逐张审核认可（不达标就重新生成）；Lumos Seedance 2.6 照着角色定妆照、程序画的站位图和这些图，以 720p 生成带同期声的视频。本机显卡 x2 超分到 2K，FFmpeg 负责剪辑、混音、字幕、封面和导出。

## 准备

用系统 Python 运行，把 `ffmpeg` 和 `ffprobe` 加入 PATH。分析素材时，Python 只需安装 Pillow，无需登录。看片的人脸和文字检测用 `opencv-python-headless`，模型（YuNet、SFace、PP-OCRv3 文本检测，共约 40 MB）首次使用时下载到 `%USERPROFILE%\.cache\video-boomer\vision`（`VIDEO_BOOMER_VISION_DIR` 可改）并校验哈希。下载不了时看片照常进行，提示里写明检测没运行；`VIDEO_BOOMER_VISION=0` 直接跳过检测。导出成片要在 NVIDIA 显卡上做 x2 超分，需装 CUDA 版 PyTorch。听审另装本地语音识别，也先装 CUDA 版 PyTorch，模型首次使用时下载到 ModelScope 缓存（约 6 GB，8 GB 显存够用）。要生成新素材，再安装项目依赖并登录。

```powershell
python -m pip install -r requirements.txt
python -m pip install -r requirements-asr.txt
python -m boomer login
python -m boomer auth
```

视频生成用 Edge 或 Chrome 打开飞书扫码登录，与其他使用 `lumos-api` 的项目共享登录。

## 做一条片

项目可以传完整路径，也可用 `--data` 或 `VIDEO_BOOMER_DATA` 指定工作目录。以下命令从仓库根目录运行。示例和素材均为可选输入。

```powershell
$env:VIDEO_BOOMER_DATA = 'D:\本批剧情'
python -m boomer.drama new demo --direction 'D:\方向.txt' --sample-video 'D:\样片.mp4' --assets 'D:\角色' --aspect 16:9
python -m boomer.drama analyze demo
# 主创看示例、听同期声、选择素材，写 demo/script.json
python -m boomer.drama check demo
# 主创打开 stage/ 下的站位图核对位置和朝向
# 画参考图：道具 → 空景 → 站位母版 → 状态母版和关键帧（每多一处变化多一轮），每轮看 stills/<id>.board.jpg、原图和 review/stills.jpg，能用就 --ok，再跑下一轮
python -m boomer.drama stills demo
python -m boomer.drama stills demo --ok plate-L1 plate-L2
python -m boomer.drama clips demo
python -m boomer.drama listen demo
python -m boomer.drama look demo
# 对照识别结果、检查项、联系表和细看图，用 note 记录，按需修正台词或切点，准备好项目 BGM
python -m boomer.drama final demo
```

- `check` 检查字段和引用，生成 `script.md` 和 `stage/` 下的站位图，有变更时保留一份脚本快照。输入错误和创作建议分开显示。无需审批文件。
- `stills` 用 Nano Banana 3 画程序按脚本算出的参考图：镜头列出的每件 `props` 一张道具图 `prop-<道具>`（给了 `asset` 的不画），每个写了 `place`、有镜头的地点一张空景 `plate-<地点>`，两镜以上有人物的地点一张站位母版 `master-<地点>`（空景、定妆照、站位图），之后这里还有镜头的 `changes` 各一张状态母版 `master-<地点>@<镜号>`（在前一张母版上画出变化），每个写了 `keyframe_prompt` 的镜头一张关键帧 `key-<镜号>`（每次生成的第一镜必须写）。站位图由程序画，封面取成片画面，都不用它画。每张只出一张图 `stills/<id>.png`，画对照图 `stills/<id>.board.jpg`（上面是参考图，下面是这张图，附人脸和文字检测的提示；质感看原图），`review/stills.jpg` 把全部图并排放。一张图依据的图认可后它才画，所以分几轮跑。主创审核后 `--ok <id>` 认可；不达标就改它来自的文字（`place`、`blocking`、`changes`、`keyframe_prompt`）重新生成，或 `--ids <id> --force` 重新生成。同样的提示词和参考图最多生成 5 次（`state.json` 的 `still-draws:<id>`，只算画出来的），到上限后主创换个做法，提示词一变重新计数。脚本、定妆照、站位图或它依据的图变了，认可就作废，要重新生成再审。
- `clips` 先跑一遍 `check`，脚本有错就不拍。它用 Seedance 2.6 参考图片模式、720p 生成，上传本组人物定妆照（三视图）、地点站位图、认可过的空景、这几镜所处时刻的站位母版或状态母版、这几镜的关键帧和道具图，写了 `continue_from` 的再加那一镜结尾的接力帧，最多 30 张，提示词按「[图片1]」「[图片2]」指认，地点的样子也写在提示词里。参考图边长需在 300–6000 像素、宽高比在 2:5–5:2 之间，不符时在上传前报错。按地点和时长自动合组到 30 秒，手动分组和单拍为 4–30 秒。同一地点的各组拿同一张空景和母版，同时提交（`--workers N` 可设上限）。接力帧只从片段里能照搬的时刻抽（避开字幕、黑场、闪烁和静帧），没有就不带；要接力帧的组等它接的片段拍完再提交，等的时候不占名额。组片段按帧差找硬切，按顺序对上各镜的计划长度切开（前一镜拍长了后面顺延），切开后立即准备听和看的材料。`groups` 可预览分组、参考图、等待关系、最长等几轮和能合并的相邻组。中断后重跑可续接已提交的任务。Lumos 每 60 秒查询原任务（被别的组等着的每 20 秒），默认持续等待。服务端明确超时失败后，等待 3 分钟重提，最多重提 4 次。每组超时次数写入 `state.json`，相同输入重跑沿用计数。其他错误另有 4 次重试，查询或下载出错时沿用原 ID。仍失败的组跳过并在 `failed` 里报告。参考图还没认可的组不提交，同样记入 `failed`。改稿后重拍某一镜用 `clips demo --shots S05 --solo --force`，单拍带这一镜的关键帧，没有关键帧时另收这一镜上一版的开头画面（`--fresh` 不收），去掉 `--solo` 会重拍该镜所在的整组。前面的片段换过、参考图重新生成或新加后，会提示用了旧画面、旧图或拍的时候还没有那张图的片段。`--force` 和 `--solo` 必须带 `--shots`。每镜质量返工（`--force` 替换已有片段）最多 4 次，计数在 `state.json` 的 `reshoot:<镜号>`，到上限后不再提交。带 `at` 时间的一镜到底总是单独生成。
- `look` 逐镜列出脚本要求和通查项，附自动提示（镜内硬切、定格、整镜静止、黑场和淡入淡出、闪烁、长度不符、烧进画面的字幕和文字、多出来的人、脸比人数多、角色分身、认不出的脸、景别不符、口型对错人），并画出细看图 `clips/S01.look.jpg`（含接戏一行）、全片人物对照 `review/people.jpg` 和场景道具对照 `review/places.jpg`。结论和听审一起用 `note` 记录，画面结论要先 `look` 过这一版。
- `final` 缺少剪辑表时会先建表；片段、听审和看片记录、`review/edl_overrides.json`、脚本或曲库变过时自动重建。还有镜头待听或画面待看时不导出、也不改 `edl.json`，`--unreviewed` 出草稿。导出用的剪辑表存为 `final/edl.json`，`listen --final` 和 `review` 照它核对成片。成片帧数和这张表对不上时（比如没有 `final/edl.json` 时导出的旧片），复核只报这一条，重新 `final` 再看。封面取成片一帧配标题（`cover demo` 预览）。要先看切点可运行 `edl demo`。`final demo --rebuild` 丢掉对 `edl.json` 的手改从头剪。`review demo` 只重新提取成片复核材料：`review/final_review.md`（含逐镜故事核对表）、联系表、每个切点前后各一帧的 `review/cuts.jpg` 和逐镜混音。

## 听原声和看画面

本地命令准备逐镜 WAV、联系表和时间草稿，`listen` 用 Qwen3-ASR（`Qwen/Qwen3-ASR-1.7B` 加 `Qwen/Qwen3-ForcedAligner-0.6B`）盲转写，不把脚本交给模型。它给出实际说的话、每字时间、音高和与脚本的逐字差异，没有人声能量的字标为疑似幻听。情绪、口型、声线和配乐结合联系表与指标判断。

| 阶段 | 画面 | 声音 |
|---|---|---|
| `analyze` | `analysis/sample_sheets/*.jpg` | `analysis/sample_audio.wav`，`listen --sample` |
| `clips` 或 `qa` | `clips/S01.sheet.jpg`，`look --shots S01` 的检查项和细看图 `clips/S01.look.jpg` | `clips/S01.audio.wav`，`listen --shots S01`，结果在 `clips/S01.asr.json` |
| `final` 或 `review` | `review/final_sheet_*.jpg` | `review/final_audio/mix.wav` 和逐镜 WAV，取自最终编码的 MP4，`listen --final` |

```powershell
python -m boomer.drama listen demo --shots S01 S02           # 逐镜原声对照脚本
python -m boomer.drama listen demo --final                   # 成片逐镜对照字幕
python -m boomer.drama listen demo --range 2.5 4.2           # 成片切点两侧
python -m boomer.drama listen demo --range 0 1.2 --source S02  # 源片时间，样片用 sample
python -m boomer.drama note demo D:\本批剧情\demo\review\heard.json
```

`clips/S01.qa.json` 的 `draft_lines` 来自剧本和音频能量，只在没有识别结果时用；听过的片段，字幕和语速取识别到的每字时间。`matches_script: null` 表示待听。`note` 接受 JSON 文本或文件，批量记录 `true`（台词和画面都对）、`false` 或 `matches_script`、`lines`、`times`、`audio_issues`、`picture_ok`、`picture_issues`。画面结论在 `clips/S01.look.json`，要先 `look` 过当前这版片段，`picture_ok: false` 要写明 `picture_issues`，已记过问题的镜头确认没事时写 `{"picture_ok": true}`。一次记录有一条不合格就全部不写。`lines` 是听后校正，优先于草稿，`lines: []` 表示这镜确实没有对白，`"times": "asr"` 保留脚本原文、按识别结果对齐时间。片段换过后要重新 `listen` 才能记录。没有音轨、近静音或听者已标记不符时，剪辑不会套用脚本字幕。模型可用 `VIDEO_BOOMER_ASR_MODEL`、`VIDEO_BOOMER_ASR_ALIGNER` 指向本地目录。详见[脚本与听审格式](docs/drama-script-spec.md)。

## 批量和交付

```powershell
python -m boomer.drama variant demo demo_v --aspect 9:16
# 按新画幅调整构图，保留故事、台词和配乐
python -m boomer.drama check demo demo_v
# 参考图按新画幅重新生成、审核（keyframe_prompt 的构图先照新画幅改）
python -m boomer.drama stills demo_v
python -m boomer.drama clips demo demo_v
python -m boomer.drama look demo demo_v
python -m boomer.drama final demo demo_v
```

`clips` 把各项目的组放进同一个队列，默认全部同时生成。批量时哪个项目的脚本和站位图看完就先拍哪个。默认成片上限 60 秒，全片 1.2 倍速，2K（横版 2560×1440，竖版 1440×2560）、24 fps（Seedance 2.6 的原生帧率）、H.264 CRF 22、AAC 192 kbps / 44.1 kHz，目标 −12 LUFS。`final` 先把每镜实际用到的帧（前后各多留 0.2 秒）用 Real-ESRGAN x2plus 在本机 NVIDIA 显卡上放大两倍，存到 `clips/x2/`，再按 2K 合成。重新导出时，入出点仍在已放大范围内就直接复用，超出时只放大多出来的头尾接上，换过片段才重做。每段的首尾都避开 Seedance 补帧留下的重复帧，接缝不落在重复帧上。放大约 0.5 秒/帧，一条 60 秒成片约 10–15 分钟，和混音同时进行。需要支持 CUDA 的 PyTorch，模型权重首次使用时下载到 `%USERPROFILE%\.cache\video-boomer\sr`（`VIDEO_BOOMER_SR_DIR` 可改）并校验哈希。字幕仍按 1080p 版式排，随画面等比放大。成片含字幕、警示语，配置封面后加一帧封面开头和内嵌缩略图。视频和 SRT 在项目的 `final/`，工作目录根下另有一份 MP4。`review/final_review.md` 列出成片实测响度、节奏和可疑切点。

字体为思源黑体 SC Heavy（SIL OFL）。配乐用项目的 `bgm/library.json` 记录来源和授权。团队内部经验保留在本机 `%USERPROFILE%\.video-boomer\playbook-private.md`，不随公开仓库分发。

## 单独生成素材

```powershell
python -m boomer v2v "提示词" --video src.mp4
python -m boomer i2v "提示词" --image a.png b.png --audio voice.mp3 --duration 5 --aspect 9:16
python -m boomer status <generation_id>
```

单独生成不经过剧情流水线，两种视频命令都用 Seedance 2.6，默认 720p，`--resolution` 可选 `720p`、`1080p`、`4k`，不做超分。`v2v` 是参考生视频，接受 1–10 段参考视频（每段 2–30 秒），可带参考图片。`i2v` 是参考图片模式，接受 1–30 张图片。两者都可带最多 10 段参考音频，用 `--duration` 指定输出 4–30 秒（默认 5 秒，不跟随原片），用 `--aspect` 指定画幅（含 `adaptive`），`--no-audio` 关闭同期声。`--no-wait` 只提交。默认下载到工作目录的 `output/`，也可用 `--out` 指定位置。

## 进一步阅读和验证

- [主创操作步骤](.claude/skills/drama-ad/SKILL.md) · [创作手册](docs/drama-playbook.md) · [脚本和听审格式](docs/drama-script-spec.md) · [Seedance 2.6 接口与实测](docs/lumos-seedance26.md)
- `python -m unittest discover -v` 运行本地测试。媒体测试通过 FFmpeg 生成短样本，语音识别用模拟结果。测试不提交付费任务，也不加载识别模型；人脸和文字检测默认关闭（`VIDEO_BOOMER_VISION=0`），只有一项测试在模型已下载时用真模型检测画面里的字。
