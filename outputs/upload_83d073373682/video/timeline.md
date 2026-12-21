---
videomd: 1
part: timeline
shots: 9
tokens: 498
---

# 时间线

每行一个镜头：`#编号 起-止(秒) | 键 值 | …`。键后带 `~` 的是工具推断，不带的是画面里看得到或直接测得的。
`story` 在叙事里的作用和讲的点 · `seen` 画面里看到的 · `act` 表演（情绪、强度、表情）· `camera` 运镜 · `overlay` 叠加层 · `made~` 制作方式（推断）· `material~` 素材来源（推断）· `remake` 复刻路线 · `flag` 需要复核
某一镜的全部细节在 `video/shots/编号.md`（如 `video/shots/07.md`）。

```videomd-timeline
#01 0.0-3.7 | camera 平滑运镜 | made~ AI 生成视频 46% · 次选 实拍 41% | material~ AI 生成 | remake AI 生成 · G1 | flag 低置信,待确认
#02 3.7-5.8 | camera 平滑运镜 | made~ AI 生成视频 57% · 次选 实拍 29% | material~ AI 生成 | remake AI 生成 · G1 | flag 低置信,待确认
#03 5.8-7.6 | camera 平滑运镜 | made~ AI 生成视频 60% · 次选 实拍 29% | material~ AI 生成 | remake AI 生成 · G1 | flag 低置信,待确认
#04 7.6-9.6 | camera 平滑运镜 | made~ AI 生成视频 60% · 次选 实拍 31% | material~ AI 生成 | remake AI 生成 · G1 | flag 待确认
#05 9.6-11.6 | camera 平滑运镜 | made~ AI 生成视频 70% · 次选 数字人口播 4% | material~ AI 生成 | remake AI 生成 · G2 | flag 待确认
#06 11.6-13.6 | camera 平滑运镜 | made~ AI 生成视频 60% · 次选 实拍 30% | material~ AI 生成 | remake AI 生成 · G2 | flag 低置信,待确认
#07 13.6-15.4 | camera 平滑运镜 | made~ AI 生成视频 40% · 次选 3D 渲染 30% | material~ AI 生成 | remake AI 生成 · G2 | flag 低置信,待确认
#08 15.4-17.1 | camera 平滑运镜 | made~ AI 生成视频 60% · 次选 实拍 30% | material~ AI 生成 | remake AI 生成 · G2 | flag 低置信,待确认
#09 17.1-20.9 | camera 平滑运镜 | made~ AI 生成视频 52% · 次选 实拍 24% | material~ AI 生成 | remake AI 生成 · G3 | flag 低置信,待确认
```
