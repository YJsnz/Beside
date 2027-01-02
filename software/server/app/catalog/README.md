# 资源目录

[所属模块](../README.md) · `catalog`

维护书目、版次、归属、可下载资源和授权范围。

**验收目标**　相同 ISBN 不能让两户私有书包互通。

[资源下载](asset_routes.py)从 BESIDE_ASSET_STORE 指定的可信目录读取已授权且摘要匹配的文件，支持单段续传。

[清单下载](manifest_routes.py)通过[鉴权服务](manifest_access.py)复核设备、档案、书包权限和有效期，并校验清单摘要。

[可信发布服务](publications.py)使用[正式清单验证器](../../../../content/storypack/validator/manifest.py)核验清单与资源，按摘要保存资产，事务登记不可变版次。调用方须先完成权利与内容人工审核，并传入审核引用及明确的公开或家庭范围。服务不提供公开发布入口。部署发布服务时需同时提供仓库中的清单验证器。

[家庭书贴服务](book_tags.py)由家庭管理员核对原书和目标版次后确认，使用 UID 摘要和修订号避免重复或覆盖。设备通过授权快照按当前家庭和有效书包获取映射，书贴不会授予阅读权限。

## 家庭私有书包

家长端可选择已校对的 StoryPack ZIP，确认家庭使用权后上传至 `POST /v1/families/{family_id}/private-packs`。请求使用家长 Bearer 凭据、`application/zip` 和 `X-Private-Use-Confirmed: true`。清单的 `rights.scope` 须为 `family_private`。压缩包上限 16 MB，解压总量上限 64 MB，拒绝路径穿越、链接及重复文件名。

服务重新核对监护关系，为家庭生成独立书目和版次标识。相同账号重复导入相同内容返回原书包。家庭看板只返回当前监护关系下的私有书包，教师看板不返回家庭私有书包。使用权确认由家长作出，公开上架仍需独立审核。

## 公共上架审核

申请人通过 `POST /v1/app/{parent|teacher}/public-story-applications` 上传独立的 `public_library` 范围 StoryPack ZIP，使用 `X-Public-Submission-Confirmed: true` 确认申请。提交只保存待审清单和校验后的资源，不产生公开书包。申请人可通过同一路径追加申请编号查询状态。

运维在数据库 `story_content_reviewers` 为独立审核账号授权。审核员以教师会话访问 `GET /v1/content-review/public-applications`，按申请编号查看清单及 `/assets/{sha256}` 资源，再向 `/decision` 提交 `decision`、`reference`、`reason`、`rightsVerified`、`privacyVerified`。批准要求已核验权利和隐私，审核人不能是申请人。拒绝不会发布。申请内容及终审记录不可修改。私有书包不会自动转为公共版本，审核员仍须检查文本、音频与来源中的私人信息。待审和拒绝资源保留在受控资源存储中，需按部署的数据保留规则管理。

## 班级教学绘本

任课教师通过 `POST /v1/classes/{class_id}/story-applications` 上传 `class_teaching` 范围的 ZIP，使用 `X-Class-Submission-Confirmed: true` 确认。申请人可在同一路径追加申请编号查询状态。教师端可选择书包、确认提交并查询结果。

运维在 `story_class_reviewers` 按班级授权审核账号。审核人还须是该班现任教师，且不能审核自己的申请。通过 `GET /v1/classes/{class_id}/story-reviews` 查看待审列表，追加申请编号查看清单，追加 `/assets/{sha256}` 获取资源，向 `/decision` 提交与公共审核相同的核验字段。通过后生成班级范围书包，仅所属班级可发布或修订任务。设备须携带该班的有效任务分配编号读取，家庭计划和自由阅读不能引用该书包。审核记录不可修改。
