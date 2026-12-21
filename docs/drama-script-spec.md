# 剧情项目文件

每个项目一个文件夹。`new` 写入 `brief.json`，主创写 `script.json`。这两个文件足以开始创作和生成。分析笔记、备选方案、故事梗概和审阅意见按项目需要保留。文件统一用 UTF-8。

## 1. 最小可运行脚本

下面是一个两镜示例。同地点的两镜同组生成，以场景空镜和第一镜关键帧为参考，主角外观写进画面提示词，台词只写一次。没有角色图也能运行。

```json
{
  "title": "最后一块煤",
  "style": "Photorealistic live-action winter drama, blue window light and warm furnace glow.",
  "locations": [
    {
      "id": "L1",
      "plate_prompt": "A small shelter, a black iron furnace on the left, a wooden coal bin on the right.",
      "blocking": "炉子在左，煤箱在右，穿棕大衣的守夜人蹲在煤箱旁。"
    }
  ],
  "shots": [
    {
      "id": "S01",
      "seconds": 2.8,
      "location": "L1",
      "shot": "平视中近景",
      "camera": "从空煤箱移到手掌",
      "keyframe_prompt": "A worried adult night watchman in a brown parka kneels by the empty wooden bin, one small lump of coal on his open palm. A faint fire glows on the left.",
      "video_prompt": "守夜人张开手掌，盯着最后一块煤，抬眼望向左边的炉子。",
      "dialogue": [{"who": "extra", "speaker": "守夜人", "line": "在无尽冬日，这点煤能撑多久？", "emotion": "压低声音"}],
      "end_state": "煤还在右手，炉火很弱。",
      "music": "suspense"
    },
    {
      "id": "S02",
      "seconds": 1.8,
      "location": "L1",
      "shot": "炉门特写",
      "camera": "固定",
      "video_prompt": "右侧伸来棕袖子的手，把煤送进炉膛。火苗蹿起一瞬，随即熄灭。只有一声轻响，无台词。",
      "music": "silence"
    }
  ],
  "cover": {
    "title": "只剩一块煤",
    "prompt": "An adult night watchman holds a single lump of coal in front of a dying furnace. Leave space above for the title."
  }
}
```

运行 `python -m boomer.drama check demo` 看审阅表，`groups demo` 看每次生成的真实计划时长。这里及下文假设已设置 `VIDEO_BOOMER_DATA`。也可将 `demo` 换成项目完整路径。

## 2. 从样片到分镜

`analyze` 返回素材路径、`analysis/sample_sheets/*.jpg` 和 `analysis/sample_audio.wav`。每格标着样片秒数，无音轨时 `sample_audio` 为 `null`。听原声，结合用户给的 `sample_script`，提炼哪些反转、声音、景别变化值得借鉴。要复用分析时，`analysis/sample.json` 可按镜头记起止时间、动作、台词、运镜、音效和不照搬的桥段。`analysis/assets.json` 可记素材外观、适用角色和声线。

需要比较创意时，在 `concepts.md` 并排写各方案的钩子、冲突、解决办法和最难拍的一镜。选定方向后用几句话讲通因果。脚本可加 `story`、`logline`、`must_know`、`terms`、`review_notes`，分镜可加 `beat`、`logic`。这些给创作者自己看，不影响生成资格。

## 3. 分镜字段

| 字段 | 写法和用途 |
|---|---|
| `title`、`style` | 片名和统一的画面风格。`style` 会放在图片提示词前面。 |
| `cast` | 按需引用 `brief.json` 的素材。`id` 标识角色，`asset` 是素材 ID，`name` 是角色名。`look_en` 给生图，`look_zh` 用可见外观指认说话人，`voice` 写年龄、音色和说话特点。 |
| `locations` | 地点用 `id` 引用。`plate_prompt` 给场景空镜，`blocking` 定门窗、道具和人物站位，`background_motion` 可指定背后的环境。 |
| `shots[].id`、`seconds` | 镜号在片内唯一，建议 `S01`、`S02`。`seconds` 为正数，估计动作与对白需要的秒数。实际成片时长按剪辑表的帧数算。 |
| `location`、`cast` | 引用地点和本镜出镜的主要人物。没有定妆照的人物可直接在提示词中描述。 |
| `shot`、`camera` | 景别、视角和运镜。写清观众要看到什么，动作有先后时写明次序。 |
| `keyframe_prompt` | 英文关键帧构图，写明人、道具、位置和动作起点。每组第一镜和单独拍摄的镜头需要它。组内其他镜头写了也会画出关键帧，作为该镜的构图参考。 |
| `video_prompt` | 中文动作和可见变化。每镜有独立的空间参照。文字道具写明“牌上写着……”以区别对白。 |
| `dialogue` | 按说话顺序的数组。`who` 填角色 ID 或 `extra`，`line` 填原话，可选 `emotion`。长镜头里可加 `at: [开始, 结束]`，标出这句在本镜第几秒说。用 `extra` 时可补 `speaker` 指明是谁。程序把说话人、情绪和台词写入视频提示词。旧脚本已经在 `video_prompt` 引用同一句时沿用原位置。修改旧稿记得同步旧引文。 |
| `must_show`、`acting`、`end_state` | 可选。分别写剧情依赖的可见变化、表演节拍、镜头结束时的人物和道具状态。末态也给同场下一张首帧参考。 |
| `changes` | 可选。本镜造成、之后一直保持的变化，写变化后的样子，例如“两道冰墙右移，右屋只剩原来一半宽”。人物换位、道具坏掉或拿走、换衣服同样写这里。程序在前一个状态图上只画这一处变化，存为状态母版 `masters/<地点>@<镜号>.png`。同场后面的关键帧、组和单拍都照最新的状态母版，提示词写明变化不复原。`end_state` 只管下一镜的衔接，不能代替 `changes`。 |
| `background` | 覆盖本镜的背景描述。反打时可注明背后是哪一侧。 |
| `music` | 按镜填写配乐情绪，对应 `bgm/library.json` 的 `mood`。默认 `suspense`，`silence` 表示不铺配乐，原声保留。 |
| `cover` | 配置 `title`、可选 `subtitle` 和画面 `prompt`。使用封面时，首帧展示一帧，MP4 另嵌缩略图。 |

角色示例，需要素材列表中有 `守夜人`。同一地点多镜有人物时，程序用场景图和定妆照画站位母版，让不同组的首帧共享空间关系。站位母版只代表开场状态。场景中途被改过，后面的镜头靠 `changes` 生成的状态母版保持改过的样子，否则硬切回全景时模型会按开场布局复原。

```json
{"id":"guard","asset":"守夜人","name":"老周","look_zh":"穿棕大衣的男人","look_en":"An adult man in a brown quilted parka and a dark knit cap.","voice":"中年男声，低沉，语气急促"}
```

### 拍摄分组

- 默认将同地点、相邻的镜头合成一组，按约每秒 4 字留对白时间，自动合组上限 30 秒，各组同时生成。`window` 指定一镜在组内的秒数。按整秒生成时各镜等比例分配余量。手工组和单拍支持 4–30 秒，这是 Seedance 2.6 的时长范围，`check` 会报错。
- `solo: true` 让自动分组时该镜单拍。用 `clips --solo` 重拍时沿用该镜所在组的模式。单拍默认按动作或对白时长取较大值，再加一秒。可用整数 `gen_seconds` 明确指定单拍秒数。
- 一镜到底写成一个镜头。`seconds` 填全长，`camera` 按先后写推拉摇移，`video_prompt` 按时间段写动作和机位落点，每句台词用 `at` 标时间。这样的镜头总是单独生成，手工组里不能放它，生成长度不超过 30 秒。剪辑按一镜处理，只调入出点和整体语速，不在镜内跳切。
- 手工分组用顶层 `"clip_groups": [["S01", "S02"], {"shots": ["S03", "S04"]}]`。每组保持脚本顺序，镜头相邻且地点一致。未列出的镜头单拍。
- 所有片段都用参考图片模式：本组人物的定妆照（三视图和脸部特写）、地点空镜、站位母版和本组已有关键帧一起上传，提示词按“[图片1]”“[图片2]”说明每张图的用途，整段都对照这些图，人物和场景不易走样。首帧模式已停用（视频从关键帧原像素起步，会带上参考图的画风，和前后镜头突变），脚本里的镜头和组都不能写 `mode`，`check` 会报错。要单拍写 `"solo": true`。
- `check` 检查镜号、引用、时长和分组，另列可能残留的旧台词和过短的对白窗口。它不会根据镜头比例、关键词重合率或句数评判故事。

### 参考图检查

生成视频前，主创对比同场各镜并看原图。比例按真实情况保持协调，判断重点是人和物比例合理、表情清楚、遮挡自然。先看 `review/keyframes.jpg` 确认站位和构图，再列出待看的原图，用自己的看图工具逐张打开。

```powershell
python -m boomer.drama refs demo                                   # 没有有效记录的空镜、母版、状态母版、首帧、封面和单拍起幅
python -m boomer.drama refs demo plates/L1.png keyframes/S01.png   # 指定几张
```

看完再单独记录，写这张图上实际可见的依据。以下为示例。

```json
{
  "plates/L1.png": "门槛和炉底在同一地面，桌面低于窗台。",
  "masters/L1.png": "两人站在同一排，头部大小相近，桌沿到两人腰部。",
  "keyframes/S01.png": "坐下后膝盖能伸进桌下，脚落在地面，炉高与母版一致。"
}
```

```powershell
python -m boomer.drama note-refs demo D:\本批剧情\demo\review\refs_note.json
```

`refs --all` 连已记录的一起列出。看错可用 `{"keyframes/S01.png": false}` 撤销。记录保存在 `review/references.json`，按文件内容校验。只有用 `refs` 列出之后没再改过的图才能记录。程序检查记录是否对应当前图片，比例由主创看图判断。

`clips` 每组新提交前核对实际使用的生成图和同场已有空镜、母版。自动补出的首帧和单拍抽取的 `clips/S05.first.png` 也要看。缺记录或换图时该组停在上传前，按提示看图、记录后重跑原命令。原始角色素材、已有任务的续传和本地听审不受影响。上游改图后对照复核下游首帧，已有视频需重拍时指定 `--shots` 和 `--force`。

## 4. 听审和字幕

`clips` 每生成一组即准备逐镜材料。`qa demo --shots S01 S02` 可单独处理已有视频，`--force` 重建本地材料。同一条素材的听审修正会保留。重拍换片后，旧素材的时间和结论不再沿用。

| `clips/S01.qa.json` 字段 | 含义 |
|---|---|
| `sheet`、`audio`、`clip_seconds` | 带源片秒数的联系表、24 kHz 单声道 WAV 和片长。`audio: null` 表示无音轨。 |
| `draft_lines` | 脚本原文配上按声音活动、字数和停顿推算的起止点。环境声或音乐可能干扰估算。 |
| `matches_script` | 默认 `null` 表示待听。听者判断一致写 `true`，有差异写 `false`。 |
| `lines` | 按实际听到的内容和时机填写。省略时通常用草稿，若已标记 `matches_script: false` 就保留原声、停用草稿字幕。空数组表示确实没有台词。起止点为源片内秒数，不含变速，顺序与实际对白一致。 |
| `audio_issues` | 听到的异常，例如错音、串角、尾音截断或背景杂音。 |

`listen demo --shots S01 S02` 用本机 Qwen3-ASR 盲转写原声，每字带时间，结果存在 `clips/S01.asr.json`，片段不变就复用，`--force` 重听。输出按停顿分句，附音高和与脚本的逐字差异。没有人声能量或音高的字标为疑似幻听。模型默认 `Qwen/Qwen3-ASR-1.7B` 和 `Qwen/Qwen3-ForcedAligner-0.6B`，可用 `VIDEO_BOOMER_ASR_MODEL`、`VIDEO_BOOMER_ASR_ALIGNER` 指向本地目录。

若听到第一镜改了词，第二镜的确没说话，第三镜台词对、时间按识别结果，可这样记录。

```json
{
  "S01": {"matches_script": false, "lines": [{"text": "在无尽冬日，这块煤能烧多久？", "start": 0.18, "end": 2.86}], "audio_issues": ["实际说法有变化"]},
  "S02": {"lines": []},
  "S03": {"matches_script": true, "times": "asr"}
}
```

```powershell
python -m boomer.drama note demo D:\本批剧情\demo\review\heard.json
```

`"lines": "asr"` 采用识别出的句子和时间，`"times": [[0.2, 1.4]]` 或 `"times": "asr"` 保留脚本原文只换时间。片段换过后要先重新 `listen` 才能记录。已有项目的 `lines` 仍可直接编辑。修正后运行 `final demo --rebuild`。看 `review/final_review.md` 后，`listen demo --final` 逐镜转写成片混音并对照字幕，`--final --shots S01` 定位一镜，`--range 2.5 4.2` 跨切点听成片时间，加 `--source S02` 或 `sample` 按源片时间。切片来自成片 MP4 的同一次解码，按 24 fps 的帧边界切分。

## 5. 剪辑和音乐

`edl demo` 根据运动范围、对白时间和全片时长预算生成 `edl.json`。每镜按有效对白时长估算语速，两句间的空白不计入。全片默认提速 1.2 倍，自动调整后最高 1.55 倍。BGM 保持原速。长句在停顿处拆分。用 `review/edl_overrides.json` 保留需要反复应用的修改。

```json
{
  "S01": {"keep": [0.05, 2.7]},
  "S02": {"in": 0.3, "out": 2.1, "speed": 1.05},
  "S03": {"segments": [[0.25, 1.1], [1.8, 3.2]]}
}
```

`keep` 扩展剪辑范围以保留动作。`in`、`out` 和 `segments` 均为源片秒数。`speed` 是本镜相对速度，最终还会乘 1.2。跳切前后注意手势和道具位置。调整后回听接缝。

曲目放入项目的 `bgm/`。用户提供曲目时用用户的，否则由 agent 自行找授权明确的曲目放入，记录真实来源和授权。批量出片时自找的同一首曲子最多用在一半的成片里，横竖版算同一条。`library.json` 示例中的文件名和许可仅示意。

```json
[{"file":"track.wav","mood":"suspense","offset":0,"gain_db":0,"title":"示例曲目","artist":"作者","license":"CC0 1.0","page_url":"来源页","attribution_required":false}]
```

`offset` 是从曲目第几秒开始，`gain_db` 是相对增益。连续同情绪镜头合成一段。优先选情绪相符的曲目，缺少该情绪时从现有曲目中选。使用有署名要求的作品时随片提供署名。

## 6. 横竖版

`variant demo demo_v --aspect 9:16` 复制输入、分析、脚本和音乐，源脚本另存为 `source_script.json`。改构图、景别、机位、站位和封面画面，保留人物、地点、时长、台词、音乐和封面文字。`check` 会对照原稿。两版分别生成素材和听审。

- **9:16**　同框人物按前后景深、上下位置错开。关键道具可举到脸旁。字幕约在 y=1530–1610，警示语约在 y=1818–1894。人脸和关键道具尽量留在画面中段。
- **16:9**　用左右关系和斜向纵深安排人物，反打守轴。字幕底边约在 y=894，警示语约在 y=982–1058。检查屏幕文字、手部动作和重要道具是否被遮挡。
