# 资源目录

[所属模块](../README.md) · `catalog`

维护书目、版次、归属、可下载资源和授权范围。

**验收目标**　相同 ISBN 不能让两户私有书包互通。

[资源下载](asset_routes.py)从 BESIDE_ASSET_STORE 指定的可信目录读取已授权且摘要匹配的文件，支持单段续传。

[清单下载](manifest_routes.py)通过[鉴权服务](manifest_access.py)复核设备、档案、书包权限和有效期，并校验清单摘要。

[可信发布服务](publications.py)使用[正式清单验证器](../../../../content/storypack/validator/manifest.py)核验清单与资源，按摘要保存资产，事务登记不可变版次。调用方须先完成权利与内容人工审核，并传入审核引用及明确的公开或家庭范围。服务不提供公开发布入口。部署发布服务时需同时提供仓库中的清单验证器。
