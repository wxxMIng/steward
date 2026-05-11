# Steward

统一任务管理框架，用于 Hermes Agent 的任务创建、调度和状态监控。

## 架构

```
steward/
├── steward/
│   ├── __init__.py          # 包入口，导出核心类型
│   ├── config.py            # 环境变量配置
│   ├── models.py            # 数据模型 (Task, TaskState, RetryPolicy)
│   ├── repo.py              # 存储抽象层 (SQLite → Gauss 迁移路径)
│   ├── manager.py           # 任务管理器 (CRUD + 调度引擎)
│   └── hermes_integration.py # Hermes Agent 集成层
├── cli/
│   └── main.py              # `stew` 命令行
├── tests/
├── pyproject.toml
└── README.md
```

## 快速开始

```bash
# 创建任务
stew create oss-steward-cron-scan \
  --prompt "Run OSS license scan on all repos" \
  --schedule "*/30 * * * *" \
  --skills "code-analysis-agent"

# 立刻执行
stew run oss-steward-cron-scan

# 查看状态
stew list
stew show oss-steward-cron-scan

# 启动调度器
stew scheduler start

# 查看配置
stew config
```

## 多 Agent 并发控制

每个任务有 `max_concurrent` (默认 1) 控制最大并行执行数。
锁机制基于数据库行级锁 (`UPDATE ... WHERE lock_state = 'unlocked'`)，保证多 Agent 环境中只有一个执行者能拿到锁。

**环境变量**:
- `STEWARD_AGENT_ID` — 每个 Agent 实例唯一标识
- `STEWARD_DB_DRIVER=sqlite|gauss` — 切换数据库后端
- `STEWARD_LOCK_TIMEOUT` — 锁持有超时 (默认 300s)

## 迁移到 GaussDB

1. 安装 psycopg2: `pip install psycopg2-binary`
2. 设置环境变量:
   ```bash
   export STEWARD_DB_DRIVER=gauss
   export STEWARD_DB_DSN="host=... dbname=steward user=... password=..."
   ```
3. 实现 `GaussTaskRepository` (继承 `TaskRepository`)
4. 在 `repo.py` 的 `get_repository()` 中注册

当前 SQLite 版本使用 WAL 模式，支持并发读写。
