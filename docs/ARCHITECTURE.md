# 程序结构

本地浏览器访问 Flask，页面通过 [本地接口](API.md) 调用后端。

| 文件 | 实际职责 |
| --- | --- |
| [run.py](../run.py) | 启动本地服务与浏览器 |
| [app.py](../course_grabber/app.py) | Flask 路由、会话对象与自动提交风险确认 |
| [auth.py](../course_grabber/auth.py) | 教务 HTTPS 直连登录、会话恢复、心跳及教务请求 |
| [courses.py](../course_grabber/courses.py) | 选课上下文、教务请求、监控任务、选退课。指定班级缺失或满员时不改投其他班 |
| [course_catalog.py](../course_grabber/course_catalog.py) | 解析课程、教学班及已选列表，提取周次、筛选和分组，无网络请求 |
| [course_directory.py](../course_grabber/course_directory.py) | 目录板块补头、分页完整性、块缓存与搜索；管理器继承原接口，网络策略及上下文许可仍由管理器提供 |
| [selection_context.py](../course_grabber/selection_context.py) | 解析入口板块、目标学期与阶段证据，收拢冲突和开放规则；无网络、锁或任务状态 |
| [course_cache.py](../course_grabber/course_cache.py) | 按学年、学期和板块保存课程列表及导入导出 |
| [course_groups.json](../course_grabber/course_groups.json) | 课程名与课程组的静态对照 |
| [index.html](../course_grabber/templates/index.html) | 页面、分页、班级详情、任务和已选微型课表 |

课程列表按课程号聚合，教师、时间和余量由教学班查询补齐。已选微型课表使用已选列表。独立课表查询在此版本返回 `not_implemented`。
