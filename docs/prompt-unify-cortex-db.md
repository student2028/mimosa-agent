# 任务：统一 Mimosa/Cortex 的双 SQLite 路径（双 cortex.db）

## 背景

仓库 `mimosa-agent` 里，**同一个 `CortexDB` 类被实例化了两次**，写入两个不同路径的 `cortex.db`，导致 Agent 会话索引与 WebUI 聊天/通知数据分裂。

### 当前状态（问题）

```text
.cortex/
├── cortex.db                         ← 库 A（主库，设计意图是「单一库」）
│   ├── chats / chat_messages         WebUI 聊天（routes/chats.py → get_db()）
│   ├── notifications                 通知（host/app_state.py → MimosaState.cortex_db）
│   └── sessions                      表存在，但生产主路径几乎不写这里
│
└── checkpoints/
    ├── cortex.db                     ← 库 B（SessionManager 自建）
    │   └── sessions                  Agent 会话索引（cascade_id, mode, title, execution_context…）
    └── checkpoint_{cascade_id}.json  trajectory 快照（JSON，不是 db）
```

**核心矛盾：**

- `cortex/state/db.py` 文档写「Single database at .cortex/cortex.db」
- `cortex/state/session.py` 的 `SessionManager._init_db()` 却在 `{checkpoint_dir}/cortex.db` 再建一个库
- `chats.cascade_id` 与 `sessions.cascade_id` 只是应用层字符串关联，**无 FK、无跨库事务**
- 两个文件同名 `cortex.db`，极易混淆

**注意：** `.cortex/memory.db` 是 memory 系统用的，**本次不要动**。

---

## 目标状态

1. **全进程只有一个 `cortex.db`**，默认路径：`{cortex_dir}/cortex.db`（即 `.cortex/cortex.db`）
2. `SessionManager` 的 `sessions` 表写入主库，**不再**在 `checkpoints/` 下创建第二个 `cortex.db`
3. `checkpoints/` 目录**只保留** JSON trajectory：`checkpoint_{cascade_id}.json`
4. `get_db()`、`MimosaState.cortex_db`、`SessionManager._db` 应指向**同一个 `CortexDB` 实例**（或至少同一路径）
5. 提供**一次性迁移**：若存在 `checkpoints/cortex.db`，将其 `sessions` 合并进主库（按 `cascade_id` upsert，不丢数据）
6. 迁移后可 rename 旧文件为 `cortex.db.migrated`（参考现有 `session_index.json.migrated` 模式）

---

## 关键文件（必须先读）

| 文件 | 职责 |
|------|------|
| `cortex/state/db.py` | `CortexDB` 类、schema、`get_db()` 全局单例 |
| `cortex/state/session.py` | `SessionManager`、`_init_db()`、`get_session_manager()` |
| `host/app_state.py` | `bootstrap_mimosa_state()` 创建 `MimosaState.cortex_db` |
| `server.py` | `CORTEX_DIR`、`get_session_manager(checkpoint_dir=...)`、lifespan |
| `routes/chats.py` | `get_db()` 读写 chats |
| `routes/cascade.py` | session list / trajectory API |
| `cortex/streaming/deps.py` | `RunnerDeps.get_session_manager` |
| `cortex/streaming/runner.py` | 使用 SessionManager |
| `cortex/utils/recovery.py` | auto-recovery 依赖 session_manager |
| `tests/test_db.py` | DB 层测试 |
| `tests/test_session_persistence.py` | SessionManager SQLite 持久化测试 |
| `tests/test_engine.py` | SessionManager 集成测试 |

---

## 推荐实现方案

### A. 依赖注入（优先）

1. 在 `host/app_state.py` 的 `MimosaState` 里已有 `cortex_db: CortexDB`
2. 修改 `SessionManager.__init__`：接受可选 `db: CortexDB | None`；若传入则直接用，**不再** `os.path.join(checkpoint_dir, "cortex.db")`
3. `checkpoint_dir` 仍保留，**仅用于** JSON checkpoint 路径：`{checkpoint_dir}/checkpoint_{id}.json`
4. 修改 `get_session_manager(checkpoint_dir="", db=None)`：
   - 首次初始化时绑定传入的 `db`（或从 MimosaState 取）
   - 去掉在 checkpoint_dir 下创建 cortex.db 的逻辑
5. `server.py` lifespan 启动顺序：
   - 先 `bootstrap_mimosa_state()` 得到 `state.cortex_db`
   - 再 `get_session_manager(checkpoint_dir=str(CORTEX_DIR / "checkpoints"), db=state.cortex_db)`
6. `routes/chats.py` 的 `_get_db()` 改为从 `get_mimosa_state().cortex_db` 取，或让 `get_db()` 接受/共享同一路径（避免第三个 singleton）

### B. 迁移逻辑（放在 `SessionManager._init_db` 或 `CortexDB` 启动时）

```python
# 伪代码
legacy_db = checkpoint_dir / "cortex.db"
if legacy_db.exists():
    import sessions from legacy_db into main db (upsert by cascade_id)
    rename legacy_db → legacy_db.with_suffix(".db.migrated")  # 或 .migrated
```

已有参考：`session.py` 里从 `session_index.json` 迁移到 SQLite 的逻辑。

### C. 清理

- 更新 `cortex/state/db.py` 模块 docstring，明确单一库路径
- 删除或废弃「在 checkpoint_dir 下建 cortex.db」的代码路径
- 检查所有 `get_session_manager()` 无参调用是否仍安全（应依赖 server 已注入 db）

---

## 约束（必须遵守）

1. **最小改动原则**：不要顺带重构 unrelated 模块
2. **不要动** Ask 模式 tool enforcement、memory.db、run_loop 逻辑
3. **不要** force push；**不要**改 git config
4. 保持 backward compatible：旧用户有 `checkpoints/cortex.db` 时必须自动迁移
5. `checkpoint_{id}.json` 路径与格式**不要改**
6. 跑完测试再声称完成：`python3 -m pytest tests/ -q`

---

## 验收标准

- [ ] 磁盘上只有一个活跃 `cortex.db`：`.cortex/cortex.db`
- [ ] `checkpoints/` 下不再有新的 `cortex.db`（旧文件已迁移并重命名）
- [ ] WebUI chats（`/v1/chats`）与 cascade sessions（`/v1/cascade/list`）的 `cascade_id` 仍一致可用
- [ ] Session 创建、恢复、删除、recovery 仍正常
- [ ] 新增/更新测试覆盖：迁移路径、SessionManager 使用 injected db
- [ ] 全量测试通过

---

## 调试提示

- `get_session_manager()` 是全局单例；**谁先初始化、用什么 checkpoint_dir/db 会锁定**。统一后应在 server bootstrap 一处初始化。
- `routes/cascade.py:162` 曾显式传 `checkpoint_dir`，而 `:192` 无参调用——统一后应都走同一 injected db。
- `get_db()` 与 `MimosaState.cortex_db` 目前是**两个 singleton**，可能指向同路径但仍重复打开连接；理想情况是共用一个 `CortexDB` 实例。

---

## 可选（做完核心后再做）

- 在 README 或 `cortex/state/` 下补一段 persistence 架构说明
- 考虑 `chats.cascade_id` → `sessions.cascade_id` 的应用层一致性检查（非必须 FK）

---

## 执行说明

请先阅读上述文件，给出简短设计（2–3 段），再实现，最后跑测试并总结改动。
