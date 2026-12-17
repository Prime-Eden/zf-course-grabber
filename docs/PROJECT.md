# 选课助手 · Course Grabber

面向正方教务系统的本地选课工具。仓库名为 `zf-course-grabber`，运行入口为 [run.py](../run.py)。

| 主题 | 记录范围 |
| --- | --- |
| [工作区](WORKSPACES.md) | 分工、父子关系与 Git 分支 |
| [工作留痕](STATUS.md) | 代码基线、验证范围与日期 |
| [关键决策](DECISIONS.md) | 已确认的选择及其适用范围 |
| [选课规则](RULES.md) | 分学期的通知内容和来源 |
| [程序结构](ARCHITECTURE.md) | 文件职责与数据来源 |
| [本地接口](API.md) | Flask 路由与请求方法 |
| [历史归档](archive/) | 2026 年 8–9 月的交接、排查与参考分析，保留当时原文 |

## 文件位置

| 用途 | 路径 | 保存方式 |
| --- | --- | --- |
| 程序与测试 | `course_grabber/`、`tests/` | 源码由 Git 管理，登录状态与运行缓存仅保存在本机 |
| 说明与许可 | [README.md](../README.md)、[LICENSE](../LICENSE) | 根目录为源文件，打包时复制到 `publish/` |
| 选课参考资料 | `work/references/选课说明.txt`（原 `work/xuanke_shuoming.txt`） | 原目录本地资料，未纳入 Git |
| 工具依赖与历史资料 | `work/tongshi_catalog.txt`、`work/xk_api_reference.md`、`work/backup/` | 原目录本地留存 |
| 本地样本与记录 | `work/fixtures/`、`work/probe_xsxy/` | 可能含个人数据，不在 Git 与发布包内 |
| 发布与分析产物 | `publish/`、`publish.zip`、`graphify-out/` | 本地生成，发布脚本为 `work/make_publish.py` |

## 命名

本目录的主题文档使用大写英文名。归档名由原文日期和小写英文主题组成，如 `2026-08-09-module-handoff.md`。工作区显示名与分支名的对应关系见工作区表。
