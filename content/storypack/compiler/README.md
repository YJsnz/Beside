# 内容编译

[所属模块](../README.md) · `compiler`

由复核稿件产出播放索引、问答分支与清单。

**验收目标**　每个可播段落均能定位对应资源。

## 英文测试包

`sample-en.json` 是原创三页英文测试稿，`resources/english/audio` 保存本机合成的英文朗读。仅供项目内部校验。可用 `python content/storypack/compiler/build_sample.py --script content/storypack/compiler/sample-en.json --resources content/storypack/compiler/resources/english --output build/storypack/english-test.zip` 编译。现有资源可直接重建包。需要重新生成音频时，在安装 Microsoft Zira Desktop 的 Windows 环境运行 `generate_english_sample.ps1 -OutputDirectory <新目录>`。新生成的音频可能随系统版本变化，需重新校验和审核用途。
