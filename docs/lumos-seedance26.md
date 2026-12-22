# Lumos 接口：Seedance 2.6 和 Nano Banana 3

剧情工作流用 Seedance 2.6 参考图片模式（`lumos_api.lumos.submit_seedance_reference`）生成 720p 片段，用 Nano Banana 3（`lumos_api.lumos.submit_nano_banana`）画参考图。哪些图怎么用见[参考图从哪来](drama-script-spec.md#参考图从哪来)。

接口于 2026-12-21 从 Legil 4.5.4 页面探得：用已登录的浏览器打开 `legil/video-ai/image-to-video`、`video-to-video` 页面，拦截「创建视频」的提交请求（不发出），并读取页面 JS 的表单配置，再真实生成验证。页面更新后用 `probe/capture.py`（手动点页面）或 `probe/drive.py`（无头浏览器）重新探，两者都拦下提交，不花额度。

## 认证和上传

与其他 Lumos 模型相同，见 [lumos-api](https://github.com/Finjix/lumos-api)。上传素材用 `lumos.upload(path, "image-to-video")`（视频生视频页面用 `"video-to-video"`）。

## 图生视频 `POST /generations/image-to-video`

参考图片模式（页面拦截到的请求体）：
```json
{"generation_mode": "image", "reference_images": [{…, "reference_type": "BASE"}],
 "reference_audios": [{…}], "prompt": "…", "generate_audio": true, "output_format": "mp4",
 "resolution": "720p", "aspect_ratio": "16:9", "duration": 13, "sample_count": 1,
 "model": "doubao-seedance-2-6-261215"}
```
首尾帧模式为 `"generation_mode": "frames"`，首帧 `BASE`、尾帧 `LAST_FRAME`，宽高比固定 `adaptive`（跟随首帧），不带参考音频。没有 `enhance_prompt` 字段。

## 视频生视频 `POST /generations/video-to-video`

参考生视频模式：
```json
{"reference_videos": [{…, "reference_type": "BASE"}], "generation_mode": "reference_video",
 "prompt": "…", "generate_audio": true, "output_format": "mp4", "resolution": "720p",
 "aspect_ratio": "16:9", "duration": 5, "sample_count": 1, "model": "doubao-seedance-2-6-261215"}
```
页面另有视频编辑（`video_edit`）和视频延长（`video_extend`），两者宽高比固定 `adaptive`，提示词需带「编辑视频、增加、删除、替换」或「向前/向后延长、续写」等关键字；参考生视频的提示词要避开这些词，否则可能被识别成编辑或延长而失败。

## 参数范围（页面配置）

| 项 | 取值 |
|---|---|
| model | `doubao-seedance-2-6-261215` |
| duration | 4–30 s，步长 1，默认 5 |
| resolution | `720p`（默认）/ `1080p` / `4k`；4k 只出 1 条 |
| aspect_ratio | adaptive（默认）/ 16:9 / 4:3 / 1:1 / 3:4 / 9:16 / 21:9 |
| sample_count | 1–2 |
| output_format | mp4 / mov |
| reference_images | ≤30 张，≤30 MB，边长 300–6000，宽高比 2:5–5:2 |
| reference_audios | ≤10 段，mp3/wav，≤15 MB，2–30 s |
| reference_videos | ≤10 段，mp4/mov，≤200 MB，2–30 s，总像素 409600–8295044 |
| prompt | ≤9999 字符；页面建议中文 500 字以内、重要内容前置，用「[图片1]xxx，[图片2]xxx」指认参考图，台词放进双引号 |
| generate_audio | 默认 true，生成人声、音效和背景音乐 |

页面提示「不支持上传含有真人人脸的参考图」，加入素材白名单的素材可绕过 Seedance 系列的真人校验（Legil 4.4.1）。

## 实测（2026-12-21）

两镜的剧情组，三张生成式真人定妆照加三张场景参考图，约 1500 字提示词，13 秒 720p 16:9：

- 定妆照没有被真人校验拦下，提交到出片约 8.7 分钟。
- 输出 1280×720 H.264、24 fps（313 帧），AAC 32 kHz 立体声。
- 约每 4 帧有一帧几乎与前一帧相同（实为约 18 fps 的动作补到 24 fps）。`motion_stats` 判为 `dedup`，剪辑先用 mpdecimate 去掉重复帧再按 24 fps 补帧。
- 两镜按提示硬切，切点在 6.08 秒（计划 5.33 秒），`split_group` 能找到。
- 人物外观、站位、窗户和道具都照参考图，连画风一起照搬：参考图噪点多、油腻，视频也跟着变。
- 普通话台词与脚本逐字一致（本地 Qwen3-ASR 转写）。
- 模型偶尔把台词当字幕烧进画面底部，提示词写明不出现字幕也会，看片的文字检测会标出来。

## x2 超分

- 模型 Real-ESRGAN x2plus（RRDBNet，BSD-3），代码写在 `boomer/drama/upscale.py`，权重哈希固定，不需要安装 basicsr。
- RTX 5060 半精度约 0.5 秒/帧，显存约 3 GB；Windows 下没有 Triton，`torch.compile` 用不了。realesr-general-x4v3 快 4 倍，但人脸发蜡、偏暗，不用。
- 重复帧按源片判定，直接复用上一帧的放大结果：超分会把这对帧之间的噪点放大成真差异。每段的首尾和接缝也避开重复帧。

## Nano Banana 3 参考图

- 模型 `gemini-nano-banana-3`。带参考图走 `/generations/image-to-image`（`generation_mode: image_generate`，图用 `lumos.upload(path, "image-to-image")` 上传），不带图走 `/generations/text-to-image`。
- 最多 14 张参考图，其中最多 4 张保持人物一致的人像、10 张要画进画面的物体图。分辨率 1K–8K，一次 1–4 张，工作流每次只要一张。要几张只出了一部分时任务状态是 `PartiallySucceeded`，`lumos.wait` 当作失败抛出。
- 实测（2026-12-22）：2K 约 1 分钟，PNG 约 2700×1500（2720×1530 和 2752×1536，不一定正好 16:9），脸和衣着贴近定妆照，皮肤和雪地细节干净。
- 反常的大小要画在图里：“只到大人胸口”的小帐篷，Seedance 单凭文字连拍四条都是成人帐篷，给它一张画对的参考图后始终是小帐篷，但构图、机位和站位也几乎照搬那张图。
