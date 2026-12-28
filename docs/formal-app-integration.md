# 双端正式服务联调

## 准备

使用 PostgreSQL 创建隔离测试库，按文件名顺序执行 `software/server/db` 中的迁移。账号、任教关系、孩子监护关系、入班授权和经审核的公开书包须预先配置。教师发布只分配给拥有有效任务反馈授权的在班孩子。设备需完成配对并启用对应档案。

在项目根目录设置 `DATABASE_URL` 和 `PYTHONPATH`。Windows 可用以下方式启动服务，数据库连接信息由本机环境提供。

```powershell
$env:PYTHONPATH = (Get-Location).Path + ';' + (Join-Path (Get-Location) 'software/server')
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

检查 `/health/ready` 返回 ready。通过 HDC 将设备的 8000 端口反向映射到开发机 8000 端口，打开双端首页的「正式账号」，输入服务地址及对应账号。公网部署使用 HTTPS。

## 验证

家长登录后切换孩子，在绘本库创建今日家庭计划。教师登录后切换任教班级，选择公开绘本并确认发布。看板每 15 秒刷新，也可手动刷新。设备事件经 `/v1/events/batches` 上报，完整覆盖所选段并有效结束后更新任务完成状态。

自动化测试使用独立随机 schema，结束后删除该 schema。需要具备创建 schema 权限的隔离 PostgreSQL 数据库。

```powershell
$env:BESIDE_TEST_DATABASE_URL = '<隔离 PostgreSQL 连接串>'
$env:PYTHONPATH = (Get-Location).Path
python -B -m unittest discover -s tests -p test_app_dashboard_db.py -v
```

测试覆盖实际登录、角色隔离、家庭计划幂等、教师发布、模拟设备事件、阅读汇总、重复补传、部分覆盖和权限撤回。设备事件测试使用合成事件。实体鸿蒙手机与 K1 Mini 使用正式凭据的端到端测试需单独记录。
