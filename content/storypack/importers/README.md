# 书稿导入

[所属模块](../README.md) · `importers`

统一处理照片、PDF、图片和出版社授权电子稿。

**验收目标**　保留原始页序、版次及缺失页提示。

## 拍照导入

批量图片按命令顺序从指定页开始导入。失败页保留原位，输出页号并返回非零状态，可用 `capture` 单独重试。

```text
python -m content.storypack.importers.photo_draft batch 私有草稿目录 1 第一页.jpg 第二页.jpg 第三页.png
```

安装本目录 `requirements.txt` 后，可将手机拍摄的 JPEG、PNG 导入本地私有草稿。以下命令从仓库根目录运行，目录须为新目录。

```text
python -m content.storypack.importers.photo_draft init 私有草稿目录 --book-id book1 --edition-id edition1 --authorization-reference permit1 --pages 3
python -m content.storypack.importers.photo_draft capture 私有草稿目录 1 第一页.jpg
python -m content.storypack.importers.photo_draft order 私有草稿目录 2 1 3
python -m content.storypack.importers.photo_draft status 私有草稿目录
```

页号标识采集页，`order` 调整阅读顺序。重复采集同页保留历史，最新版本作为当前页。状态列出缺页、重拍和不同页的相同图片。工具验证图像可解码及摘要，保留原始文件。原图可能含定位等元数据，请保存在受控目录。许可引用只作登记，公开发布仍需独立核验。当前工具接收拍摄后的文件，手机相机界面和透视校正尚未接入。
