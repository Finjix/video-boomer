# video-boomer

制作剧情广告、分析样片或转换横竖版时，从[剧情视频工作流](.claude/skills/drama-ad/SKILL.md)开始。脚本样例和听审记录格式见[项目文件说明](docs/drama-script-spec.md)。

音画判断由当前对话完成。在仓库根目录的 Codex Node REPL 中加载 [listen.mjs](boomer/drama/listen.mjs)，用 `openReview(nodeRepl, 项目路径)` 读取样片、逐镜原声和成片混音。音频能量只能估算时间，听后再填写实际对白和判断。

维护代码时可用 `python -m unittest discover -v` 检查本地流程。测试以合成素材和模拟的生成服务运行。
