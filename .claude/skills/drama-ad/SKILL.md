---
name: drama-ad
description: 制作《无尽冬日》AI 真人剧情买量视频，包括分析样片、写故事与分镜、生成关键帧和带同期声的片段、原生音频听审、剪辑以及横竖版重构图。适用于用户给出剧情方向、框架、脚本或示例并要求成片的任务。
---

# AI 剧情买量视频

主创负责整个故事、分镜、音画判断和剪辑决策。按用户的方向、时长、画幅和素材制作。动笔前看 [创作手册](../../../docs/drama-playbook.md) 和 [脚本格式](../../../docs/drama-script-spec.md)。本机如有 `%USERPROFILE%\.video-boomer\playbook-private.md`，仅在本机参考，内部材料不写入公开仓库。

## 开始

从仓库根目录运行 `python -m boomer.drama <命令> <项目>`。可以传完整项目路径，或在本次运行中设置 `VIDEO_BOOMER_DATA`、给命令加 `--data D:\本批剧情`。沿用用户这次指定的工作目录，临时文件也放在该目录中。

```powershell
$env:VIDEO_BOOMER_DATA = 'D:\本批剧情'
python -m boomer.drama new demo --direction 'D:\方向.txt' --aspect 9:16 --assets 'D:\角色' --sample-video 'D:\样片.mp4'
python -m boomer.drama analyze demo
```

方向也可传文字。没有样片、脚本或角色图就省略相应参数。默认 60 秒以内，按剧情收尾。已有项目可从需要的阶段继续。仅在要提交视频生成时才需要 Lumos 登录。`python -m boomer auth` 可检查，登录失效时运行 `python -m boomer login` 让用户飞书扫码。生图由 Codex 内置 image_gen 完成。

## 直接听和看

在 Codex Node REPL 里初始化一次。路径替换成本次项目。助手使用 `nodeRepl.emitAudio` 和 `emitImage`，把本地音画直接交给当前对话。

```js
const { openReview } = await import("./boomer/drama/listen.mjs")
const film = openReview(nodeRepl, "D:/本批剧情/demo")
```

- **样片**　`await film.sample()` 听同期声、节奏、音乐和音效，配合 `analysis/sample_sheets/*.jpg` 看构图、动作和切点。无音轨时只分析画面。把适合借鉴的拍法融进新片，不照搬具体桥段。需要跨项目复用时再把笔记留在 `analysis/`。
- **参考图**　先用联系表比同场各镜，再用 `await film.references()` 逐张看原图。图多可分批传项目相对路径。以画面自然协调为准，人物和道具都可以为喜剧效果适度夸张，无需严格套用现实比例。先看表情和动作能否一眼读懂，再看头肩、手臂与道具的接触、遮挡是否顺眼。避免人像只剩半截、头悬在壳上，也避免物件过大把人物衬得很小。出现猎奇感、恐怖谷或同场比例无故跳变时先修图。
- **片段**　`await film.clips("S01", "S02")` 按镜号听原声并看联系表。分批听，新镜头一到即可看。先听实际说了什么，再对照脚本和 `clips/Sxx.qa.json` 里的 `draft_lines`。检查是否漏词、错音、声音串角、台词拖进邻镜、尾字被切。无台词镜头也听一遍环境声。没有音轨、近静音和未核对的草稿会单独标出。
- **成片**　`await film.final()` 连听实际导出的 MP4 混音。需要定位时 `await film.final("S02", "S03")` 单听切点两侧，跳切用 `"S02.1"` 这样的片段号。结合 `review/final_sheet_*.jpg`、`final/项目名.srt` 和 `review/final_review.md` 检查字幕同步、声线一致、配乐让位、切点、节奏和故事。每张联系表含 6 秒以内的画面，时间与混音一致。快速动作或一闪而过的异常按原片局部细看。

用 `await film.range(2.5, 4.2)` 按成片秒数连续听切点两侧。第三个参数传镜号或 `"sample"`，就按该镜或样片的源时间回听。

听后可以一次记多镜。下面示例中，第一镜吻合，第二镜实际换了词，第三镜只有喘气。只记录真实听到的结果。

```js
await film.note({
  S01: true,
  S02: {matches_script: false, lines: [{text: "快把门关上", start: 0.24, end: 1.38}], audio_issues: ["换了说法"]},
  S03: {lines: [], audio_issues: ["只有喘气声"]}
})
```

时间为源片内秒数。`lines` 覆盖草稿，`[]` 明确取消对白。也可以直接编辑对应的 `.qa.json`。听不清时回听原音，暂时无法输入音频时明确说明未听部分，保留待听状态。无需额外签字或审阅文件。

## 从方向到交付

1. **创作**　先想清谁遇到了什么麻烦，做了什么，结果怎样。按需求直接写 `script.json`。需要比较方案时再写 `concepts.md`。方向是框架，每条从中发散出新创意，避免同质化。批量先横向比较钩子和冲突，避免多条撞梗。台词用口语，只说画面交代不了的信息，不复述前情，不替观众解释画面。至少一次自然提到「无尽冬日」。成片非必要不用空镜头，环境和远处目标放进有人物的画面里交代。
2. **检查**　`check demo` 输出 `script.md`，保留变更过的脚本快照。看因果是否连贯，台词和动作是否在同一时刻发生，关键道具和数字是否一致。实际输入错误按提示修，拍法、景别、对白密度按故事决定。
3. **关键帧与比例复查**　`images demo` 补齐画面参考、组首帧和封面。看 `review/keyframes.jpg` 和原图，按上面的方法核对比例，并检查站位、角色、道具、构图与文字。由当前对话用 `film.noteReferences` 记录合格图的具体依据，见[示例](../../../docs/drama-script-spec.md#参考图检查)。有问题就改提示词并运行 `keyframes demo --shots S05 --force`。重画场景或站位母版用 `plates`、`masters`，`--shots` 传地点编号。上游变了要对照复看关联首帧，必要时重画。换图后重新看原图再记录。
4. **拍摄**　`groups demo` 看计划，`clips demo` 生成并自动准备每镜音画。相邻同地点镜头自动合组到 30 秒，手工组和单拍可到 45 秒，长镜头注意超时风险。模型按提示硬切，程序按帧差切开。一镜到底的长镜头写成单镜，台词用 `at` 标时间。切点存疑看 `clips/groups/` 原片和切点报告。已有片段只需本地听看时用 `qa demo`。任务号保存在 `state.json`，中断后可原命令续接。
5. **选片和修复**　确认剧情动作完整、数字可读、脸和手自然、口型和说话人一致、景别与站位接得上。对照已看过的参考图，复核人物起身、进出、上下车前后的比例和接触点。先核实原片，能靠剪辑处理的留到下一步。单镜确实要重拍，用 `clips demo --shots S05 --solo --force`，优先用该镜关键帧，没有时取原镜头起幅。新提取的起幅也要看原图并记录，然后重跑同一命令。整组需要重拍时省略 `--solo`。组内台词溢出可增加该镜 `window`，单拍加时用 `gen_seconds`。
6. **配乐与剪辑**　优先使用用户曲目，否则选有明确授权的音乐，记录来源和署名要求。`edl demo` 按听审时间和运动范围剪辑，长句在停顿处拆字幕。用 `review/edl_overrides.json` 的 `keep` 保留说话前后的关键动作，`in`、`out`、`speed` 调整入点、出点、语速，`segments` 处理镜内跳切。听一遍加速后的短字和每句尾音。
7. **导出**　`final demo` 使用现有剪辑表，缺失时自动创建。调整听审记录、片段、配乐或剪辑参数后用 `final demo --rebuild`。先看实测指标，再按上面的成片方法听看。发现问题回到对应步骤。交付工作目录根下的 MP4，需要时附项目 `final/` 下的 SRT 和曲目署名。

## 批量和横竖版

同一条片要另一画幅时用 `variant demo demo_v --aspect 9:16`。复用原故事、台词、时长和音乐，按新画幅调整构图、站位、道具高度和机位，再独立生成画面。只有现成视频且用户要求按原片改画幅时，从原片还原镜头和台词。

`check`、`images`、`clips`、`qa`、`edl`、`final`、`review` 都可同时带多个项目，例如 `clips demo demo_v --workers 6`。生成并发由所有项目共享。等待生成时可整理配乐，或先听看已完成的片段。两个画幅的实拍结果分别核对。
