# 模块交接：课表 / 成绩 / 考试 / ICS

日期：2026-08-09
范围：仅交接记录，未做代码改动，不碰 `publish/`。

## 1. 状态总览

| 模块 | 后端 | 前端 | 状态 |
|------|------|------|------|
| 课表查询 | `auth.py -> get_schedule(xnm='2026', xqm='3')` | `/api/schedule` POST | ✅ 可用，实测通过（粗糙） |
| 成绩查询 | `auth.py -> get_scores(xnm='2025', xqm='12')` | `/api/scores` POST + `loadScores()` | ⚠️ 后端已实现，前端渲染未验证 |
| 考试查询 | `auth.py -> get_exams(xnm='2025', xqm='16')` | `/api/exams` POST + `loadExams()` | ⚠️ 后端已实现，前端渲染未验证 |
| ICS 导出 | `app.py -> /api/schedule-ics` POST + `ics_gen.schedule_to_events(rows)` | 前端导出按钮 | ✅ 实时生成，实测 16 条事件 |

## 2. 关键实现细节

### 课表

- Playwright headless 打开 `/kbcx/xskbcx_cxXskbcxIndex.html?gnmkdm=N2151&layout=default`
- `#xnm` / `#xqm` 是 Chosen 隐藏下拉，必须 `force=True` 后执行页面 JS `cxKbContent(paramMap(), xszd)`，普通 change 事件不触发
- 解析首个 `<table>`：标题/表头/13 节次/实践课，共 15 行
- 隐私脱敏：标题姓名 -> `***`、学号 -> `****`
- 缓存：用户名+xnm+xqm，内存 10 分钟；命中 0s，首次约 10s；登出清空、重启丢失
- 纯 requests 不可行：`/kbcx/xskbcx_cxXsShcPdf.html?doType=table` 依赖页面 JS 动态加载 `xsxx` 学生信息

### 成绩

```text
POST /cjcx/cjcx_cxDgXscj.html?doType=query
data: xnm, xqm, gnmkdm=N305005, page=1, rows=100
返回: resp.json()['items']（异常静默返回 []）
```

### 考试

```text
POST /kwgl/kscx_cxXsksxxIndex.html?doType=query
data: xnm, xqm, zd_fzdm=N358105-xs, gnmkdm=N358105, page=1, rows=50
返回: resp.json()['items']（异常静默返回 []）
```

### ICS

- 调 `get_schedule()` 实时生成，不再读硬编码文件
- 返回 `[{name, day, period, weeks[], weeks_str, location, teacher}]`
- 按 `(x-x节)` 切分课程块；名称剥离 必修/限选/考查 前缀；周次展开
- 限制：含特殊符号/多教学班合并的课程名可能解析不完整，需抽样验证

## 3. 其他模块快照

| 模块 | 状态 |
|------|------|
| 多账号 | ✅ `session_{学号}.json` 独立，run.py 菜单切换 |
| 心跳保活 | ✅ `start_heartbeat(120s)` ping `index_initMenu`，登出停止 |
| 导航 | ✅ 首页/课表/成绩/考试 tab 已建 |
| 会话加载 | ✅ `/api/session/load` + check_valid |

## 4. 下一步

1. 验证成绩/考试前端：确认 `loadScores/loadExams` 实际拉取并渲染；补参数校验和错误提示
2. 成绩/考试默认学期核对（当前 2025/12、2025/16），建议复用课表的学年学期选择
3. ICS 解析健壮性：抽样对比真实课表与 ICS 事件，修正特殊格式
4. 课表缓存持久化：按账号分文件落盘（非必须）
5. 回归基线：沿用 `verify_scores.py` 全绿输出后再宣称完成

## 5. 项目规范适用的 Skill

| Skill | 用途 |
|-------|------|
| `karpathy-guidelines` | 主规范：先想后写、最小改动、目标驱动、surface conflicts、测试验证意图、match codebase conventions、fail loud |
| `codebase-design` | 模块边界/接口设计，避免把跨模块逻辑塞进单函数 |
| `domain-modeling` | 统一教务领域术语（gnmkdm、xnm/xqm、do_jxb_id 等），避免同一概念多种叫法 |
| `diagnosing-bugs` | 成绩/考试/ICS 解析类问题的排查循环 |
| `code-review` | 改动后的 review 立场：按 severity 列问题、给文件/行引用 |
| `tdd` | 行为变更先补测试/回归脚本 |

前端 UI 类任务另可参考 `design-taste-frontend` / `emil-design-eng` / `apple-design`，本项目以实用工具界面为主，不引入重设计。

## 6. 本对话/后续交接的限制

- 不输出可见 thinking 块；中文、简洁、直接给结论
- 最小改动、控制 token；优先关键词定位，不做大面积文件扫描
- 不碰 `publish/`
- 涉及真实数据必须先实测并标注"已验证/未验证"
- 会话过期需用户重新登录，不要自行猜测新会话
- 不把密码/学号/会话文件内容落盘进代码或日志
- 改 Flask 后端后需重启 5000 服务并 POST `/api/session/load`；改前端 JS 后 `node --check`
