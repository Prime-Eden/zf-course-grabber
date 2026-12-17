# 本地接口

基线 `582682b`，来源为 [app.py](../course_grabber/app.py)。下表路径均省略前缀 `/api/`。

| 范围 | GET | POST |
| --- | --- | --- |
| 登录与状态 | `health`、`status` | `login`、`login/webvpn`、`login/restore`、`logout` |
| 课程查询 | `categories`、`course/<cid>` | `search`、`courses/enrich`、`selected` |
| 课程缓存 | `cache/export` | `cache/import` |
| 任务队列 | `tasks` | `tasks/add`、`tasks/remove` |
| 监控 | — | `grab/accept-risk`、`monitor/start`、`monitor/stop` |
| 单次操作 | — | `course/select`、`course/drop` |
| 考试与成绩 | — | `exams`、`scores` |
| 已停用的课表功能 | `schedule-ics` | `schedule` |

页面上的“抢此班”调用 `tasks/add`。加入队列和启动监控是两个独立请求。
