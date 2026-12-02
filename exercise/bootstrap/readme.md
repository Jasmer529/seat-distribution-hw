# bootstrap：课后作业起点项目

这是「可扩展订座系统」课后作业的**起点项目**。它能正常启动、正常响应接口，看起来是一套完整的小系统；但在并发压力下会出现多类故障。你的任务是：**先复现，再诊断，再修复，并给出修复前后对比**。

> 本目录刻意保留了早期演示中的故障模式。请不要把这里的实现当成推荐写法；也不要直接跳到仓库的 `teacher/` 参考答案。先用自己的观察和日志把问题讲清楚。

## 目录

```text
exercise/bootstrap/
├── readme.md      ← 本文件
├── server.py      ← 座位服务（Python 标准库 http.server + sqlite3）
├── client.py      ← 并发压测客户端（aiohttp/orjson）
├── reproduce.py   ← 一键复现脚本（跨平台，自动起停服务并汇总故障）
├── reproduce.sh   ← macOS / Linux 入口（薄包装）
└── reproduce.ps1  ← Windows PowerShell 入口（薄包装）
```

服务运行后还会在本目录生成 `seat.db*`、`server.log` 等运行产物；它们已被仓库 `.gitignore` 忽略。

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/status` | 静态 HTML 座位页；页面加载后调用 list 接口刷新座位颜色 |
| GET | `/api/v1/list` | 返回 `[{"id":1,"number":"0001","status":1}, ...]`；`?free=1` 只返回空闲座位 |
| POST | `/api/v1/lock` | body `{"number":"0001","user":"user1"}`（`user` 可选）；200 `success` / 409 `conflict` / 404 `not_found` |
| GET | `/api/v1/dbstats` | 服务端内部计数，便于压测后对照 |

默认 300 个座位（`0001`…`0300`），`status >= 1` 表示可抢，`status < 1` 表示已占用。

## 环境准备

在仓库根目录执行一次：

```bash
uv sync
```

服务端只用 Python 标准库；客户端使用仓库环境里的 `aiohttp` 与 `orjson`。

## 启动服务端

在仓库根目录执行：

```bash
cd exercise/bootstrap
rm -f seat.db* server.log
python3 server.py --port 19120 --seats 300
```

启动后可以先手工检查接口：

```bash
curl -s http://127.0.0.1:19120/status | head
curl -s 'http://127.0.0.1:19120/api/v1/list?free=1' | head -c 200; echo
curl -s -X POST http://127.0.0.1:19120/api/v1/lock \
  -H 'Content-Type: application/json' \
  -d '{"number":"0001","user":"demo"}'; echo
curl -s http://127.0.0.1:19120/api/v1/dbstats; echo
```

也可以打开浏览器访问 <http://127.0.0.1:19120/status> 查看座位页。

## 复现并发故障

### 方式一：一键复现脚本（推荐）

不想手工开两个终端的话，直接用一键脚本——它会自动完成「清理旧库 → 启动 server → 等待就绪 → 300 并发压测 → 汇总三类故障计数 → 停掉 server 并清理产物」：

```bash
# macOS / Linux（仓库根目录或本目录均可）
sh exercise/bootstrap/reproduce.sh
# 或：python3 exercise/bootstrap/reproduce.py
```

```powershell
# Windows PowerShell
powershell -ExecutionPolicy Bypass -File exercise\bootstrap\reproduce.ps1
# 或：py -3 exercise\bootstrap\reproduce.py
```

脚本末尾会打印「一键复现汇总」，分别给出三类故障的计数证据：

- **超卖**：同一座位被多个用户成功锁定的数量、多卖出张数、`status<0` 座位数；
- **sqlite 并发**：client 观察到的 sqlite/5xx 次数 + 服务端 `locked_errors` 计数；
- **watchdog/503**：服务端快照回收次数、`unavailable_503` 计数 + client 观察到的 503 次数。

**退出码语义与 client.py 一致**：`1` = 观察到异常（对起点项目这是**预期现象，复现成功，不算脚本失败**）；`0` = 未观察到异常；`2` = 复现流程本身失败（依赖缺失、端口被占用等）。想保留 `seat.db`/`server.log` 复盘可加 `--keep-artifacts`。

### 方式二：手工开两个终端

另开一个终端，在仓库根目录执行：

```bash
uv run exercise/bootstrap/client.py \
  --base-url http://127.0.0.1:19120 \
  --users 300 --concurrency 300 --delay-ms 100
```

客户端会模拟 300 名学生：先看 `/status`，再拉取 `/api/v1/list?free=1`，等待 100ms 后随机选择一个空闲座位发起 `/api/v1/lock`。抢到座位的学生退出，冲突或失败的学生继续重试。

**注意：这个起点项目预期不能以干净结果通过压测。** 客户端末尾的报告是诊断材料，不是验收成绩单。你可能观察到例如：

- `success` 响应数与实际可用座位数对不上；
- 同一个座位号被多个用户成功锁定；
- 复核时某些座位的 `status` 变成负数；
- lock/list 返回 HTTP 500，响应 detail 中出现 `database is locked`；
- lock/list 返回 HTTP 503 `identity_snapshot_unavailable`；
- `server.log` 中出现固定节奏的看门狗回收与快照重建记录。

请保存当次客户端输出和服务端 `server.log`，它们是你写故障分析报告的证据。

### 重新实验前必须重置

座位池只减不增。每次重跑前都要停止服务、删除旧库再启动：

```bash
# 在服务端终端按 Ctrl+C 停止服务，然后：
cd exercise/bootstrap
rm -f seat.db* server.log
python3 server.py --port 19120 --seats 300
```

同时确认没有残留的压测客户端还在后台运行：

```bash
pgrep -f 'exercise/bootstrap/client.py' || true
```

## Windows（PowerShell）运行方式

Windows 上没有 `curl`、`rm`、`pgrep`，以下是等价的 PowerShell 写法（在仓库根目录执行）。

**环境准备**（任选其一装好依赖）：安装 [uv](https://docs.astral.sh/uv/) 后 `uv sync`；或者用 `py -3 -m pip install aiohttp orjson` 装到全局环境。

**启动服务端**（第一个 PowerShell 窗口）：

```powershell
cd exercise\bootstrap
Remove-Item -Force seat.db* , server.log -ErrorAction SilentlyContinue
py -3 server.py --port 19120 --seats 300
```

**手工冒烟检查**（第二个窗口，用 `Invoke-RestMethod` / `Invoke-WebRequest` 替代 curl）：

```powershell
(Invoke-WebRequest http://127.0.0.1:19120/status).Content.Substring(0, 200)
(Invoke-RestMethod 'http://127.0.0.1:19120/api/v1/list?free=1')[0..2]
Invoke-RestMethod -Method Post http://127.0.0.1:19120/api/v1/lock `
  -ContentType 'application/json' `
  -Body '{"number":"0001","user":"demo"}'
Invoke-RestMethod http://127.0.0.1:19120/api/v1/dbstats
```

**跑压测客户端**：

```powershell
uv run exercise\bootstrap\client.py `
  --base-url http://127.0.0.1:19120 `
  --users 300 --concurrency 300 --delay-ms 100
# 没用 uv 的话：py -3 exercise\bootstrap\client.py --base-url http://127.0.0.1:19120 --users 300 --concurrency 300 --delay-ms 100
```

**一键复现（推荐，替代上面所有手工步骤）**：

```powershell
powershell -ExecutionPolicy Bypass -File exercise\bootstrap\reproduce.ps1
# 或直接：py -3 exercise\bootstrap\reproduce.py
```

**重新实验前的重置**：先在服务端窗口按 `Ctrl+C` 停止服务，然后：

```powershell
cd exercise\bootstrap
Remove-Item -Force seat.db* , server.log -ErrorAction SilentlyContinue
py -3 server.py --port 19120 --seats 300
```

检查残留压测进程（替代 `pgrep`）：

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -match 'bootstrap[\\/]client\.py' }
```

> PowerShell 里 `py -3` 是 Windows Python 启动器；如果你用 `python` 命令也能跑，替换掉即可。另外 PowerShell 5.x 的 `Invoke-RestMethod` 对中文输出的编码偶有差异，不影响接口行为本身。

## 诊断任务（不剧透版）

请按下面的顺序工作，不要一开始就改代码：

1. **描述事实**：客户端报告里哪些数字不一致？哪些 HTTP 状态码不应该在健康系统里大量出现？
2. **对齐时间线**：把客户端输出、`server.log` 里的 access 行、sqlite WARNING、watchdog WARNING 按时间排列。不同故障是同时出现，还是各有节奏？
3. **区分层次**：哪些现象是数据正确性问题？哪些是数据库可用性问题？哪些是服务治理/生命周期问题？不要用一个笼统的「并发 bug」解释所有现象。
4. **找不变量**：一个正确系统在任意时刻都应该满足哪些断言？例如 `status` 的下界、成功响应数与座位占用数的关系、503 的频率。
5. **提出修复假设**：每条修复都应该明确对应一类故障，并说明为什么它不会只是把问题转移到别处。
6. **修复并验证**：用同一客户端、同一参数做修复前后对比，附上关键数字。

提示：可以先读仓库根目录的 `README.md`、`stage2-analysis/README.md` 和 `exercise/readme.md` 了解练习背景；但在形成自己的分析前，不要查看 `teacher/`。

## 与后续作业的关系

这个 bootstrap 只负责提供一个**可复现故障的起点**。后续优化作业仍应满足 `exercise/readme.md` 的约束：随机选座、POST 前 100ms 延迟、正确处理座位被抢、用户数与座位数按比例扩展，并最终提供 GUI、说明文档与心得总结。
