# 内部故事问答样例

`pond-reading-game.json` 为同一原创故事配置三道无屏题。选项卡用 `one` 和 `two` 表示，实物 UID 须在设备单独登记。`reading_game.load_game()` 核对页段、证据和选项，`render_game()` 可用显式传入的合成器生成内部题干及反馈 WAV 和校验清单。内部校对与测试音频不构成儿童内容发布许可。

`pond-full-story.json` 是项目原创六页故事，包含逐段事实和原因问答、表达变体及原文引用。编辑核对文本与引用后标记 `internal-editorial`，供内部测试使用。它尚未配音，也未经过面向儿童的正式发布审核。

`reader_sample.load_internal_sample()` 校验页序、引用原句、答案和冲突问法。阅读时使用 `EvidenceIndex.retrieve_spoken()` 限制到当前及实际已读段。生产书包需走内容授权和审核发布流程，不能仅凭样例标记发布。
