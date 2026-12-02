# 日志说明

`*.log.gz` 是每一轮的完整 `server.log`，共 20 轮，压缩后约 4 MB。解压查看：

```bash
gzip -d 01-baseline-server.log.gz
```

正文里的计数（`database is locked` 次数、`watchdog recycled` 次数、access 行数）都可以按时间戳
和 `number=` 在这些日志里对上。`seat.db` 没有提交，它可由同一轮的日志和报告里的命令重新生成。

| 文件                            | 场景                                    |
| ----------------------------- | ------------------------------------- |
| `01-baseline-server`          | 300 用户 / 300 座，修复前（轮 1）               |
| `04-concurrency8-server`      | 300 / 300，并发 8                        |
| `05-fixA-r1`、`06-fixA-r2`     | 只修 A 后                                |
| `07-fixC-r1`、`08-fixC-r2`     | 修 A+C 后                               |
| `09-fixB-r1`、`10-fixB-r2`     | 全部修完（300 用户）                          |
| `11-final-gui-server`         | 修复后的手工 GUI 跑                          |
| `12-scale-300`                | 300 用户 / 270 座                        |
| `13`–`17`                     | 3,000 用户档的原始、backlog、降并发与对照实验         |
| `18`–`20`                     | 加 list 缓存后的 3,000 / 10,000 / 30,000 档 |
| `22-final-gui-server`         | 最终代码下的 300 用户 GUI 跑（图 9）              |
| `23-scale-9000-bitmap-server` | 9,000 座位的位图截图跑（图 10）                  |
