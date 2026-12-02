#!/usr/bin/env python3
"""bootstrap 并发压测客户端：模拟学生「看座位页 → 拉取清单 → 随机抢座」。

流程与 exercise/simulate_student.py 保持一致：
GET /status -> GET /api/v1/list?free=1 -> sleep --delay-ms -> 随机选座 POST /api/v1/lock。
抢到座位的用户退出；409/失败则重试整个流程；看不到空闲座位则退出。

用法：
  uv run exercise/bootstrap/client.py --base-url http://127.0.0.1:19120 --users 300

退出码：0 = 未观察到一致性/可用性异常；1 = 观察到异常或服务不可达。
"""

from __future__ import annotations

import argparse
import asyncio
import builtins
import random
import sys
import time
from collections import Counter
from datetime import datetime

try:
    import aiohttp
    import orjson
except ImportError:  # pragma: no cover
    print("[错误] 缺少依赖 aiohttp/orjson：请先在仓库根目录执行 uv sync，再用 uv run 运行")
    sys.exit(2)

LIST_PATH = "/api/v1/list?free=1"
LIST_ALL_PATH = "/api/v1/list"
LOCK_PATH = "/api/v1/lock"
STATUS_PATH = "/status"
DBSTATS_PATH = "/api/v1/dbstats"


def print(*args, **kw):  # 所有输出行最左边加 datetime
    text = " ".join(str(x) for x in args)
    lead = "\n" if text.startswith("\n") else ""
    builtins.print(f"{lead}{datetime.now():%Y-%m-%d %H:%M:%S.%f}"[:len(lead) + 23] + " " + text.lstrip("\n"), **kw)


async def fetch_final_list(base: str, timeout: aiohttp.ClientTimeout, attempts: int = 12):
    """压测结束后重新拉取全量座位；watchdog 窗口期可能 503，所以重试几次。"""
    connector = aiohttp.TCPConnector(limit=4)
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        last = None
        for _ in range(attempts):
            try:
                async with session.get(base + LIST_ALL_PATH) as resp:
                    body = await resp.read()
                    if resp.status == 200:
                        return orjson.loads(body), None
                    last = f"HTTP {resp.status}: {body[:160]!r}"
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                last = f"{type(exc).__name__}: {exc}"
            await asyncio.sleep(0.25)
    return None, last or "unknown"


async def fetch_dbstats(base: str, timeout: aiohttp.ClientTimeout):
    connector = aiohttp.TCPConnector(limit=2)
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        try:
            async with session.get(base + DBSTATS_PATH) as resp:
                if resp.status == 200:
                    return await resp.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            pass
    return None


async def run(args) -> int:
    base = args.base_url.rstrip("/")
    timeout = aiohttp.ClientTimeout(total=args.timeout)
    delay = args.delay_ms / 1000.0
    deadline = time.monotonic() + args.duration_sec

    stats = Counter()
    errors = Counter()
    successes: list[tuple[str, str]] = []
    finished_users = 0
    got_users = 0
    state_lock = asyncio.Lock()
    sem = asyncio.Semaphore(args.concurrency)

    connector = aiohttp.TCPConnector(limit=max(args.concurrency * 2, 20), ttl_dns_cache=300)
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:

        async def one_user(index: int) -> None:
            nonlocal finished_users, got_users
            name = f"user{index}"
            got = False
            async with sem:
                while time.monotonic() < deadline:
                    try:
                        async with session.get(base + STATUS_PATH) as resp:
                            await resp.read()
                            stats["status_req"] += 1
                            stats[f"status_{resp.status}"] += 1
                            if resp.status != 200:
                                errors[f"GET /status HTTP {resp.status}"] += 1
                                await asyncio.sleep(0.03)
                                continue

                        async with session.get(base + LIST_PATH) as resp:
                            body = await resp.read()
                            stats["list_req"] += 1
                            stats[f"list_{resp.status}"] += 1
                            if resp.status != 200:
                                detail = body[:120].decode("utf-8", "replace")
                                errors[f"GET list HTTP {resp.status} {detail}"] += 1
                                await asyncio.sleep(0.03)
                                continue
                        try:
                            seats = orjson.loads(body)
                        except ValueError:
                            errors["GET list invalid-json"] += 1
                            await asyncio.sleep(0.03)
                            continue
                        free = [x["number"] for x in seats if isinstance(x, dict) and x.get("status", 0) >= 1]
                        if not free:
                            break

                        if delay > 0:
                            await asyncio.sleep(delay)
                        number = free[0] if len(free) == 1 else random.choice(free)

                        async with session.post(
                            base + LOCK_PATH,
                            data=orjson.dumps({"number": number, "user": name}),
                            headers={"Content-Type": "application/json"},
                        ) as resp:
                            body = await resp.read()
                            stats["lock_req"] += 1
                            stats[f"lock_{resp.status}"] += 1
                            result = None
                            try:
                                payload = orjson.loads(body)
                                if isinstance(payload, dict):
                                    result = payload.get("result")
                            except ValueError:
                                pass
                            if resp.status == 200 and result == "success":
                                successes.append((name, number))
                                got = True
                                break
                            if resp.status != 409:
                                detail = body[:120].decode("utf-8", "replace")
                                errors[f"POST lock HTTP {resp.status} {detail}"] += 1
                                await asyncio.sleep(0.03)
                    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                        stats["network_error"] += 1
                        errors[f"{type(exc).__name__}: {str(exc)[:80] or '(无消息)'}"] += 1
                        await asyncio.sleep(0.05)

            async with state_lock:
                finished_users += 1
                if got:
                    got_users += 1

        t0 = time.perf_counter()
        print(f"[开始] users={args.users} concurrency={args.concurrency} delay_ms={args.delay_ms} "
              f"duration_sec={args.duration_sec} base={base}", flush=True)
        tasks = [asyncio.create_task(one_user(i + 1)) for i in range(args.users)]
        await asyncio.gather(*tasks)
        wall = time.perf_counter() - t0

    final, final_error = await fetch_final_list(base, timeout)
    dbstats = await fetch_dbstats(base, timeout)

    by_seat = Counter(number for _user, number in successes)
    duplicated = {number: count for number, count in by_seat.items() if count > 1}
    duplicate_extra = sum(count - 1 for count in duplicated.values())
    negative = []
    occupied = 0
    total_seats = 0
    if isinstance(final, list):
        total_seats = len(final)
        negative = [(x.get("number"), x.get("status")) for x in final
                    if isinstance(x, dict) and isinstance(x.get("status"), int) and x["status"] < 0]
        occupied = sum(1 for x in final if isinstance(x, dict) and x.get("status", 1) < 1)

    sqlite_500 = sum(v for k, v in stats.items() if k in {"lock_500", "list_500"})
    unavailable_503 = sum(v for k, v in stats.items() if k in {"lock_503", "list_503", "status_503"})
    expected_lock_outcomes = stats["lock_200"] + stats["lock_409"]
    unexpected_lock = stats["lock_req"] - expected_lock_outcomes
    total_errors = sum(errors.values())

    print("\n================ 压测报告 ================")
    print(f"总用时        : {wall:.2f}s；完成用户 {finished_users}/{args.users}，抢到座位 {got_users}/{args.users}")
    print(f"请求分布      : status={stats['status_req']} list={stats['list_req']} lock={stats['lock_req']}；"
          f"网络异常={stats['network_error']}")
    print(f"lock 结果     : 200={stats['lock_200']} 409={stats['lock_409']} 500={stats['lock_500']} "
          f"503={stats['lock_503']} 其他={unexpected_lock - stats['lock_500'] - stats['lock_503']}")
    print(f"list 结果     : 200={stats['list_200']} 500={stats['list_500']} 503={stats['list_503']} 其他={stats['list_req'] - stats['list_200'] - stats['list_500'] - stats['list_503']}")
    print(f"故障计数      : sqlite/5xx 约 {sqlite_500} 次；identity 503 共 {unavailable_503} 次；错误明细合计 {total_errors} 条")
    if dbstats:
        print(f"服务端 dbstats: {dbstats}")
    if final_error:
        print(f"运行后核对    : list 复核失败：{final_error}")
    else:
        print(f"运行后核对    : 座位 {total_seats} 个，已占用 {occupied} 个，status<0 有 {len(negative)} 个")
    print(f"超卖核对      : 成功响应 {len(successes)} 个；同一座位被多个用户成功锁定 {len(duplicated)} 个"
          f"（多卖出 {duplicate_extra} 张）")
    if duplicated:
        sample = sorted(duplicated.items(), key=lambda kv: (-kv[1], kv[0]))[:12]
        print("  重复售出示例:", ", ".join(f"{n}×{c}" for n, c in sample))
    if negative:
        sample = sorted(negative, key=lambda x: x[1])[:12]
        print("  status<0 示例:", ", ".join(f"{n}={s}" for n, s in sample))
    if errors:
        print("错误明细 Top 12:")
        for line, count in errors.most_common(12):
            print(f"  {count:5d} × {line}")

    anomaly = bool(duplicated or negative or sqlite_500 or unavailable_503 or final_error
                   or unexpected_lock or stats["network_error"])
    print(f"结果: {'观察到异常（起点项目的预期现象）' if anomaly else '未观察到异常'}，退出码 {1 if anomaly else 0}")
    return 1 if anomaly else 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="bootstrap 并发抢座压测客户端")
    parser.add_argument("--base-url", default="http://127.0.0.1:19120")
    parser.add_argument("--users", type=int, default=300)
    parser.add_argument("--concurrency", type=int, default=300,
                        help="同时活跃的用户协程上限（默认 %(default)s）")
    parser.add_argument("--delay-ms", type=int, default=100,
                        help="list→lock 之间的固定延迟毫秒（默认 %(default)s，作业要求 100ms）")
    parser.add_argument("--duration-sec", type=float, default=90.0,
                        help="单个用户最长重试时间（默认 %(default)s 秒）")
    parser.add_argument("--timeout", type=float, default=10.0)
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
