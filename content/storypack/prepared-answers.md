# 预生成答案索引

StoryPack v1 的 `assets` 可包含未被正文引用的资源。需要离线答案时，在包内根目录加入 `prepared-answers.json`，并将索引和每个 WAV 的大小、SHA256 声明在原有 `assets` 中。正文清单结构保持 v1 不变。

```json
{
  "version": 1,
  "bookId": "book-example",
  "editionId": "edition-1",
  "packRevision": 1,
  "voiceId": "approved-storyteller-reference-v1",
  "entries": [
    {
      "segmentId": "seg-001",
      "text": "小船漂向荷叶旁边。",
      "asset": "audio/answers/answer-001.wav",
      "reviewReference": "review-001"
    }
  ]
}
```

索引须与包的书籍、版次、修订一致。每条记录引用已有段落和声明的 PCM16 WAV。`voiceId` 是项目内音色标识。`reviewReference` 记录审核依据，授权与审核由发布端核实。索引和音频应一起审核，确认录音逐字对应文本。

设备通过 `load_prepared_answers(installed_pack, voice_id=...)` 读取索引，再将记录交给 `PreparedAnswerPlayer`。调用方须先确认当前孩子和会话有权使用该包。播放时重新校验 WAV 摘要和阅读上下文。缺失、损坏或音色不匹配时拒播。
