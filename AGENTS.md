# 线上课堂

本机单人应用：一个 FastAPI 进程、SQLite、React。开发依据为 item 6 的 v1.3 与局部补充 1。

- 后端在 `apps/api`，用 uv；前端在 `apps/web`，用 pnpm。
- 只绑定本机。不能增加 uvicorn workers；队列、定位聊天锁和答疑锁在内存中。
- SQLite 短事务里不等待模型或网络；写回须检查节点 id 和 key。
- 路线调整仅在条件 UPDATE 中递增版本一次，节点变更与它在同一事务里。
- 答疑由独立任务运行，提交回答后才能产生 done/error。done 表示完整且已保存。
- 消息按 id 排序。启动收尾必须在 lifespan yield 之前完成。
- 不读取或打印密钥；模板只列变量名。`APP_MODE=fake` 用于离线开发。
- `archive/main` 只读参考，不动 owner 的 stash，不提交、不推送、不部署。
- 检查：`cd apps/api && uv run pytest -q && uv run ruff check . && uv run mypy .`；根目录 `pnpm lint && pnpm typecheck && pnpm test && pnpm build`。
