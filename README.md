# 风铃工坊 · 管状风铃调音页

Flask + SQLite 的风铃调音小工具。工匠录入一组（至多 8 根）管的实测长度
（mm）、基频（Hz）、允许再截的毫米数，以及等量声部相对基准管的频率比与容差
（Hz），页面给出「各声部都在容差内、且总截量最小的整毫米截管方案」。两个页面
（A / B）可以同时各自报不同的管。

## 快速启动（Docker Compose）

```bash
docker compose up --build
# 打开 http://localhost:8000/  （页 A）
#            http://localhost:8000/bench/B  （页 B）
#            http://localhost:8000/suggestions  （两页对照）
```

SQLite 文件落在 compose 命名卷 `windchime-data` 内（容器内
`/data/windchime.sqlite3`），重建容器不丢数据。

## 不用 Docker（本机）

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
FLASK_APP=run.py flask run          # 或 WINDCHIME_DB=/tmp/wc.sqlite3 gunicorn wsgi:app
python3 -m pytest -q
```

环境变量：`WINDCHIME_DB`（SQLite 路径）、`WINDCHIME_SECRET`（Flask secret）。

## 物理与算法

- 截后估计频率：`f(cut) = 实测基频 × (原长 / (原长 - cut))²`，cut 取整毫米，
  范围 `0 .. 可再截毫米数`。
- 目标频率：`基准管实测基频 × 声部频率比`，声部容差为 ±Hz。
- 每个声部分到一根不同的管；基准声部（频率比 1）由基准管占据，基准管不截短。
- 在各声部都进容差的配对方案里取总截量最小者；每对（声部, 管）只取「能进容差
  的最小截量」，再用带剪枝的穷举（n ≤ 8）求全局最小。
- 换基准管 = 重新选参考频率并整表重算；页面上的「试算（不保存）」可以即时对比。

## 锁定

- 锁定按「实测长度 + 基频」认定某根管，绑定到一个声部；每个声部至多锁一根，
  同一根管不能被两个声部锁。
- 锁定管不得再截（截量固定 0），也不得换到别的声部。
- 锁定行保存锁定当代的实测值；之后若实测被改动、管被删、声部被删，锁定即视为
  **失效**：页面保留最新实测与锁定，报「没法配齐」并**撤下原截管建议**，不猜测。
- 「按最新实测与锁定重排」始终使用最新实测与全部锁定求新方案；无解时同样保留
  实测与锁定、撤下建议，不作部分截管。

## 页面与接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/bench/<A\|B>` | 录入表 + 当前建议 |
| POST | `/bench/<A\|B>/solve` | 保存最新实测，按锁定求解并存档 |
| POST | `/bench/<A\|B>/action` | `solve` / `lock:<行>` / `unlock:<行>` |
| POST | `/bench/<A\|B>/preview` | 试算（JSON，不落库） |
| POST | `/bench/<A\|B>/reset` | 清空该页 |
| GET | `/suggestions` | 两页对照 |
| GET | `/api/pages/<A\|B>` | 该页实测、声部、锁定、最新建议（JSON） |
| GET | `/healthz` | 健康检查 |

## 测试

```bash
python3 -m pytest -q
```

- `tests/test_solver.py`：公式、最小总截量、换基准、锁定冻结/越界、无解空方案、
  输入校验，以及 200 组随机数据与暴力穷举对照。
- `tests/test_routes.py`：两页独立、锁定只能一格一管/一管一处、失效锁定撤建议、
  无解保留数据、换基准重算、试算不落库、清页不波及他页、超 8 根拒绝等。

## 已知待补

- 演示用 gunicorn 起 2 worker；SQLite 无并发写入锁优化，仅适合作坊内小规模演示。
  生产前建议换 Postgres 或给写入加串行化。
- 没有用户/权限体系，两页共享同一实例，谁都能改；`run` 表只存每次求解的存档
  （含失败记录），但界面上没有历史浏览/审计页。
- 频率规律只按平方反比估算，不建模管径、壁厚、端部效应；靠容差吸收这部分误差。
- 未做导出（CSV/打印）；浏览器端只做了「试算」即时反馈，重试算仍靠服务端校验。
- 未在本环境实际执行 `docker compose up`（此环境无 Docker），但同一镜像命令
  （gunicorn + `/data` 卷路径）已用本机 gunicorn 实测跑通。
