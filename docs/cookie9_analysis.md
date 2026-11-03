# 饼干教务（ijw.cookie9.cc）技术分析报告

> 分析日期：2026-09-11 17:11–17:30 · 只读分析，未做任何改动
> 测试账号由账号持有者授权使用；本报告**不含任何个人数据与凭据**。
> 隐私约束：分析全程未触碰成绩/考试等隐私页面；临时侦察文件已删除。

## 1. 系统定位

「浙大城市学院教务系统重构版」，自名 **饼干教务 CookieJW**，当前版本 **1.4.0-Beta**。
与本项目（ca-h 抢课工具）高度同构：同一教务源（ijw.hzcu.edu.cn）、同一功能域
（课表/成绩/考试/选退课/自助抢课/课程缓存），但架构路线不同。

## 2. 技术栈

| 层 | 技术 | 证据 |
|---|---|---|
| 前端 | **Vue 3** + Vite 单页应用 | `createApp`/`__vue_`、`/assets/index-<hash>.js` 签名 |
| UI | Fluent 风格自研组件（win-surface/win-button 类名）+ 明暗主题（`theme-light`/`color-scheme`） | HTML/CSS |
| 渲染 | 公告用 markdown（markedjs） | bundle 内依赖 |
| 网关 | **Cloudflare**（源站隐藏，cf-ray LAX 边缘） | 响应头 |
| 后端 | 自研 API 服务（不开源，无公开仓库；bundle 中的 GitHub 链接只是 markedjs 依赖） | `/api/*` 全自研 |
| 架构 | 浏览器 → 自研后端 `/api/*` → 教务（服务端代理）；前端**零直连教务** | bundle 全文无正方端点/无 RSA 代码 |

## 3. API 面（自研协议，统一 `{code, msg, data}`；1000=成功 1001=需验证码 1002=账密错误 999=未知/失效）

| 端点 | 方法 | 说明 |
|---|---|---|
| `/api/login` | POST | `{base_url, sid, password}` → 成功发 `session_id`；需要验证码时回 1001 + `pending_id` + `kaptcha_pic` |
| `/api/login/kaptcha` | POST | `{pending_id, kaptcha}` 补完验证码登录（条件触发，当前学校无验证码故直通） |
| `/api/me` | GET | 账户信息 ⚠️ 见隐私审计 |
| `/api/notice` | GET | 公告（markdown，含 QQ 群） |
| `/api/block-courses` | POST | `{year, term, block}` → **分页**课程缓存（page/page_size/has_more/count） |
| `/api/cancel-course` | POST | 退课 |
| `/api/exams` `/api/grades` | — | 考试/成绩（未触碰） |
| `/api/auto-grab/{add,remove,start,stop,status,keep-login,accept-risk}` | — | 自助抢课全家桶，**带风险确认门**（accept-risk） |
| 登出 | **无服务端端点** | 前端「退出登录」疑似纯本地清理 |

会话传递：`X-Session-Id` 请求头（43 字符 URL-safe 随机串）。

## 4. 值得借鉴的实现

1. **课程缓存 + 自研分页** —— `block-courses` 返回 `page/page_size/has_more/count`，
   完美绕开教务「totalResult 恒 0、无真实分页」的坑（与我们的实测定论一致）。
   这正是此前学长提供的 `block_course_cache_*.sql` 的在线形态。
2. **缓存行自带完整提交上下文** —— 每条课程行含 `xkkz_id/xklc/rwlx/kklxdm/do_id`，
   与我们实测的「xkkz_id 必传 + kklxdm 配对」完全一致（`term_code=3` 恰为第3轮），
   印证我们的提交参数结论是正确方向。
3. **抢课轮次自定义** —— `active_round: {start 9/11 06:00, end 9/20 15:59, limit_capacity: true}`
   与教务官方时段（14:00~23:59）不同，是他自己配置的抢课窗口。
4. **风险确认门** —— `accept-risk` 独立端点 + 首次打开风险提示弹窗，合规设计可参考。
5. **验证码会话（pending_id 两步式）** —— 学校关闭验证码时自动直通，开启时无缝降级。

## 5. 隐私审计（重点）

| 发现 | 等级 | 说明 |
|---|---|---|
| **后端收明文密码** | ⚠️ 高 | 前端把**明文密码** JSON 直发后端（HTTPS 传输，但服务端可见）；由后端代理教务认证。与本项目「客户端 RSA 后才出网」路线不同 |
| **keep-login 需存储凭据** | ⚠️ 高 | 官方文案「保持登录会让服务端在教务会话失效后尝试继续执行」→ 服务端**持久化密码**才能重登 |
| **/api/me 过度返回** | ⚠️ 高 | 一次返回完整学籍档案（姓名/学院/专业/班级/**手机号**/考生号/籍贯/政治面貌等 20+ 字段），远超工具所需 |
| **无服务端登出** | ⚠️ 中 | 会话在服务端存活至过期，用户无法主动吊销 |
| 会话随机串 43 字符 | ✅ | 熵足够，不可枚举 |
| 错误处理规范 | ✅ | 1002 明确区分账密错误，无堆栈泄漏 |
| Cloudflare 隐藏源站 | ✅ | 但意味着**所有流量（含密码）经理的服务器** |

**结论**：使用该工具 = 信任站长对所有用户凭据与学籍数据的访问权。
本次验证用的是授权测试账号，未查看任何隐私页面；站长侧的访问日志不受我方控制。

## 6. 对本项目的启示

- 保持我们「客户端 RSA + 最小化 API」的隐私路线（比对方更安全）
- 可借鉴：课程缓存 + 自研分页（解决教务分页缺陷）、accept-risk 风险门、
  验证码 pending_id 两步式降级
- 我们已真机验证的「xkkz_id+kklxdm 配对」被对方缓存设计二次印证
