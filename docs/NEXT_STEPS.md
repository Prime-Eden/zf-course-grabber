# 全链路缺陷清单与倒计时操作指南

> 更新：**2026-09-11 选课开放日版**｜原则：**稳定性优先，无明显收益的优化不强行做**
> 判据：源码审计 + 官网实测 + 学长 2026/1 选课期真实数据 + 两个参考项目交叉验证
> 基准时间：**2026-09-11 13:35**，选课第三阶段已于 14:00 开放

---

## 〇、2026-09-11 选课开放日实测结论（最新）

### 用户报告的三条状态 —— 逐条验证结果

| 报告 | 判定 | 实测证据 |
|---|---|---|
| ① **仅 VPN 登录可用** | ✅ **成立** | 直连 302 跳回 `/xtgl/login_slogin.html`（20,103 B 登录壳）；WebVPN 停在 `/xtgl/index_initMenu.html`（68,884 B 真实菜单页，无重定向） |
| ② **滑块验证码已取消** | ✅ **成立** | 选课页 `captcha` 仅命中样式类 `.captcha_modal{width:380px...}`，无滑块脚本/图片元素 |
| ③ **当前禁选** | ⚠️ **部分成立** | 页面层**未禁选**：`iskxk=1`、板块 tab 解析出 **6 个**；禁选体现为**提交环节**返回「不在选课时间内」 |

**结论：查询链路完全可用，提交链路等教务放开。**

### 今天修复的 2 个真实缺陷

| # | 缺陷 | 后果 | 修复 |
|---|---|---|---|
| **1** | `check_valid()` 用裸 `except: return False`，把**任何**异常（网络超时 / json 损坏 / CookieJar 报错）都伪装成「session 失效」 | 当天直连 session 确实失效、**WebVPN session 实际完全可用，但两者都返回 False**。在「仅 VPN 可登录」环境下会让可用 session 被误判 → 登录链路整体失败 | 改为可区分四类原因（文件不存在 / 读取失败 / 网络失败 / 重定向回登录页），`detail=True` 返回 `(ok, reason)`；`detail=False` 仍返回纯 bool |
| **2** | `run.py` 的 session 选择**只按 mtime 取最新文件**，不验证可用性 | 一旦直连 `session.json` 被更新（如手动导出 cookie），就会选到失效的那个 | 新增 `pick_session()`：**WebVPN 优先 + 逐个实测 `check_valid(detail=True)`**，返回第一个可用的并打印跳过原因 |

实测输出：
```
session.json           ok=False reason='被重定向到登录页: http://ijw.hzcu.edu.cn/xtgl/login_slogin.html'
session_webvpn.json    ok=True  reason=''
check_valid() -> False 类型: bool            # 向后兼容 OK
[session] 选用 session_webvpn.json (http://ijw-hzcu-edu-cn.webvpn1.hzcu.edu.cn:8118)
```

**回归**：14/14 单元测试通过。

### 当前板块（6 个，教务已重配）

```
01 主修课程             5AFCF45F51C3FF34E063BDB73D0A5E69
03 特色班课程(创新实验)  5AFCF45F51E9FF34E063BDB73D0A5E69
06 板块课(大学英语4级)    5AFC258D8ECFEBFCE063BDB73D0A3E7C
10 通识选修课           5AFC258D8EF3EBFCE063BDB73D0A3E7C
05 体育分项             5AFC258D8F25EBFCE063BDB73D0A3E7C
09 特殊课程             5AFC258D8F4BEBFCE063BDB73D0A3E7C
```

### 提交链路的静态核查结论（未联网，零风险）

| 核查项 | 结果 |
|---|---|
| 提交 payload 字段数 | **17 个**，与两个**已实测通过**的列表请求（课程列表 17 / 班级列表 17）**完全一致**；教务的字段敏感阈值在 139 处才触发 → **字段超限风险：低** |
| 「不发 `xkkz_id`」与班级列表不一致 | `_fetch_class_list` **发** `xkkz_id`（实测成功返回 14 个班），`_submit_select` **不发** → **三项未验证里最可疑的一处** |
| 与参考实现的差异 | 参考实现提交仅 **8** 字段（`rwlx/rlkz/rlzlkz/sxbj/xxkbj/cxbj/xkkz_id/xklc` 是注释状态）；本项目发 17 字段。**本项目的 `rwlx/xklc` 处理更谨慎**（页面值优先 + 兜底默认），属改进 |
| 提交端点 | `_select_url` = `XK_SELECT_CANDIDATES[0]`（无 jk 版），与参考实现 `zfn_api` 一致 |

**关键发现（可用于修复 `xkkz_id` 缺失）**：选课首页 hidden 里 `xkkz_id` 是**空串**，但页面提供了
**`firstXkkzId`**（值 `5AFCF45F51C3FF34E063BDB73D0A5E69`，正是主修课程板块的真实 `xkkz_id`），
另有 `firstKklxdm='01'`、`firstNjdmId='2025'`、`firstZyhId='0212'` 可交叉验证。
→ **补 `xkkz_id` 是可行的，来源即 `firstXkkzId`**，无需新增网络请求。

### 踩坑记录（避免回退）

1. **`check_valid()` 读 `self.session_file`（构造参数）**。探针若用 `JW_Session(base_url=x)` 而不传
   `session_file`，`os.path.exists(None)` 抛异常被裸 except 吞掉，**对任何 session 恒返回 False**。
   必须 `JW_Session(base_url=x, session_file=path)`。
2. **选课首页必须带 `?gnmkdm=N253512`**，缺参数教务直接返回 **500**（极易被误判为「禁选」）。
3. **`JW_Session` 签名**是 `(base_url=BASE_URL, session_file=None)`；`load_session` 是**实例方法**、
   非模块级函数；模块级无 `load_session` 导出。
4. **项目实际用系统 Python 3.10**（`__pycache__` 为 cpython-310），托管 Python 3.13 缺 flask/playwright。
   项目**不依赖 bs4**。
5. `session.json` 混入了 **Bing/MSN 的 cookie**（`_EDGE_V`/`MUID`/`MUIDB`/`_U`/`lt`/`elt`…），
   教务侧只有 `route` + `JSESSIONID`。18 个 cookie 中 16 个是浏览器噪声，应为手动导出整个
   Edge 配置文件 cookie 所致。

### publish/ 同步（已完成）

`publish/` 此前是**严重落后的快照**（`courses.py` 落后 12KB，缺 9/6 学期修复 + 9/10 四个必挂 bug 修复），
用其发布跑的是必然失败的版本。已备份至 `work/backup/20260911_publish/` 后同步，7/7 文件与主目录一致，
`publish/` 内可正常 import（`check_valid(detail=False)`、`pick_session` 签名均正确），保留其 LICENSE/README。

---

## 一、当前状态总览

| 模块 | 状态 |
|---|---|
| **选课链路** | ✅ 已修复 10 项 + **今天新增 2 项必现失败点修复**（见下），**待选课期复核** |
| 成绩 / 考试 | ✅ 已用真实会话验证键名，修 `khfsmc`、考试学期码 `16→12` |
| 登录 / 会话 | ❌ **两个会话均已失效**，需重新登录 |
| 课表 | ⚠️ **教务侧当前未开放**（页面返回空壳，无学年/学期选择器）——非代码问题 |
| 项目体积 | ✅ 910 → 600 文件（-34%） |

### 🔧 今天（9/6）新修的 2 个必现失败点

| # | 问题 | 后果 | 修复 |
|---|---|---|---|
| **1** | `SELECT_DEFAULTS` 里 `rwlx=2 / xklc=1` **硬编码**，且 `**SELECT_DEFAULTS` 在 `_submit_select` 数据字典**最后展开**，会覆盖一切 | `xklc` 是选课轮次，第三阶段大概率不是 `1` → **提交全部打空，且不报错**（最危险的一类 bug） | 改为以页面 hidden 值为准，取不到再退回默认 `courses.py:836-837` |
| **2** | 选课学期默认值 `2025/12`（= 2025-2026-2，**上学期**），而本阶段目标是 2026-2027-1 | 提交/查询全部落到上个学期 | 统一改为 `2026/3`，共 6 处：`self.xnm/xqm`、`get_selected_courses`、`_submit_select`、`drop_course`、`GrabTask` dataclass、`add_course` 兜底 |

> **为什么之前没发现**：`_context_fields()` 早就正确地做了"页面值优先"，但它**只用于查询**（班级列表、课程搜索），提交路径 `_submit_select` 完全没走它——注释里"会用页面值覆盖"的说法在提交路径上并不成立。
>
> **保留 `2025/12` 的地方**：`get_scores` / `get_exams` —— 那是查**刚结束学期**的成绩与考试，有实测依据（`xqm=16` 恒返回 0 条），不改。

**回归**：14/14 单元测试通过（顺带把写死年份的断言改成动态快照，下次换学期不会再挂）。

---

## 二、全链路缺陷清单（按处置建议分级）

### 🔴 必做 — 影响功能正确性或抢课稳定性

| # | 缺陷 | 位置 | 何时处理 |
|---|---|---|---|
| 1 | ~~会话已失效~~ → **已解决**：WebVPN session 有效（9/11 13:22），直连失效由 `pick_session()` 自动规避。注意会话寿命 **< 9 天** | `session*.json` | 选课期内留意续期 |
| 2 | ~~WebVPN 会话优先会导致延迟~~ → **结论反转**：学校现已**只开放 WebVPN 登录**，直连 302 跳登录页。VPN 优先是**正确的**，不再是隐患 | `app.py` api_session_load | 无需处理 |
| 3 | **选课提交链路待真实提交验证**：① 是否需补 `xkkz_id`（来源已找到：`firstXkkzId`）② 提交端点点 no-jk vs jk ③ `_submit_select` 是否需改走 `_context_fields` | `courses.py:866` | **禁选解除后立即** |
| 4 | **成绩/考试静默吞异常**：`except: return []`，会话过期与网络故障都显示"无数据" | `auth.py:373,389` | 选课期后 |
| 5 | **ICS 特殊课程名解析不完整**：需抽样比对真实课表 | `ics_gen.py` | 课表功能开放后 |
| 6 | **演练提交工具**：默认 dry-run、需显式课程 ID 白名单、三种失败模式映射预设修复（字段超限→裁剪；参数错误→补 `xkkz_id`；404→切 jk 变体） | `work/` | 禁选解除前完成 |

### 🟡 建议做 — 有明确收益

| # | 缺陷 | 位置 |
|---|---|---|
| 7 | `sess.verify = False` 全局关闭 TLS 校验（硬编码，建议可配） | `auth.py:25` |
| 8 | 心跳停止延迟：`stop_heartbeat()` 后线程仍 `sleep(120)`，退出最多延迟 120s | `auth.py:134` |
| 9 | ~~`publish/` 不同步~~ → **已解决**（9/11 备份后同步，7/7 文件一致）。后续改主目录后记得重同步 | `publish/` |
| 10 | 课表缓存仅内存 10 分钟，进程重启即失 | `auth.py:32` |
| 11 | 测试覆盖不足：成绩/考试/ICS 无解析测试 | `tests/` |
| 12 | `session.json` 混入 16 个 Bing/MSN 无关 cookie，建议导出时按域名过滤 | `session.json` |

### ⚪ 可忽略 — 收益不明显，不必死扣

| 项 | 理由 |
|---|---|
| 备注字段 `bz` 恒空 | 本校两接口均无此字段，无害 |
| 前端 3s 轮询 | 后端已加限流闸门，压力可控 |
| `login_by_requests` 启发式判成功 | 有 Playwright 兜底 |
| `addTask` 学期跨 tab 混取 | 前端总是传值，默认值极少生效（且兜底已改为跟随当前学期） |
| 滑块 `_is_slider_verified` 死变量 | **你要求本阶段不动该模块** |
| 首页 tab 占位 | 已知并主动搁置 |

---

## 三、倒计时操作指南（9/6 → 9/11 14:00）

### 🗓️ 9/6（今天）— 重建会话

代码侧 2 个必现失败点**已修复**，剩下要你操作：

```bash
# 启动（会自动打开浏览器）
python run.py
```

1. 在页面上**登录一次**（学号 + 密码，必要时过滑块）
2. 登录成功后确认页面不报错即可
3. 顺手看一眼课表 tab —— 若教务已开放，就把之前那个"不美观"的样式问题一起报给我

> 登录后会话大概能撑到 9/14 前后，但**不能赌**——见 9/10。

### 🗓️ 9/7 – 9/9 — 拿真实结论

```bash
python work/verify_xk_api.py
```

- 此时大概率仍是 `not_open`（第三阶段 9/11 才开），但可确认**链路无异常、无报错**
- **重点看输出里的 `rwlx` / `xklc` 真实值**，和今天修复后的逻辑比对
- 输出会存到 `work/fixtures/xk_api_verify_<时间戳>.json`，是后续判据

同时做 **UI 演练**：搜索 → 加入抢课 → 开始监控 → 停止（非选课期教务会拒绝，不会真提交）。

### 🗓️ 9/10（开抢前一天）— 必须重做，别偷懒

> ⚠️ **会话寿命 < 9 天**。9/6 登录的会话，到 9/11 已经是第 5 天——理论能撑住，但一旦失效，开抢瞬间才发现就全完了。

1. **重新登录一次**（优先**校内网直连**，别走 WebVPN —— 代理多一跳延迟，抢课吃亏）
2. 确认直连生效：
   ```bash
   python -c "import json;print(json.load(open('course_grabber/session_webvpn.json'))['base_url'])"
   ```
   应显示 `http://ijw.hzcu.edu.cn`；若显示 `webvpn1.hzcu.edu.cn` 说明走代理，换内网重试。
3. 删除失效的 `session_32502018.json`，避免 `run.py` 选错文件
4. 再跑一次 `python work/verify_xk_api.py`

### 🗓️ 9/11（开抢当天，只需验证「提交」这一个环节）

查询链路（板块 → 课程 → 班级 → 余量）已在 **9/10 实测全通**，明天不用再动读路径。
**唯一没验证过的是写路径**，按序做：

```
13:30  启动 run.py，确认会话有效

14:00  开抢后：
       ├─ 第 1 步  python work/verify_xk_api.py
       │            （此时提交端点返回真实业务响应，可区分无 jk / 带 jk 版）
       ├─ 第 2 步  用一门「不想要、且有余量」的课做真实提交演练   ← 关键，别省
       │            按报错对症下药：
       │              · 「系统运行异常」  → payload 字段太多
       │                                   把 SELECT_DEFAULTS 置为 {} 再试
       │              · 参数/校验类报错   → 给 _submit_select 补 xkkz_id
       │              · 404 / 路径错误    → XK_SELECT = XK_SELECT_CANDIDATES[1]
       ├─ 第 3 步  演练退课（确认返回文本数字还是 JSON）
       └─ 第 4 步  正式抢课
```

> ⚠️ 第 2 步不能省：查询对了**不代表**提交对。三个最可能的失败点已在上面列明。
>
> ✅ 好消息：第三阶段持续到 **9/20 23:59**，有 10 天窗口，**不是秒杀**——可以从容验证。

---

## 六、9/10 实测修复记录（选课期开放后）

当晚 `iskxk=1`（选课页可访问）、提交端点返回「不在选课时间内」——**查询可用、提交未开**。
借此窗口实测，修掉 **4 个必现 bug**，链路从「搜不到任何课」修到「59 条 / 10 门课程 / 班级列表 14 班 + 余量正确」。

### 根因：一个正则截断，连锁三个症状

页面 tab 是 `onclick="queryCourse(this,'01','<xkkz_id>','2025','0212','')"` —— 属性值用双引号、
参数用单引号。原正则 `onclick=["\']([^"\']+)["\']` 在**首个单引号处断开**，得到
`'queryCourse(this,'`，取不到任何参数 → **`categories` 恒为空**。

连锁：`if self._categories:` 为假 → **Display 补头被整个跳过** → head 缺 `bklx_id/rwlx/xklc`
→ 课程列表查询返回 0 条。**一个正则 bug 让整条抢课链路失效。**

### 四个必现 bug 一览

| # | 问题 | 后果 | 修复 |
|---|---|---|---|
| 1 | `onclick` 正则被单引号截断 | `categories` 恒空 → 补头被跳过 → 课程列表 0 条 | 双引号/单引号兼容提取 |
| 2 | tab 字段错位（`vals[2]` 当成 `rwlx`） | 实为 `njdm_id`；因 bug 1 从未暴露 | 改为 `njdm_id`/`zyh_id` |
| 3 | **payload 字段数超限被拒** | 139 字段 → HTML「系统运行异常」；`search_courses` 原样发全量 → 必然失败 | 白名单 `XK_PART_FIELDS`(13) + `kklxdm` + **`filter_list[0]`**（必传，缺则超时） |
| 4 | 班级列表 URL 带 `&kch_id=` | 同一门课：带 → **0 班**，不带 → **14 班** | `kch_id` 只放 POST body |
| 5 | `kklxdm`/`xkkz_id` 页面值为空串 | 列表与提交都带空板块 | 回落到 `categories[0]` |

### 认知修正：`tmpList` 每条是「教学班」，不是课程

`jxbmc='(2026-2027-1)-101177-J02024-2'`（教学班编号）、`kch_id='101177'`（课程号）、
`jxb_id`（班标识）。59 条实际只涉及 **10 门课程**（122019:28班、101177:14班、101247:6班…）。
**提交选课用的是 `jxb_id`。**

### 仍未闭环（交 9/11）

1. 关键词过滤无效：`kcm`/`kch` 传什么都返回全部 59 条（不阻塞抢课，前端可按 `kch_id` 聚合）
2. 提交端点二选一未定，必须真提交才能区分
3. 提交 payload 的字段集与是否需补 `xkkz_id` —— 未实测


### 🗓️ 9/20 之后（收尾）

1. 用真实课表抽样比对 ICS 导出，修 `ics_gen.py` 解析
2. 修缺陷 4：成绩/考试改为抛带 code 的错误，与选课链路错误分类统一
3. 修缺陷 7：心跳 `sleep(interval)` 拆成可中断小步循环
4. 补 3 条 fixture 测试（成绩/考试/ICS 各 1，用真实样本）
5. 发布前：`publish/` 同步或删除

---

## 四、当前阻塞项

| 阻塞 | 依赖 | 状态 |
|---|---|---|
| ~~会话失效~~ | 用户 9/10 19:22 已重新登录 | ✅ 已解除（直连 `http://ijw.hzcu.edu.cn`，WebVPN 会话已消失） |
| ~~tab 解析歧义~~ | 9/10 实测 | ✅ 已定案：页面 `a[role=tab]` 与 `queryCourse` **两种都有、各 7 个**，任选即可 |
| **提交未开放** | 9/11 14:00 | 提交端点、payload 字段集、是否需补 `xkkz_id` —— 必须真提交才能定案 |

**查询链路（板块 → 课程 → 班级 → 余量）已全通，只剩写路径待验证。**

---

## 五、回滚

```
work/backup/20260828/
├── courses.py / app.py / app.py.stage1   代码回滚点
├── README.md / index.html                文档与前端回滚点
└── cleanup_manifest.txt                  本次瘦身删除清单
```

> 9/6 的改动未单独备份（改动集中在 `courses.py` 的 6 处学期默认值 + 2 行 rwlx/xklc，
> 均为显式小改，用 `git diff` 即可核对）。需要单独备份点可以说一声。
