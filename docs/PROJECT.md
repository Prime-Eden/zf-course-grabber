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
| 课程列表导出 | `local/exports/course_cache_2026-3.json` | 2026-09-14 导出，4 个板块、426 行，不含选退课操作流水 |
| 选课参考资料 | `local/references/` | 教务处说明 PDF 与选课说明文本（原 `work/xuanke_shuoming.txt`） |
| 工具依赖与历史资料 | `work/tongshi_catalog.txt`、`work/xk_api_reference.md`、`work/backup/` | 原目录本地留存 |
| 本地样本与记录 | `work/fixtures/`、`work/probe_xsxy/` | 可能含个人数据，不在 Git 与发布包内 |
| 历史发布包 | `generated/releases/2026-11-03/publish.zip` | 解压后为 `publish/`，空的 `course_grabber/static/` 目录未打包 |
| 代码知识图谱 | `generated/graphify-out/` | 历史分析结果，记录的旧路径可能已变化 |

`local/` 和 `generated/` 仅保存在原目录，Git 不同步。页面「导出缓存」通过浏览器下载，保存位置取决于浏览器设置。运行缓存仍在 `course_grabber/course_cache.json`，已选课程样本在 `work/fixtures/chosen_*.json`。

`work/make_publish.py` 的输出仍为根目录的 `publish/` 和 `publish.zip`，不会自动归档到 `generated/`。

## 命名

本目录的主题文档使用大写英文名。归档名由原文日期和小写英文主题组成，如 `2026-08-09-module-handoff.md`。工作区显示名与分支名的对应关系见工作区表。
