# video-boomer

制作剧情广告、分析样片或转换横竖版时，从[剧情视频工作流](.claude/skills/drama-ad/SKILL.md)开始。脚本样例和听审记录格式见[项目文件说明](docs/drama-script-spec.md)。

音画判断由当前对话完成。声音用本机 Qwen3-ASR 听：`python -m boomer.drama listen 项目` 盲转写每镜原声，打印实际说的话、时间、音高和与脚本的差异，`note` 记录结论。画面用你自己的看图工具打开原图和联系表，`refs` 列出待看的参考图，`note-refs` 记录依据。识别结果只代表字和时间，情绪、口型和配乐要结合画面和指标判断，向用户说明听审基于本地语音识别。

维护代码时可用 `python -m unittest discover -v` 检查本地流程。测试以合成素材和模拟的生成服务、识别模型运行。
