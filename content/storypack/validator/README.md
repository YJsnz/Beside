# 内容校验

[所属模块](../README.md) · `validator`

检查引用、版次、语种、音频边界和资源完整性。

**验收目标**　缺失音频或悬空证据导致校验失败。

## 清单校验

正式格式见[清单规范](../format.md)。在项目根目录运行 python content/storypack/validator/manifest.py --help 查看参数。校验文件时提供资源根目录，验证资源大小和 SHA-256。格式通过后仍需按当前授权和审核状态决定是否发布。