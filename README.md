# 线上课堂

本项目是单机单人学习课堂：先用对话明确学习定位，再生成路线、节点知识点、Slidev 子集课件、资料和答疑。

## 启动

需要 Node 22、pnpm 11、Python 3.12+、uv。复制 `config/secrets.env.example` 为
`config/secrets.env`，填写 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`；搜索密钥
`SEARCH_API_KEY`、`ANYSEARCH_API_KEY`、`TAVILY_API_KEY` 都是可选的。

```sh
uv sync --project apps/api
pnpm install --frozen-lockfile
./start.sh
```

API 在 `http://127.0.0.1:8100`，网页在 `http://localhost:5273`。没有模型配置时仍可启动，调用模型的接口会明确提示缺少的配置项。离线演示模式：

```sh
APP_MODE=fake ./start.sh
```

端口已占用时脚本会提示端口和 PID 并退出，不会结束占用端口的进程，也不会创建 `.run`。停止服务时先确认 `.run/api.pid`、`.run/web.pid` 记录的进程仍属于本项目，再由使用者运行 `kill <PID>`；网页监听进程也可用 `lsof -nP -iTCP:5273 -sTCP:LISTEN` 核对。脚本不会代为结束进程。

后端使用 `--reload`，保存后端代码会重启服务，中断正在生成或回答的任务。已完成的生成步骤会保留，重启后点“重试”继续；被中断的答疑会标明原因。必须只运行一个后端进程，不能增加 `--workers`。

## 检查

```sh
(cd apps/api && uv run pytest -q && uv run ruff check . && uv run mypy .)
pnpm lint && pnpm typecheck && pnpm test && pnpm build
```

真实模型冒烟需要配置后在 `apps/api` 下执行 `RUN_REAL_LLM=1 uv run pytest tests/test_real_smoke.py -q -s`；没有配置时测试会跳过。API 启动后在根目录运行 `pnpm --dir apps/web types` 可重新生成前端接口类型，不要手改 `types.gen.ts`。

数据库默认写入 `apps/api/data/classroom.db`，结构版本不匹配时不会迁移，删除该文件后可重新建库。应用只绑定本机回环地址，没有账号和鉴权，不能将 API 或网页暴露到公网。

答疑的 `done` 表示回答完整且已经提交到数据库。保存失败时页面会提示“回答没有保存成功”，数据库只留下提问；只有这句提问仍是该节点最后一条消息时，下次启动才会补一条标为“服务重启”的空回答。其后已有新问答时，旧孤立提问不会自动补答，也不会进入模型的问答历史。
