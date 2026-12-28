# 中间稿

[所属模块](../README.md) · `editor`

整理页段、音频、阅读顺序和证据标注。

**验收目标**　同页多段和无字页均能保留来源。

## 三种听法

`narration_catalog` 校验同一原版的基础、细节和思考资源。每种听法使用独立版次，
页段锚点及顺序必须一致，各自保留文本、音频和版权信息。目录内的 JSON 示例结构如下。

```json
{"version":1,"bookId":"book","sourceEditionId":"source","revision":1,
 "modes":{"basic":"basic/manifest.json","detail":"detail/manifest.json","thinking":"thinking/manifest.json"}}
```

在仓库根目录运行 `python -m content.storypack.editor.narration_catalog 路径/catalog.json --mode detail`。
追加 `--play-segment 片段编号` 可播放本地 WAV 对应片段。工具校验全部资源后输出指定听法预览。
