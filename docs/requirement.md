## 需求原文

我要做一个线上课堂根据和用户聊天明确学习内容，出学习路线、根据路线出个节点的知识点，知识点包含概念、实践、生产踩过的坑、相关经验。包含课件、答疑、搜罗资料。

## 目标仓库与基线

- 项目：ai-classroom（Orca 登记）。
- 绝对路径：`/Users/zhangyu/CodeDevelopment/ai-classroom`。
- 基线分支：`main`，空根提交 `ea5d41d`，在上面新写。旧实现在 `archive/main`，只读参考。`stash@{0}` 是 owner 的：不改动、不弹出、不删除，只能用 `git show` 看。
- 2026-12-11 复核：磁盘上没有 `config/secrets.env`，也没有旧运行数据，所以没有现成密钥可用。

## owner 已定的范围

- 第一版范围：全链路最薄版。
- 给谁用：单机单人。
- 技术底座：可以通过开源项目做个参考。
- 课件形式：类似 Slidev 形式展示。
- 模型：不按智谱的走，走 OpenAI 兼容方式。接口地址、模型名、密钥由 owner 稍后提供。
- 工具：到另一个分支（`archive/main`）里查旧版工具用了哪些密钥，迁过来。查到的是三个搜索密钥：`SEARCH_API_KEY`（博查）、`ANYSEARCH_API_KEY`（可选，不填匿名调用）、`TAVILY_API_KEY`。迁的是这三个搜索引擎和它们的接力顺序。

## 我按保守默认定的，owner 可以改

- 旧版的 `read_notes`（读本地 Obsidian 知识库，配置项是目录 `KB_DIR`）、`fetch_page`、`anysearch_extract` 不迁，理由在方案 3.4。
- 旧版的备用模型密钥自动切换、引擎出错后停用、搜索结果缓存不迁。
- 账号、部署、语音、测验等不在第一版，清单在方案第 1 节「不在本期范围」。

## 验收标准

方案第 1 节的 A1 到 A10，逐条勾选。A10（真实模型跑通）要等 owner 给了模型配置才能跑；没给就如实写「未跑」，不算通过。

## 方案

`~/.orca/dev-team/6/plan.md`（v1.3，第 2 次审计 FAIL 之后的修订版，837 行，SHA-256 `78d2e0d80efb53d5071b4416d19bf95fd6970cc83fa3cfd8876618c25366657f`）。全文在 item 评论里（e67 到 e78，分 12 条，完整文件附在 e67 上），逐项回应在 e79，文件 `~/.orca/dev-team/6/reply-audit-2.md`。三次审计报告的原件另存为 `~/.orca/dev-team/6/audit-1.md`、`audit-2.md`、`audit-3.md`。被审计的 v1.1、v1.2 原样另存为 `plan-v1.1-sent.md`、`plan-v1.2-sent.md`。

第 3 次审计（e82，FAIL）之后，owner 在 e91 定了「按两点局部补充，定向复核后转开发」。补充文件是 `~/.orca/dev-team/6/plan-v1.3-addendum-1.md`（81 行，SHA-256 `3169d3ef39a713efa40000cf95355ec00261d9c9ff8b5e7365bfbb659b8d926c`），全文在 item 评论 e95，完整文件附在那条上。**开发依据是 v1.3 加这份补充，两者冲突处以补充为准**，v1.3 原文没有改。补充只定两件事：调整路线一次提交只给路线版本加 1；答疑先把回答保存进数据库，再告诉页面「完成」或「没写完」，并写清保存失败、节点被删、页面中途关掉三种情况的去向。

## 最终状态（2026-12-12）

代码验收 PASS（e127），item 已关闭。补充里的两条规则已经实现并通过验收。

实现是 worktree `/Users/zhangyu/orca/workspaces/ai-classroom/item-6`（分支 `wohaixiao-qds/item-6`）里 109 个未提交的文件，main 没有变；提交、推送、开 PR 等 owner 决定。worktree 的 `config/secrets.env` 里模型三项有值、搜索三项是空的；A10 补验通过，用的是备份副本里的三个搜索变量。收尾总结：`/Users/zhangyu/.orca/dev-team/6/close-summary.md`。
