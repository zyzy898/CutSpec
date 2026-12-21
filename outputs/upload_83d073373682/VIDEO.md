---
videomd: 1
name: source
description: 《source》。 制作方式（推断）：AI 生成视频 100%（待确认）
source:
  file: source.mp4
  sha256: 83d0733736822f55e8dbf4d778b201c5f98c7e244c52f294fa1cdfa2a3174a1b
  duration: 20.9
  size: 1280x720
  fps: 30.0
  aspect: '16:9'
shots: 9
lang: zh
made_mix:
  ai_video: 1.0
confidence: 0.549
readers:
- tools
open_questions: 12
generator:
  name: muse-video
  version: 0.1.0
---

# source.mp4

**结论**（推断）：实拍还是 AI 待确认 100%；声音：BGM 123.0BPM（待确认，倾向现成曲库配乐）
**制作方式**（推断，按时长）：AI 生成视频 100%（待确认）
**复刻**：AI 视频 9 镜 → 3 个生成单元、3 次 MiniMax H3 / H3 Max 调用

## 下一步

- 没开 VLM：能看图就先复核，`muse-video review <本目录>` → 填 `review_answers.json` → `muse-video apply-review <本目录>`
- 复刻：生成、拼接和验收由 Capsule Cinema 负责。`muse-video remake <本目录>` 会交给它，能自动做的先做掉，其余原片占位；`remake/status.md` 逐镜写了还要做什么。拿到新镜头写进 `remake/mine.json` 再跑一次
- AI 类镜头：提示词在 `video/remake.md` 的「生成单元」；要自动生成用 Capsule Cinema：`scripts/remake_reference.py prepare <本目录>`，再 `run <jobs.json> --dry-run`，会计费，先问用户

## 不确定点

- VLM 没有生效（未开 VLM；实拍/AI/3D 的区分只靠像素统计，可信度有限。能看图的 agent：运行 muse-video review 逐镜看图并 apply-review 并入；否则建议配置 VLM：设置 GEMINI_API_KEY 直接用 Gemini；用其他多模态模型（GPT-4o、豆包、Qwen-VL…
- 镜头 #1（0.0–3.7s）：AI 还是实拍待确认：没有 24fps 源的重复帧、没有 AIGC 或生成工具标识，判 AI 主要靠画面干净、传感器噪声少；从平台下载、重新压缩过的实拍也会这样，需要看图确认
- 镜头 #2（3.7–5.8s）：AI 还是 24p 相机实拍 / 影视片段待确认：只有帧率证据（24fps 源，电影和电视剧也是这个帧率）、没有 AIGC 标识，需要看图确认
- 镜头 #3（5.8–7.6s）：AI 还是 24p 相机实拍 / 影视片段待确认：只有帧率证据（24fps 源，电影和电视剧也是这个帧率）、没有 AIGC 标识，需要看图确认
- 镜头 #4（7.6–9.6s）：AI 还是 24p 相机实拍 / 影视片段待确认：只有帧率证据（24fps 源，电影和电视剧也是这个帧率）、没有 AIGC 标识，需要看图确认
- 镜头 #5（9.6–11.6s）：AI 还是 24p 相机实拍 / 影视片段待确认：只有帧率证据（24fps 源，电影和电视剧也是这个帧率）、没有 AIGC 标识，需要看图确认
- 镜头 #6（11.6–13.6s）：AI 还是 24p 相机实拍 / 影视片段待确认：只有帧率证据（24fps 源，电影和电视剧也是这个帧率）、没有 AIGC 标识，需要看图确认
- 镜头 #7（13.6–15.4s）：AI 还是实拍待确认：没有 24fps 源的重复帧、没有 AIGC 或生成工具标识，判 AI 主要靠画面干净、传感器噪声少；从平台下载、重新压缩过的实拍也会这样，需要看图确认
- 另有 4 处，见 `video/timeline.md` 里带 `flag` 的行

## 地图

先读本页；要细节时只打开需要的文件。每行是 `路径 | 约 token | 里面有什么 · 什么时候读`，路径相对本目录。

```videomd-map
video/timeline.md | 512 | 时间线：一行一个镜头 · 想知道某段讲什么、哪镜要复核、某镜怎么做
video/content.md | 62 | 内容与结构 · 要讲什么、叙事线、结构时间轴、台词
video/cast.md | 51 | 角色、场景与道具 · 做角色参考图、写首帧提示词
video/sound.md | 327 | 声音 · 人声、BGM、音效、节拍和来源
video/rhythm.md | 479 | 节奏与关键帧 · 切点和转场的时间、镜头长度、画面变化曲线、每镜关键帧
video/remake.md | 2879 | 复刻方案 · 生成单元、拍摄场次、代码合成、要准备的真实素材、表演与情绪
video/shots/*.md | 479 | 逐镜细节，token 是每个文件的平均值 · 核实某一镜：看得到的、推断和依据、提示词、帧图
breakdown.json | 23821 | 完整原始数据 · 程序读取；模型一般不用打开
shots/ | - | 每镜的联系表和首尾帧 · 看图核实
storyboard.jpg | - | 全片故事板 · 一眼看全片
audio.png | - | 声音波形和节拍图 · 看节奏
```

## 读法

- 每行一个镜头：`#编号 起-止(秒) | 键 值 | …`。键后带 `~` 的是工具推断，不带的是画面里看得到或直接测得的。
- `story` 在叙事里的作用和讲的点 · `seen` 画面里看到的 · `act` 表演（情绪、强度、表情）· `camera` 运镜 · `overlay` 叠加层 · `made~` 制作方式（推断）· `material~` 素材来源（推断）· `remake` 复刻路线 · `flag` 需要复核
- 某一镜的全部细节在 `video/shots/编号.md`（如 `video/shots/07.md`）。
- 「看到的」可以对着截图核实；「推断」是工具和看图模型的判断，依据写在每镜文件的「判断依据」里，两者对不上时以截图为准。
