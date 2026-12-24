# video-boomer

制作剧情广告、分析样片或转换横竖版时，从[剧情视频工作流](.claude/skills/drama-ad/SKILL.md)开始，字段和记录格式见[项目文件说明](docs/drama-script-spec.md)。

- 故事和剪辑由当前对话（主 agent）完成。所有审核都派子代理逐项审，主 agent 核对后下结论，不问用户要审核，分工见[子代理审核](.claude/skills/drama-ad/SKILL.md#子代理审核)。
- 参考图：`python -m boomer.drama stills 项目` 分轮画，每张由子代理对着对照图、原图和 `review/stills.jpg` 审过、主 agent 确认能用才 `--ok`，不达标就局部编辑、改它来自的文字或重画，次数用完择优。没认可的图不会交给视频模型。
- 声音：`listen` 用本机 Qwen3-ASR 盲转写。画面：`look` 列出检查项和自动提示，子代理再打开联系表、细看图、人物对照图和场景对照图逐项看。结论由主 agent 确认后用 `note` 记录，画面结论要先 `look` 过这一版片段。
- 识别和检测结果只是线索。情绪、口型、穿帮和配乐结合画面和指标判断，向用户说明听审基于本地语音识别。

仓库是公开的，内部材料不写进来。改代码后运行 `python -m unittest discover -v`，测试用合成素材和模拟的生成服务、识别模型。改了命令、字段或限制，同步改对应的那一份文档，每条规则只写一处。
