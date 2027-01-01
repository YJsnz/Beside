# StoryPack 制作与校验工具

离线预生成答案可随书包附带[答案索引](prepared-answers.md)，供设备核对音色和音频后播放。

[制作流程](../workflow.md) · [样包说明](../README.md) · [服务端模块](../../software/server/app/README.md)

这个目录规划为可在本地和服务端后台任务中复用的内容工具。输入为已获准处理的素材及制作参数，输出为校验报告、内容清单与版本化压缩包。工具不直接操作家庭、账户或班级数据库。

| 规划模块 | 输入与产物 |
| --- | --- |
| importers | 手机拍照、PDF 或图片、出版社授权电子稿与配音 → 按版次和页序排列的素材 |
| editor | OCR、页段、插图线索、朗读顺序、音频时间和证据引用的可编辑中间稿 |
| compiler | 已复核稿件 → 音频与页面索引、问答及分支、资源清单 |
| validator | 检查页段引用、版本、证据、语种、缺失资源、重复 ID 和文件完整性 |
| exporter | 输出不可变修订的 StoryPack，保留旧版供兼容与回退测试 |

制作身份决定可选发布范围。团队管理公共书库，授权教师可提交教学内容，家长可为自己的家庭制作私有版本。家庭原稿、草稿、私有书包分户保存，不通过同 ISBN 或同名书自动合并到公共版。公共上架须单独提交、核对权利并审核，原有家庭记录不会转移。

M0/M1 先用[三页样书](../../lab/storypack/boat/story.json)验证安装与离线阅读。M2 建议开放自助制作。模型提供草稿、人工负责复核，服务端管理权限与发布，工具只处理内容。

## 授权电子稿与配音导入

在项目根目录运行 `python -m content.storypack.importers.licensed_draft source.json private/new-draft --edition edition-1`。输出目录必须不存在。清单示例如下，`sha256` 替换为实际 WAV 的小写 SHA-256。

```json
{
  "bookId": "book-1",
  "editionId": "edition-1",
  "authorization": {
    "reference": "permit-1",
    "uses": ["text_import", "audio_import"],
    "expiresAt": "2035-01-01T00:00:00Z"
  },
  "audio": {"path": "voice.wav", "sha256": "替换为实际校验值"},
  "segments": [{"id": "s1", "page": 1, "text": "第一段。", "startMs": 0, "endMs": 900}]
}
```

音频须位于清单目录内，支持单声道或双声道 16 位 PCM WAV。时间范围左闭右开，按页和时间排序。工具核对版次、许可字段、期限、文件校验值与段落边界，生成私有草稿和音频副本。许可引用的真实性仍需人工核验，导入不会公开发布。
