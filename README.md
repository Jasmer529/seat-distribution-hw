# 可扩展订座系统（现代软件工程作业）

起点是 [MarchLiu/seat-distribution](https://github.com/MarchLiu/seat-distribution) 的
`exercise/bootstrap`（MIT License，见 `LICENSE`）。我在它的 `server.py` 上完成了
复现 → 定位 → 修复 → 规模化，完整报告见 [`homework.md`](homework.md)。

## 快速开始（300 用户 / 300 座）

需要 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。

```powershell
uv sync
$env:PYTHONUTF8="1"
uv run python exercise\bootstrap\reproduce.py --keep-artifacts
```

macOS / Linux 把最后一行换成 `uv run python exercise/bootstrap/reproduce.py --keep-artifacts`。

浏览器打开 <http://127.0.0.1:19120/status> 可看座位页；超过 1200 座时自动切换成一像素一座的位图，
页面每 0.5 秒刷新，加上 0.25 秒的清单缓存，端到端滞后不超过 0.75 秒。

## 最终规模测试（30,000 用户 / 27,000 座）

```powershell
uv run python exercise\bootstrap\reproduce.py --users 30000 --seats 27000 --concurrency 100 --duration-sec 300 --keep-artifacts
```

- `--users` 是模拟的用户总数，`--concurrency 100` 是同时活跃的用户上限；
  **3 万是用户规模，不是 3 万并发连接**。本仓库实测的最大并发就是 100。
- `--seats` 必须等于用户数的 90%（30,000 × 0.9 = 27,000）。
- `--duration-sec 300` 对应作业给的 5 分钟窗口。
- 脚本启动时会先删除 `exercise/bootstrap/seat.db*` 和 `server.log`（座位池只减不增，必须用新库）；
  `--keep-artifacts` 保留本轮产物供复盘。
- 其它档位把 `--users` 改成 N、`--seats` 改成 0.9×N；并发按机器调整，100 是 30,000 档的实测甜点。

## 实验边界

服务端仍是 Python 标准库 `http.server` 的**单进程**模型（一条连接一个线程），客户端仍是
`aiohttp` **单进程** asyncio。报告里的数字是这套起点栈在单机上的上限，不是该场景的绝对上限；
换成多进程 ASGI 服务端或编译型客户端，吞吐会明显更高。

## 相对起点的改动

全部在 `exercise/bootstrap/server.py`：

1. 抢座改成条件 `UPDATE ... WHERE status >= 1`，用 `rowcount` 判断成功（修超卖）；
2. 写事务加 `_write_lock` 排队、WAL + `synchronous=NORMAL`、`timeout` 0.2→5 s、
   6 ms 审计收尾移出事务（修 `database is locked`）；
3. 删掉 watchdog 的错误回收判据；503 时关闭连接（修 503 / 501）；
4. listen backlog 5→4096；
5. 全量清单改为后台每 0.25 s 预序列化缓存（页面每 0.5 s 拉取）；
6. `/status` 超过 1200 座改用 canvas，一个座位一个像素。

## 实验结果（摘要）

| 场景（用户 / 座位） | 并发上限 | 结果 |
|---|---|---|
| 300 / 300，修复前 | 300 | 90.7 s 只卖出 141 座，13,744 次 500 |
| 300 / 300，修复后 | 300 | 3.4 s 卖完 300 座，0 错误 |
| 3,000 / 2,700 | 50 | 9.4 s，0 错误 |
| 10,000 / 9,000 | 100 | 26.5 s，0 错误 |
| 30,000 / 27,000 | 100 | 171.2 s，0 错误 |

“171.2 s 完成 27,000 单”证明的是 5 分钟预算内能完成这一档，不是连续 5 分钟的极限吞吐；
100,000 档只做了预算推演（176 GB、至少 1,047 qps），未实测，报告 §4.4 已注明。

详见报告 §1–§4。测试机：AMD Ryzen 9 8945HX / 32 GB / Windows 11 / Python 3.12.15。
