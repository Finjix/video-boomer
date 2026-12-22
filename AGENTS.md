# video-boomer

制作剧情广告、分析样片或转换横竖版时，从[剧情视频工作流](.claude/skills/drama-ad/SKILL.md)开始。脚本样例和听审记录格式见[项目文件说明](docs/drama-script-spec.md)。

音画判断由当前对话完成。声音用本机 Qwen3-ASR 听：`python -m boomer.drama listen 项目` 盲转写每镜原声，打印实际说的话、时间、音高和与脚本的差异，`note` 记录结论。画面用 `python -m boomer.drama look 项目` 列出每镜的检查项和自动提示（镜内硬切、定格、静帧、黑场、闪烁、烧进画面的字、多出来的人、人脸对不上定妆照、景别和口型可疑），再用你自己的看图工具打开联系表、细看图、人物对照图和场景对照图逐项判断，结论同样用 `note` 记录（画面结论要先 `look` 过这一版片段）。识别和检测结果只是线索，情绪、口型、穿帮和配乐要结合画面和指标判断，向用户说明听审基于本地语音识别。参考图是定妆照、程序画的站位图，加上 Nano Banana 3 按脚本画的道具图（`props`）、空景（`place`）、站位母版、`changes` 之后的状态母版和关键帧（`keyframe_prompt`，每次生成的第一镜必须写）；封面取成片画面。`python -m boomer.drama stills 项目` 画出现在能画的图（依据的图认可后才画下一层），每张只出一张，你打开对照图、原图和 `review/stills.jpg` 审核，能用就 `--ok`，不达标就改它来自的文字或 `--ids <id> --force` 重新生成，认可后才交给视频模型。

维护代码时可用 `python -m unittest discover -v` 检查本地流程。测试以合成素材和模拟的生成服务、识别模型运行。
