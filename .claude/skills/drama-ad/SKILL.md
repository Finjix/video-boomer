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
- 时长上限：默认 60 秒。
- 可选：示例视频、示例脚本、素材图（文件夹或文件，多为角色三视图定妆照）。
- 示例和素材都只作参考：示例不能照抄，素材按需挑选，不必全用。

## 准备（一次性）

- Lumos 登录：`.venv\Scripts\python -m boomer login`（飞书扫码）。
- Gemini key：`.venv\Scripts\python -m boomer gemini-key <key>`（DPAPI 加密存储；不带参数可查看是否已存）。也可以用环境变量 `GEMINI_NEON_KEY` 覆盖。
- 资源都在仓库里：
  - 字体 `assets/fonts/source-han-sans-sc/SourceHanSansSC-Heavy.otf`（OFL 协议）
  - 警示语贴片 `assets/overlay/warning_16x9.png` 和 `warning_9x16.png`
  - 曲库 `assets/bgm/library.json`（带授权信息，CC0 优先）

## 步骤

所有命令都写作 `python -m boomer.drama <cmd> NAME`，从仓库根目录用 `.venv\Scripts\python` 运行。产出都在 `projects/NAME/` 下。

1. **立项**：`new NAME --direction 方向.txt --aspect 16:9 [--sample-video 示例.mp4] [--sample-script 脚本.txt] --assets D:/角色 [--notes "额外要求"]`
2. **分析**：`analyze NAME`。Gemini 看示例视频，得到 `analysis/sample.json`（结构、手法和 `do_not_copy` 禁抄清单）；看每张素材图，得到 `analysis/assets.json`（外观、声线、适合的角色）。
3. **发散**：`concepts NAME --n 3`，产出 `concepts.md`。
   - **审阅**：读 `concepts.md`，按 `docs/drama-playbook.md` 打分（钩子强度、待遇反差、笑点密度、方向链条完整性、与示例的差异、AI 可拍性）。
   - 选一个方案或融合多个，意见写入 `review/concepts.md`（要具体：保留什么、换掉什么、禁用什么）。
4. **脚本**：`script NAME --concept C1 --notes-file projects/NAME/review/concepts.md`，产出 `script.json` 和 `script.md`，并自动跑 `check`。
   - **审阅**要点：
     - 前 3 秒钩子。
     - 第 20 秒前出现查验数值面板。
     - 每镜只有一个人说话，台词 ≤15 字。
     - 配乐分段不要太碎（3–4 段）。
     - 不出现示例桥段，不用极限词。
     - 屏幕和灯牌文字简短。
     - 不写“憋红脸”这类颜色描述。
     - 总时长 48–58 秒。
   - 大改：把意见写进 `review/script_vN.md`，再跑 `revise NAME --notes-file ...`。
   - 小改：直接编辑 `script.json`（`Project.save_script` 会保留旧版本），然后跑 `check`。
5. **场景空镜**：`plates NAME`。查看 `plates/*.png`，检查空镜里的文字是否正确。
6. **关键帧 + 封面**（可以并行跑）：`keyframes NAME`、`cover NAME`，再用 `sheet NAME` 生成 `review/keyframes.jpg`。
   - **审阅**：角色是否一致、构图是否符合镜头意图、屏幕文字是否正确、有无多余文字。
   - 重做：`keyframes NAME --shots S05 --force`，需要时先改该镜的 `keyframe_prompt`。
7. **视频片段**：`clips NAME`。Magi-2 首帧模式，台词写在提示词里，会生成同期声；约 2 分钟一段，并发提交。生成 id 存在 `state.json`，中断后重跑会续接，不会重复计费。
8. **质检**：`qa NAME`。Gemini 转写每段台词并给出时间，用音频能量校准到实际发声位置；同时检查崩坏和口型，结果写入 `clips/Sxx.qa.json`，并生成 `clips/Sxx.sheet.jpg`。
   - **审阅**：逐个看 sheet，遇到 severity≥2、台词不符或人物崩坏就重拍：先改 `video_prompt`，再跑 `clips --shots Sxx --force`，然后 `qa --shots Sxx --force`。
9. **剪辑表**：`edl NAME`，生成 `edl.json`，规则如下：
   - 无台词镜头保留脚本规划的时长。
   - 对话镜头只截取“台词 ± 余量”，默认 1.1 倍速（变速不变调）。
   - 长句按真实停顿拆成多条字幕。
   - 超过时长上限时，先把对话最多提速到 1.15 倍，再压缩无台词镜头。
   - 配乐按情绪分段，CC0 曲目优先。
   - 片尾定格 1.2 秒，让 BGM 淡出。

   主审对个别镜头的调整写进 `review/edl_overrides.json`，重新生成剪辑表时会保留，例如：
   - `{"S01": {"segments": [[0.3, 1.12], [1.75, 4.16]], "speed": 1.1}}`：一个片段内跳切。
     - 只有在被剪掉的那段里，人物姿势没有变化时才能用。
     - 如果人物正在转头或回身，跳切会让人“瞬间归位”，很假。S01 就是这样，最后改回了连续。
   - `{"S07": {"in": 1.2, "out": 3.9}}`：手动指定入出点。

   不要直接改 `edl.json`，它会被覆盖。
10. **成片**：`final NAME`，输出 `final/NAME_16x9.mp4`、`final/cover.jpg`、`final/NAME.srt`。
    - 规格：1080p，24fps，H.264 CRF 20，AAC 48kHz，响度 -14 LUFS。
    - 片头放一帧封面（同剪映的“封面添加至片头”），同时把封面内嵌为 MP4 缩略图。
    - 全程叠加警示语贴片。
    - **终审**：抽帧检查字幕位置和警示语、封面帧、时长 ≤60 秒。
    - 让 Gemini 看并听一遍成片（480p 代理），覆盖字幕同步、混音、节奏、穿帮和合规。
    - 主审逐条核实 Gemini 的意见，确认属实的才修。
    - 把用到的曲目授权告诉用户。

## 经验（实测）

- Magi-2 首帧模式下构图最稳、人物还原最好。参考图模式能一次生成多个镜头（“镜头1（0–3秒）…”），但服装颜色会轻微漂移。
- Magi 会把台词铺满生成时长：短句生成 4 秒，≤15 字生成 5 秒。成片每镜只截取 1.5–4 秒。
- GPT-Image-2.6 能准确渲染中文屏幕文字和灯牌（2K，quality high，约 20–30 秒一张）。参考图超过 3MB 会自动转成 JPEG，否则服务端拉取会超时。
- Gemini 转写台词准确；它给的时间戳用 `media.snap_speech` 按音频能量校准。
- 曲库里的 Kevin MacLeod 曲目是 CC BY，必须署名。默认选曲优先 CC0。
- Gemini 质检会误报“画面里出现多余字幕/乱码”，原因可能是它拿到了预期台词。凡是判 regen 的片段，都要按原分辨率抽帧核实后再决定是否重拍。
- 定妆照里的手持道具（拐杖、绳子、包）会被带进远景。关键帧提示词默认已写“不要照搬道具”，仍出现的话就在该镜头补一句“双手空着”。
- 同一道具或屏幕跨镜头时，状态要写清，例如查验后背景里的屏幕仍是红色。
- Magi 成片的两个帧问题都已在剪辑阶段自动处理，`final` 会报告 `cuts: clean`：
  - 每段末尾约 0.2 秒几乎静止，会造成“切镜前卡一下”。剪辑表用 `media.moving_range` 把出点限制在运动结束前 1 帧，台词尾音用 L-cut（声音比画面多 0.3 秒，在下一镜下淡出）补上。
  - 每段是 24 帧/秒的画面补成了 25fps（每秒重复一帧）。渲染时用 `decimate=cycle=25` 去掉这一帧，不能直接 `fps=24`，否则每秒会顿一下。变速镜头用 `framerate` 做帧融合。
- 混音要点：
  - 无台词镜头的环境声压到 -26 LUFS。
  - BGM 只在台词时段被压低（侧链用台词时间窗做门控）。
  - 整体两遍 loudnorm 到 -14 LUFS。
