# 开发机模拟器

[运行程序](../reader/README.md) · [联调场景](../../tests/README.md)

模拟器只替换外部输入，复用 reader 的会话、书包、计划、存储和同步。旧版模拟程序仅作测试用例参考。

- 可控输入包括虚拟儿童卡、书贴、五键、指定语音识别文本、识页结果、时钟和网络状态。
- 支持重放同一事件、延迟答复、掉线、断电重启及恢复同步。每次运行使用隔离的测试档案和临时存储。
- 可观察当前孩子、会话来源、段落、播放动作、待传队列与服务端确认。以[样书](../../lab/storypack/boat/story.json)作为首批固定输入。

模拟结果只验证软件行为。收音、响应时延、灯光、功耗、相机定位准确率及长期运行需单独做真机测试。

## 五键模拟

device.simulator.buttons.ButtonSimulator 提供 press、release 和 advance，时间单位为毫秒。默认消抖 30ms，长按阈值 600ms，可在构造时配置。稳定松开后产生一次 short 或 long 事件。阈值为模拟默认值，实体按键仍需真机调试。

## 页段识别重放

运行 python -m device.simulator.replay input.json 输出页段动作的 JSON 列表。输入可以是事件数组，或包含 events 数组和可选 initial 初始状态的对象。事件使用 type 字段，select 需提供 book_id，recognize 需提供 book_id、page_id、confident，可选 segment_id。相同页段不会重复输出动作，低置信和其他书的结果会被忽略。每次重放创建独立会话。

## 网络模拟

device.simulator.network.Simulator 使用内存待发队列和模拟接收端。可切换在线状态、注入发送失败或丢失确认。事件仅在收到匹配的确认后移出队列。此模拟不提供重启持久化，SQLite 同事务保存由 SYNC-01 验收。
