# 正方教务选课助手 · 课序

课序基于正方教务系统开发，支持离线排课、周课表、余量监控和自动选课。不同学校的登录方式、页面结构和选课规则可能不同。

如果你也在为自己的学校做适配，可以从[教务登录](course_grabber/auth.py)、[课程与教学班解析](course_grabber/course_catalog.py)和[选课上下文](course_grabber/selection_context.py)看起。

[快速开始](#快速开始) · [离线挑课](#离线挑课) · [启动监控](#启动监控) · [换电脑](#换电脑) · [开发文档](docs/PROJECT.md)

![课序工作台，左侧为预备计划与课程库，右侧为已选周课表](docs/workbench.png)

*工作台预览使用模拟数据。左侧三门课已加入计划，尚未启动监控。*

## 快速开始

登录方式默认使用教务密码。使用数字门户密码的同学请先切换到「统一身份认证」，再输入学号和密码。切换方式会清空密码，两种入口不会自动互试。

准备 Windows、Git、Python 3.10 或更高版本和 Microsoft Edge。实时查班、选课和个人课表查询需要 Edge，Python 依赖中已包含 Playwright。

在 PowerShell 中运行以下命令。

```powershell
git clone https://github.com/Prime-Eden/zf-course-grabber.git
cd zf-course-grabber
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

浏览器会打开 [本机工作台](http://127.0.0.1:5000/)。首次使用可以直接点「离线挑课」导入已有目录。手头没有目录时，等教务开放课程浏览后登录，在「课程库」点「同步并导出目录」。

| 下次启动 | 在项目目录中运行 |
| --- | --- |
| 打开工作台 | `.\.venv\Scripts\python.exe run.py` |
| 直接进入离线挑课 | `.\.venv\Scripts\python.exe run.py --offline` |
| 桌面模式，隐藏终端 | `.\.venv\Scripts\pythonw.exe -B run.py --desktop` |

也可以双击 `抢课工具.bat` 或 `离线挑课.bat`。两个入口优先使用项目内的 `.venv`，找不到时调用系统的 `python`。

## 离线挑课

1. **挑课。** 选择已保存的学期，或点「导入完整目录」。按课程名、教师或课程代码搜索。
2. **排班。** 先点首选班，再依次点备选班。例如周二的班优先、周四的班也能接受，就先选周二，再选周四。
3. **核对。** 登录后核对目标学期、课程和班序。若学期变化或原班号失效，重新选班后再点「确认加入计划」。

离线清单不会触发选课。**加入预备计划后，仍需单独确认启动。** 离线目录记录的是导出时的课程信息，余量和开放状态以教务为准。

## 启动监控

「选课任务」优先预选教务明确标注的阶段。只有轮次时，轮次名称和编号一致才会建议第二或第三阶段，可手动改选。确认学校允许使用后，点「启动全部」或「启动并等待开放」，在同一个确认框中核对课程、班序和轮次。若教务仅标明轮次，确认只对当前开放轮次有效。

> [!IMPORTANT]
> 授权后，符合条件的任务可以自动提交选课。等待开放的任务也可能在目标阶段开放后执行。关闭工作台网页不会停止后台任务。

- **看进度**　打开 Focus 查看任务状态。检查次数包含等待开放时的入口检查，不能当作提交次数。
- **遇到验证或拒绝**　回到教务官网处理。实时查班和选课期间请保留工具打开的 Edge 窗口及课程页签。
- **结果不明**　先核对官网已选列表，再决定是否重试，避免重复提交。
- **结束使用**　先停止监控并退出登录。桌面模式从任务栏打开「课序」退出服务，终端模式按 `Ctrl+C`。

### 工作台常用操作

| 想做什么 | 操作 |
| --- | --- |
| 看调课和单次安排 | 周课表默认显示「常规周」，切到「全部安排」或按周查看 |
| 对照个人课表 | 打开「我的课表」，核对学年、学期和查询结果 |
| 给课表或任务腾出空间 | 拖动各面板底部手柄调整高度，双击手柄恢复默认 |
| 快速找入口 | 按 `Ctrl+K` 搜索操作，也可从侧栏查看成绩和考试安排 |

## 换电脑

在「离线挑课」中分别保存两份文件。新电脑安装完成后，先导入目录，再恢复清单。

| 文件 | 包含的内容 | 导出与恢复 |
| --- | --- | --- |
| 完整目录 | 对应学期的课程和教学班资料 | 导出完整目录 → 导入完整目录 |
| 个人清单 | 挑过的课程和班级优先顺序 | 备份个人清单 → 恢复个人清单 |

同一浏览器配置中的离线清单由多个账号共用。共用电脑上请先备份，再清空个人清单。登录后写入的 `course_grabber/session.json` 含会话 Cookie，请勿复制、上传或附在问题反馈中。换机后重新登录即可。

## 开发与维护

- [项目索引](docs/PROJECT.md) · [程序结构](docs/ARCHITECTURE.md) · [本地 API](docs/API.md) · [关键决策](docs/DECISIONS.md)
- [2026 年 9 月版本记录与接口约束](docs/archive/2026-09-release-notes.md)

在项目根目录运行测试。部分前端用例还需 Node.js 和 Edge 或 Chromium。

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests
```

## 许可与致谢

项目采用 [MIT 许可](LICENSE)。教务接口交互参考了 [VanceCoursePro](https://github.com/vancehuds/VanceCoursePro)。界面使用的 [command-score](course_grabber/templates/vendor/command-score-0.1.2.js) 和 [Toastify JS](course_grabber/templates/vendor/toastify-js-1.12.0.js) 在各自文件中保留了许可声明。
