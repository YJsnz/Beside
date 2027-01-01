# 视觉资源

[所属模块](../../../../README.md) · `design`

沿用旧版风格，维护统一配色、字号、插画与动效。

**验收目标**　两款应用均可独立引用资源，无需旧工程。

`Design.ets` 和 `CharacterFrame.ets` 是共享视觉源码。运行 `python software/shared/sync_design.py` 将其复制到两款独立工程，提交时运行 `python software/shared/sync_design.py --check` 核对。角色图片由各应用本地资源提供，应用包装组件选择图片。两端构建无需访问旧工程。

配色参考旧版设计令牌，保留绿色主操作、明亮底色与暖色卡片。当前深绿按钮色沿用已投入使用的应用配色。角色入场动效与尺寸由共享组件维护。
