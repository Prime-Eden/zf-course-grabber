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
| 选课接口历史样本 | `local/samples/selection/` | 原 `work/fixtures/xk_*.json`，含 5 份核对结果及 2 份页面相关样本 |
| 学业查询诊断输出 | `local/diagnostics/probe_xsxy/` | 原 `work/probe_xsxy/` 的 7 份输出，可能含身份或会话信息 |
| 旧发布目录 | `generated/releases/2026-09-11/` | `publish/` 和 `publish_v2/` 分别来自 `work/backup/20260911_publish` 和 `20260911_publish_v2` |
| 历史发布包 | `generated/releases/2026-11-03/publish.zip` | 解压后为 `publish/`，空的 `course_grabber/static/` 目录未打包 |
| 代码知识图谱 | `generated/graphify-out/` | 历史分析结果，记录的旧路径可能已变化 |

`local/` 和 `generated/` 仅保存在原目录，Git 不同步。页面「导出缓存」通过浏览器下载，保存位置取决于浏览器设置。运行缓存仍在 `course_grabber/course_cache.json`，已选课程样本在 `work/fixtures/chosen_*.json`。

`work/make_publish.py` 的输出仍为根目录的 `publish/` 和 `publish.zip`，不会自动归档到 `generated/`。

## 本地工具与依赖

`work/` 仅在原目录留存。表中路径均相对于该目录，按用途分组。

| 用途 | 文件与目录 |
| --- | --- |
| 课程分组 | `extract_pdf_text.py`、`tongshi_catalog.txt`、`parse_course_groups.py` |
| 课表离线验证 | `_verify_xkminitable.js` 读取 `fixtures/chosen_2026_3.json`，同目录另有 `chosen_2025_12.json` |
| 课程列表与缓存 | `probe_board_blocks.py`、`warm_course_cache.py`、`verify_cache_live.py`、`verify_local_filter.py` |
| 登录与会话 | `ck9_login_probe.py`、`diag_login_*.py`、`import_browser_cookies.py`、`verify_direct_login.py`、`webvpn_cas_probe.py` |
| 联机验证 | `http_e2e.py`、`verify_select_roundtrip.py`。后者会实际提交选课请求 |
| 学业查询 | `probe_xsxy/` 内保留脚本，新输出仍写入该目录 |
| 接口参考 | `xk_api_reference.md`、`js/` |
| 发布与历史备份 | `make_publish.py`、`backup/`。部分旧备份含登录状态 |

## 命名

本目录的主题文档使用大写英文名。归档名由原文日期和小写英文主题组成，如 `2026-08-09-module-handoff.md`。工作区显示名与分支名的对应关系见工作区表。
