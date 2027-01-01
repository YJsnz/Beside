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

## 本地 OCR 与问题草稿

从仓库根目录安装 `python -m pip install -r content/storypack/editor/requirements-ocr.txt`，随后运行：

```text
python -m content.storypack.editor.ocr_draft generate 照片草稿目录 新的校对目录
python -m content.storypack.editor.ocr_draft review 新的校对目录 p1-r1-b1 --correction "校正后的原文" --question "孩子可能问的问题" --answer "有原文依据的答案" --approve
```

识别在本机运行，按照片草稿页序处理最新版本。每个文字框保留页号、图片摘要、旋转后的像素坐标、置信度和原始识别结果。保留原照片草稿目录以便回看。问题初稿使用通用模板，需人工改写并核对答案。修改已审核内容会撤销相应审核状态，`--approve` 表示编辑已核对原页及问答。草稿不会自动发布。未识别到文字的页面保留空框列表，需人工检查。当前阅读顺序由识别引擎提供，复杂跨页需要人工核对。
