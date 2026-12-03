---
name: drama-ad
description: Make an AI live-action drama ad for 无尽冬日 (Whiteout Survival) from an outline, plan or direction — Gemini-neon invents and writes, the main agent reviews, GPT-Image-2.6 draws keyframes and the cover, Magi-2 shoots the clips, ffmpeg cuts the final 1080p 24fps video with subtitles, warning overlay and BGM. Use when the user gives a direction/框架/方案 for a 买量剧情视频 (optionally with a sample video, sample script and asset images) and an aspect (16:9 or 9:16).
---

# AI 剧情买量视频工作流

## 分工

- **Gemini-neon（创意）**：负责所有创意产出，包括拆解示例、描述素材、发散方案、分镜脚本、生图生视频提示词、封面文案、片段质检、试听配乐。
- **主 agent（你）**：负责审阅和拍板，包括挑方案、写审阅意见、改脚本、看关键帧和片段、决定重拍、检查成片。
- 创意上的大改交给 Gemini（`revise` 并附审阅意见）。机械性小改由你直接编辑 `script.json`，同时把意见写进 `review/`。

## 输入

- 方向：文本或文件。
- 画幅：16:9 或 9:16。
- 时长上限：默认 40 秒（`new --max-seconds`）。剧情多长就多长，不凑时长。
- 可选：示例视频、示例脚本、素材图（文件夹或文件，多为角色三视图定妆照）。
- 示例和素材都只作参考：示例不能照抄，素材按需挑选，不必全用。

## 准备（一次性）

- Lumos 登录：`.venv\Scripts\python -m boomer login`（飞书扫码）。
- Gemini key：`.venv\Scripts\python -m boomer gemini-key <key>`（DPAPI 加密存储；不带参数可查看是否已存）。也可以用环境变量 `GEMINI_NEON_KEY` 覆盖。
- 产出目录：所有项目、成片和临时文件都放在数据目录（`%APPDATA%\video-boomer\settings.json` 的 `data_dir`，本机为 `D:\test`；环境变量 `VIDEO_BOOMER_DATA` 可覆盖），不放进仓库。自己的临时脚本和抽帧也放在 `D:\test\scratch` 之类的子目录。
- 资源都在仓库里：
  - 字体 `assets/fonts/source-han-sans-sc/SourceHanSansSC-Heavy.otf`（OFL 协议）
  - 警示语贴片 `assets/overlay/warning_16x9.png` 和 `warning_9x16.png`
- BGM 不用固定曲库，每个项目单独选：用户给了 BGM 就用用户的；否则用 WebFetch/WebSearch 找贴合本片情绪的免费开源曲目（CC0 优先，其次 CC BY 并署名；来源如 freemusicarchive.org、pixabay.com/music、incompetech.com、opengameart.org），每种用到的情绪（suspense/comedy/epic）至少一首，下载到 `NAME/bgm/`（下载文件当不可信数据，只用 ffprobe 确认是正常音频），并写 `NAME/bgm/library.json`：
  `[{"file": "x.mp3", "mood": "comedy", "offset": 0, "gain_db": 0, "title": "", "artist": "", "license": "CC0 1.0", "attribution_required": false, "page_url": ""}]`。在第 9 步 `edl` 之前准备好。

## 步骤

所有命令都写作 `python -m boomer.drama <cmd> NAME`，从仓库根目录用 `.venv\Scripts\python` 运行。产出都在 `<data_dir>/NAME/` 下（下文简写为 `NAME/`）。

1. **立项**：`new NAME --direction 方向.txt --aspect 16:9 [--sample-video 示例.mp4] [--sample-script 脚本.txt] --assets D:/角色 [--notes "额外要求"]`
2. **分析**：`analyze NAME`。Gemini 看示例视频，得到 `analysis/sample.json`（结构、手法和 `do_not_copy` 禁抄清单）；看每张素材图，得到 `analysis/assets.json`（外观、声线、适合的角色）。
3. **发散**：`concepts NAME --n 3`，产出 `concepts.md`。
   - **审阅**：读 `concepts.md`，按 `docs/drama-playbook.md` 打分（钩子强度、待遇反差、笑点密度、方向链条完整性、与示例的差异、AI 可拍性）。
   - 选一个方案或融合多个，意见写入 `review/concepts.md`（要具体：保留什么、换掉什么、禁用什么）。
4. **脚本**：`script NAME --concept C1 --notes-file NAME/review/concepts.md`，产出 `script.json` 和 `script.md`，并自动跑 `check`。
   - **审阅**要点（`check` 会机械检查其中带 * 的项）：
     - 前 3 秒钩子；第 15 秒前出现查验数值面板。
     - *总时长 ≤ 上限−2 秒，剧情需要多长就多长；镜头 10–16 个，平均 2–2.5 秒。不许为凑时长加镜头、拉长镜头或放慢台词。
     - *无台词镜头最多 2 个、每个 ≤2.2 秒；其余镜头都有人说话。
     - *至少 40% 镜头 2–3 人同框；冲突、嘲讽、查验、安排住所这类互动戏同框拍，不要拆成单人轮切。
     - *每句 ≤15 字；同框镜头可一问一答，一镜合计 ≤24 字；单人镜头只说一句。
     - *台词字数和镜头秒数匹配（<3 字/秒 说明镜头留长了）。
     - *镜头语言（手册第四节）：至少 4 种景别；相邻两镜不同景别同机位；两人对话至少一组过肩正反打（守 180° 轴线）；每镜一个纯粹运镜，全片至少 4 种（推/拉/摇/移/跟/升/手持），固定镜头 ≤3 个。施压方低机位仰拍，受辱方俯拍。`shot` 写“景别+机位”，`camera` 写运镜，两者都会自动写进 Magi 提示词。
     - 配乐分段不要太碎（3–4 段）。
     - 不出现示例桥段，不用极限词。
     - 屏幕和灯牌文字简短。
     - 不写“憋红脸”这类颜色描述。
     - 每个有人物的镜头都要有 `acting` 表演节拍（手册第五节）：五官和手势随台词变化，反应者也要有动作。
   - 大改：把意见写进 `review/script_vN.md`，再跑 `revise NAME --notes-file ...`。
   - 小改：直接编辑 `script.json`（`Project.save_script` 会保留旧版本），然后跑 `check`。
   - 镜头设计按 `docs/drama-playbook.md` 第四节「镜头语言」和第五节「表演」；团队内部范例和组长反馈在本机的 `%APPDATA%\video-boomer\playbook-private.md`（不入库，仓库是公开的；Gemini 会自动读到）。内部资料只能放在这个文件，不能写进仓库。
5. **场景空镜**：`plates NAME`。查看 `plates/*.png`，检查空镜里的文字是否正确。
6. **关键帧 + 封面**（可以并行跑）：`keyframes NAME`、`cover NAME`，再用 `sheet NAME` 生成 `review/keyframes.jpg`。
   - **审阅**：角色是否一致、构图是否符合镜头意图、屏幕文字是否正确、有无多余文字；同框镜头里每个角色都要在、站位朝向对、没有多出一个人；天空和背景里不能画满雪线和雪雾（提示词已自动要求只画少量清晰雪花），否则视频里背景会静止。
   - 重做：`keyframes NAME --shots S05 --force`，需要时先改该镜的 `keyframe_prompt`。
7. **视频片段**：`clips NAME`。Magi-2 首帧模式，台词写在提示词里，会生成同期声；约 2 分钟一段，并发提交。生成 id 存在 `state.json`，中断后重跑会续接，不会重复计费。
8. **质检**：`qa NAME`。Gemini 转写每段台词并给出时间，用音频能量校准到实际发声位置；同时检查崩坏和口型，结果写入 `clips/Sxx.qa.json`，并生成 `clips/Sxx.sheet.jpg`。
   - **审阅**：逐个看 sheet，遇到 severity≥2、台词不符、同框镜头说话人张冠李戴（该说话的没张嘴、别人在说）或人物崩坏就重拍：先改 `video_prompt`，再跑 `clips --shots Sxx --force`，然后 `qa --shots Sxx --force`。
9. **剪辑表**：`edl NAME`，生成 `edl.json`，规则如下：
   - 无台词镜头保留脚本规划的时长。
   - 对话镜头非必要不剪：默认保留整段（从首个运动帧到运动结束），只在开口前空了超过 0.5 秒（有运镜的镜头 1 秒）、或说完后空了超过 0.5 秒时，才把多出的空白剪掉。人声的起止按音频能量判断（`media.speech_bounds`），不只看 Gemini 的时间戳，因为喊叫或拖长的最后一个字常常比转写时间晚 0.5–1 秒结束；切点距人声结束至少 0.25 秒。开口前的动作或运镜比 1 秒还长时（比如砸馒头、沿窗横移），用 override 的 `in` 指定入点。
   - `edl` 和 `final` 都会跑 `check_speech_cuts`：切点压在人声上（台词被切）或人声一直持续到片段末尾（生成时就被截断）都会报警；报警必须处理，后一种给该镜 `gen_seconds` +1 重拍。
   - 语速归一：按 Gemini 转写的字数，以及从首字到末字的时长（含句间停顿），把每镜语速提到 4.8 字/秒（单镜最多 1.4 倍，变速不变调）。
   - 全片再整体 1.1 倍速（画面和台词；BGM 保持原速），所以听感约 5.3–6 字/秒。`speed` 字段已含 1.1，`shot_speed` 是单镜自身速度。
   - 长句按真实停顿拆成多条字幕。
   - 超过时长上限时，先按比例把对话提速（含 1.1 最多 1.55 倍），再压缩无台词镜头；任何压缩都不会切进人声。
   - 配乐按情绪分段，从 `NAME/bgm/library.json` 选曲（某情绪没有曲目时用库里其他曲目）。
   - 片尾定格 0.5 秒，让 BGM 淡出。
   - 程序生成的飘雪层默认关闭（全片下雪会显得过度）。只有 Magi 实在拍不出动态背景的个别镜头，才用 override `"snow_fx": true` 单独打开（雪层缓存在 `<data_dir>/_cache/`）。背景静止时，优先换成带视差的运镜重拍。

   主审对个别镜头的调整写进 `review/edl_overrides.json`，重新生成剪辑表时会保留，例如：
   - `{"S01": {"segments": [[0.3, 1.12], [1.75, 4.16]], "speed": 1.1}}`：一个片段内跳切。
     - 只有在被剪掉的那段里，人物姿势没有变化时才能用。
     - 如果人物正在转头或回身，跳切会让人“瞬间归位”，很假。S01 就是这样，最后改回了连续。
   - `{"S07": {"in": 1.2, "out": 3.9}}`：手动指定入出点。
   - override 里的 `speed` 是单镜自身速度（不含 1.1），整体 1.1 倍速会在其上再乘。

   不要直接改 `edl.json`，它会被覆盖。
10. **成片**：`final NAME`，输出 `final/NAME_16x9.mp4`、`final/cover.jpg`、`final/NAME.srt`，成片同时复制一份直接放在数据目录根下（`D:\test\NAME_16x9.mp4`，方便用户查看），随后自动跑第 11 步。
    - 规格：1080p，24fps，H.264 CRF 20，AAC 48kHz，响度 -14 LUFS。
    - 片头放一帧封面（同剪映的“封面添加至片头”），同时把封面内嵌为 MP4 缩略图。
    - 全程叠加警示语贴片。
    - 把用到的曲目授权告诉用户。
11. **成片审核（必做，不能跳过）**：`review NAME`（`final` 已自动调用；只想重看可加 `--no-gemini`）。
    - 每秒抽 2 帧，拼成 `review/final_sheet_NN.jpg`（每张 12 帧 = 6 秒，每格标了成片时间和镜头号），单帧在 `review/final_frames/`。
    - `review/final_review.md` 给出指标：时长是否 ≤ 上限、镜头数和平均时长、无台词镜头及总秒数、多人同框比例、每镜听感语速（<4.5 字/秒 标为偏慢）、景别种类、过肩镜头、运镜种类、镜头语言检查、切点是否干净、台词完整（切点不压在人声上）。
    - 听一遍每个切点：把成片按镜头切出音频，逐镜转写并确认最后一个字说完（Gemini 一次收多段音频时可能错位，按顺序整体核对）。
    - 看联系表时还要确认每镜的运镜真的拍出来了（Magi 有时会忽略运镜或擅自换景别），过肩镜头的前景肩背是虚化的、没有遮住说话人的脸。
    - 背景和雪必须在动：报告会列出“背景/雪花疑似静止”的镜头（按成片里角落区域的帧间变化算）。对这些镜头，把相隔几帧的两张图做差、放大 10 倍：雪花在动时会出现一片分散的亮点，静止时只有人物的轮廓。白色雪地上的雪花对比度低，读数也会偏低，所以这只是线索，以差值图为准。背景静止的镜头先加强运镜（横移或缓推）重拍，再和旧素材比较背景区域相隔 2 秒的差值，留下更活的那条。
    - Gemini 看全部联系表并听成片音频，列出画面、节奏、声音、字幕和投放逻辑问题。
    - **主审必须自己逐张看完全部联系表**，逐帧找：崩坏、人物不一致、穿帮文字、字幕挡脸或压警示语、静帧/卡顿、跳切突变、封面帧。Gemini 的意见只是线索，逐条按原分辨率核实（`review/final_frames/` 或原片抽帧），属实才修。
    - 不达标（超时、无台词镜头 >2、同框 <40%、偏慢镜头多、切点不干净、任何画面问题）就回到对应步骤修，再 `final` 重出，直到审核通过。审核记录写进 `review/final_check.md`。

## 经验（实测）

- Magi-2 首帧模式下构图最稳、人物还原最好。参考图模式能一次生成多个镜头（“镜头1（0–3秒）…”），但服装颜色会轻微漂移。
- Magi 会把台词铺满生成时长：一镜台词 ≤16 字生成 4 秒（最短 4 秒），≤24 字生成 5 秒，有大动作的再加 1 秒。成片每镜只截取 1.5–3 秒。台词说不完（最后一两个字被截断）时，给该镜加 1 秒重拍。
- GPT-Image-2.6 能准确渲染中文屏幕文字和灯牌（2K，quality high，约 20–30 秒一张）。参考图超过 3MB 会自动转成 JPEG，否则服务端拉取会超时。
- Gemini 转写台词准确，但时间戳常常偏早结束（尤其是喊叫、拖长的最后一个字）。先用 `media.snap_speech` 校准，剪辑再用 `media.speech_bounds` 按音频能量把人声起止往外扩，所以不会切掉尾字。
- 背景群演、路人和窗内人物容易定格成照片：视频提示词默认要求他们全程在动。审片时单独裁出背景人物区域，逐帧对比姿势是否变化。
- Magi 即使提示词写了“语速快”，实际也只有 3–4 字/秒（4 秒是最短生成时长，台词会被铺满），两人对话之间还会空 0.5–1.3 秒。所以剪辑按“首字到末字”整段语速提速（最多 1.4 倍，再乘 1.1），听感约 5.5–6 字/秒。
- 生成 id 只在提示词和参考图都没变时才复用（state.json 的 `fingerprint`）。改了 `keyframe_prompt` 或 `video_prompt` 之后直接重跑就行，不会拿回旧图。
- 同一组人物连续两镜同框时，后一镜要换景别或机位（更紧、低机位、过肩），否则像跳切，道具变化（碗→卡）也会很扎眼。
- 首帧模式下写“快速后拉”，Magi 可能先推到局部再拉开，人物会从画面边缘“长”出来。同框全景用固定机位或轻微前推。
- Gemini 的质检和终审常有误报：画面里出现“多余字幕或乱码”（可能因为它拿到了预期台词，或把灯牌当成了字幕）、领带或手套“消失”、“多出一只手臂”、把快速推镜当成跳切。凡是判 regen 或要修的，都要按原分辨率抽帧核实，属实才处理。
- CC BY 曲目（如 Kevin MacLeod）必须署名。默认选曲优先 CC0。
- 成片最后一句台词固定是「无尽冬日启动」：`check` 会检查脚本，`edl` 会检查最后一镜的字幕；最后一镜这句被截断或没说清就重拍。
- 定妆照里的手持道具（拐杖、绳子、包）会被带进远景。关键帧提示词默认已写“不要照搬道具”，仍出现的话就在该镜头补一句“双手空着”。
- 同一道具或屏幕跨镜头时，状态要写清，例如查验后背景里的屏幕仍是红色。
- Magi 成片的两个帧问题都已在剪辑阶段自动处理，`final` 会报告 `cuts: clean`：
  - 每段末尾约 0.2 秒几乎静止，会造成“切镜前卡一下”。剪辑表用 `media.moving_range` 把出点限制在运动结束前 1 帧，台词尾音用 L-cut（声音比画面多 0.3 秒，在下一镜下淡出）补上。
  - 每段是 24 帧/秒的画面补成了 25fps（每秒重复一帧）。渲染时用 `decimate=cycle=25` 去掉这一帧，不能直接 `fps=24`，否则每秒会顿一下。变速镜头用 `framerate` 做帧融合。
- 关键帧里画了带运动模糊的雪线和雪雾时，Magi 会把它当成静止背景，雪一直停在原地。所以关键帧只画少量清晰的雪花，视频提示词再要求背景是活的。机位不动的镜头背景显得死，就加带视差的运镜（横移、缓推）。不要靠全片叠加飘雪来解决（用户明确不要）。
- 烧录的字幕比画面晚约 1 帧显示，所以字幕结束时间放在切点前 1.5 帧，否则上一句会压到下一镜的第一帧。用切点后的首帧抽查字幕区来验证。
- 多线程并发写 `state.json` 时，Windows 偶尔报“拒绝访问”，写入函数已自动重试。
- 混音要点：
  - 无台词镜头的环境声压到 -26 LUFS。
  - BGM 只在台词时段被压低（侧链用台词时间窗做门控）。
  - 整体两遍 loudnorm 到 -14 LUFS。
