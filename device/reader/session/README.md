# 阅读会话

[所属模块](../README.md) · `session`

协调孩子、书、阅读来源、打断和恢复。

**验收目标**　换人后迟到的问答不能播放，旧断点归原档案。

## 刷书续读

ReadingResumeSession 按孩子、书目和版次查询 ProgressStore。存在断点时，调用 choose 选择 continue 或 start_over 后开始播放。继续使用保存的段落和偏移，从头开始定位首段。断点无效时可选择从头开始。会话关闭后停止操作，外部传入的存储由调用方关闭。