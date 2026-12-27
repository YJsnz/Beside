# 包导出

[所属模块](../README.md) · `exporter`

将合格资源按不可变修订导出为 StoryPack。

**验收目标**　不覆盖同一版本，不混入家庭录音和身份信息。

## 音频和证据校对导出

从已解包的 StoryPack 目录及答案计划导出新修订。计划格式参考[童声答案清单](../../../lab/voice/plans/pond-child-answers.json)。工具校验资源摘要、PCM WAV、页段原文引用、答案音频绑定及版次，失败时不创建输出。仅打包清单声明的资源，并附带 `reviewed-knowledge.json`。源目录和已有输出保持不变。

```powershell
python -B -m content.storypack.exporter.reviewed_pack `
  --pack-root private/source-pack --plan private/answers.json `
  --revision 2 --review-reference 实际审核编号 --output build/reviewed.zip
```

新修订须大于源修订。审核编号由调用方提供，仍需人工核对音频内容、授权和证据。工具不会识别家庭录音或身份信息，导出前须检查源清单。知识索引供后续发布接入，目前实验室联调仍从答案计划读取问法。
