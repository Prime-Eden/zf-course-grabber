# zf-course-grabber

源码版的目录索引、工作区分工与交接记录见 `docs/PROJECT.md`。发布包不含内部文档。

基于正方教务系统的本地选课辅助工具。Flask 提供本地界面，通过 HTTPS 直连教务系统，支持轮询余量与自动提交。

> 仅供学习研究使用，请遵守所在学校教务管理规定。使用本工具产生的任何后果由使用者自行承担。

## 功能

- **离线挑课**：双击 `离线挑课.bat`，或运行 `python run.py --offline`。已经启动时可直接打开 [离线页](http://127.0.0.1:5000/?offline=1)。页面只读本机 `local/exports/preselect_catalog.json`，也可手选目录文件。候选保存在当前浏览器，多个登录账号共用，可导出或清空。离线挑课不会登录教务、启动监控或提交选课。
- **教务直连**：`POST /api/login` 根据登录页的 `mmsfjm` 决定密码提交方式。值为 `0` 时仅在校验证书的 HTTPS 连接上提交原值，其他情况使用 RSA。
- **会话恢复**：`POST /api/login/restore` 只接受教务直连会话，并校验选课入口。
- **会话保持**：登录成功后保存 session cookie，心跳保活
- **课程搜索**：本地按课程名、课号和课程组筛选。展开课程才查询班级。旧版筛选条件生成的缓存仍可导出，不再默认用作完整列表。
- **监控任务**：支持指定班、按优先级勾选备选班、任意班。遇到教务拒绝或验证提示会停止，已发送但结果未知的请求不会自动重提。
- **手动选课 / 退选**：直接对目标课程操作
- **已选课程**：同步教务已选列表，支持一键退选
- **课程缓存导入 / 导出**：选课开放前离线预勾选期望课程（`/api/cache/export` / `/api/cache/import`）
- **考试查询 / 成绩查询**：本地 Web 展示
- **失败原因分类**：失败不再一律显示「session 已过期」，按 `session / throttle / network / not_open` 分类提示
- **课表查询 / 课表 ICS 导出**：⚠️ **已停用**。官网课表接口本身「有时开有时不开」（实测确认），现返回结构化 `not_implemented` 错误，请改用教务网站查看课表。

## 选课链路的关键约束

这一节记录的是实测踩出来的硬约束，改动选课相关代码前务必先读：

| 约束 | 说明 |
|---|---|
| `gnmkdm=N253512` **必带** | 所有选课族端点都必须带该功能模块码。缺了教务不回参数错误，而是回**误导性**的 `{"msg":"无操作权限！"}`，极难排查。 |
| `xkkz_id` **必传** | 教务靠它定位「哪个板块的选课轮次」。缺它时回 `{"msg":"不在选课时间内！"}`，文案完全误导。来源是该课程**所属板块 tab**，不是 `firstXkkzId`。 |
| `kklxdm` 与 `xkkz_id` **必须同板块** | 两者混搭会**退化为空响应**（不是报错）。 |
| 空 `{}` 响应 = **失败** | 表示校验通过但未处理，必须当失败处理，不能静默吞掉。 |
| `rwlx` / `xklc` 轮次码 | **唯一来源**是 `XK_HEAD` 补头响应；`XK_INDEX` 页面里根本不存在。拿不到时必须显式暴露，**不得静默回落硬编码**。 |
| payload 白名单 | 全量 134 字段会被拒（返回 HTML 错误页）。列表请求须按 `XK_PART_FIELDS` / `XK_CLASS_FIELDS` 精简。 |
| 教务限流 | 按平台实际提示和冷却时间处理。前端切换页签提示与接口限流分别记录。 |
| 退课返回纯文本 | 返回 `"1"`（带引号的字符串）表示成功，**不是 JSON**。 |
| 教务不返回真实总数 | `totalResult` / `pageTotal` 恒为 0，分页与总数统计**全部在本地实现**。 |

## 技术栈

- Python 3.10+
- Flask
- requests
- Playwright 和 Microsoft Edge（查班与选课）

## 安装

```bash
git clone https://github.com/<你的用户名>/zf-course-grabber.git
cd zf-course-grabber
pip install -r requirements.txt
```

## 使用

```bash
python run.py
```

或 Windows 下直接双击 `抢课工具.bat`。启动后：

1. 浏览器打开 `http://127.0.0.1:5000`
2. 输入学号和教务密码，点击「登录」
3. 登录后打开「离线挑课」→「核对候选并选班」。按当前学期的课程 ID、板块、课名匹配，未匹配的课程单独列出。
4. 点「按班号加入计划」可直接按列表班号规划，或点「选班并加入抢课」查看实时详情。选择单班、按顺序勾选备选，或明确选择不限班。加入后不会自动启动。
5. 核对学期、目标阶段和任务，再手动启动。实时查班和选课会打开独立的 Edge 窗口，复用本次登录。保留窗口和课程页签，遇到验证或拒绝时回到官网处理。提交结果未知时先核对已选列表。

## 会话文件（session.json）

登录成功后，工具会把 Cookie **落盘**到 `course_grabber/session.json`，这是**正式机制**而非临时产物：

```json
{
  "base_url": "https://ijw.hzcu.edu.cn",
  "username": "32502018",
  "cookies": [...],
  "saved_at": 1757577000.0
}
```

**用途与行为**

| 项 | 说明 |
|---|---|
| 写入时机 | 每次登录成功后（`JW_Session._save_session`） |
| 删除时机 | 调用登出（`logout()`）时删除 |
| 写入内容 | 仅保存教务域和学校主域的会话 cookie |
| 为什么过滤 | 实测 `sess.cookies` 里混着 16 个 Bing / MSN 的无关 cookie（`_EDGE_V` / `MUID` / `SRCHUID` 等），落盘既污染文件、又让排查时看不清真正的登录凭据 |
| 依赖方 | 心跳保活（`_heartbeat_loop`）读取其中的 cookie 维持会话；`/api/login/restore` 按其中 `base_url` 恢复会话 |
| 是否含密码 | **否**。助手不保存密码，登录表单通过 HTTPS 提交 |
| 多账号 | 可通过构造 `JW_Session(session_file=...)` 指定其他路径（如 `session_{学号}.json`） |

> ⚠️ 注意：教务 session 寿命较短（实测 <9 天），**选课开放日前建议重新登录一次**，避免带着已失效的 session 进入抢课。工具已把这一状态通过 `/api/health` 的 `error_kind=session` 暴露给前端。

## 已知限制

- 若教务提示账号或密码错误，请先到教务官网核对账号并完成所需验证。不要连续重试，以免触发锁定。
- **课表接口间歇性不可用**：官网课表功能时开时关，本工具已停用该入口。

## 项目结构

```
.
├── run.py                  # 入口：启动 Flask
├── requirements.txt        # Python 依赖
├── 抢课工具.bat             # Windows 一键启动
├── course_grabber/
│   ├── app.py              # Flask API 路由层
│   ├── auth.py             # 教务直连登录 / 会话 / 心跳 / 考试 / 成绩
│   ├── browser_selection.py # 官网查班与选课
│   ├── courses.py          # 课程搜索 / 余量监控 / 选课 / 退课 / 限流闸门
│   ├── course_catalog.py   # 课程与教学班解析、筛选、分组
│   ├── course_cache.py     # 课程列表磁盘缓存（导入 / 导出）
│   ├── ics_gen.py          # 课表 ICS 生成（当前未启用）
│   ├── course_groups.json  # 课程组静态数据（「全部课程组」本地过滤用）
│   ├── session.json        # 登录后落盘的 Cookie（运行时生成，见「会话文件」一节）
│   ├── static/             # 静态资源
│   └── templates/
│       └── index.html      # Web 界面（单文件，内嵌 JS/CSS）
├── tests/                  # 单元测试（unittest）
├── docs/                   # 项目文档与历史归档
├── work/                   # 探针、备份与参考文档（非生产代码，不入库）
├── local/                  # 本机留存的课程导出与参考资料（不入库）
├── generated/              # 本机归档的发布包与知识图谱（不入库）
└── publish/                # 打包时生成，同时生成 publish.zip（不入库）
```

## 测试

```bash
python -m unittest discover -s tests
```

覆盖指定教学班、`gnmkdm` 补码、`kklxdm` 板块配对、退课返回值判定、限流闸门和失败分类。

## 隐私说明

- session cookie 仅保存在本地 `course_grabber/session.json`，已加入 `.gitignore`
- 助手不保存密码，按教务登录页指定的方式通过 HTTPS 提交
- 项目不包含任何遥测 / 统计 / 外部上报逻辑

## 变更记录

### 2026-09-14 ~ 09-15 · 选课期实战迭代

**选课期实战增强**：

| 项 | 说明 |
|---|---|
| 两阶段搜索 | 先出课程列表（不补余量），异步补余量后局部重渲染，搜索秒出 |
| 全量分页本地切片 | `page_size=0` 一次取全，翻页零请求；页面缓存让翻回也零请求 |
| 课程组本地过滤 | `course_groups.json`（194 门 / 4 组，由培养方案 PDF 解析生成），「全部课程组」下拉零请求 |
| 课程列表磁盘缓存 | 选课开放前离线预勾选，支持导出 / 导入 |
| 失败原因分类 | `error_kind ∈ {session, throttle, network, not_open}`，前端按类提示，不再一律显示「session 已过期」 |
| 限流闸门 `xk_gate()` | 并发 2 / 间隔 ≥0.30s，重试 ≥2.5s，防教务限流 |

### 2026-09-11 · 选课链路六个致命缺陷修复（选课期实测）

选课期开放后做实机验证，发现并修复了 6 个会导致**选课 / 退课 100% 失败**且**报错信息完全误导**的缺陷：

| # | 缺陷 | 影响 | 修复 |
|---|---|---|---|
| B1 | `XK_SELECT` 缺 `gnmkdm` | 选课恒失败，报「无操作权限！」（误导为权限问题，实为 URL 缺参数） | 新增 `_xk_url()` 统一补码 |
| B2 | `XK_DROP` 缺 `gnmkdm` | 退课 100% 失败 | 同上 |
| B4 | `_context_fields` 的 `kklxdm` 固定回落板块 `01` | 非 01 板块的课程查不到班级列表 | 新增 `kklxdm` 参数 + `_category_code()` 反查 |
| B8 | `drop_course` 硬编码回落 `kklxdm='10'` | 非通识课退课失败 | 改为按课程反查板块 |
| B9 | 退课成功判定不认 `'"1"'`（带引号） | 退课**成功却报失败** | 判定前 `strip('"')` |
| B10 | `_check_course` 把「无操作权限」当作「非选课期」 | 给出错误结论，误导排查方向 | 修正语义映射 |

**验证方式**（全部通过）：

- 单元测试全绿
- 只读端到端：`work/http_e2e.py`
- **真实写操作往返**：`work/verify_select_roundtrip.py` —— 真选一门课（`{"flag":"1"}`，已选 16→17 门），再退掉（17→16 门），**完全复原**

### 2026-09-11 · 项目瘦身与清理

- `course_grabber/edge_profile/`（110M / 710 文件，Playwright 遗留）已移除
- 多个 `__pycache__/` 已删
- `work/` 下 10 个失效探针脚本已移除，仅保留可跑的验证脚本
- 项目体积：**113M → 2.3M**

## 致谢

- 参考 [vancehuds/VanceCoursePro](https://github.com/vancehuds/VanceCoursePro) 的 API 交互思路（MIT License）

## License

[MIT](LICENSE)
