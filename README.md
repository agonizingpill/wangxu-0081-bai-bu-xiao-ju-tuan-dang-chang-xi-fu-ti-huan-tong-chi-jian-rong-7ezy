# 摆补 · 小剧团当场戏服替换同尺兼容

松台小剧团有四名服装和舞台人员。开场前碰到原服破扣，备服只靠衣架尺码选，换色容易破坏同阵营色标，试穿后也可能被另一角色领走。摆补把演员、场次造型、备服实物、原衣留置和上场交接放在同组记录里。

```sh
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl http://127.0.0.1:18660/health
```

网关 18660、API 19660、数据库 18160。参数见 `GET /openapi.json`，以 `POST /auth/login` 登录后用 Bearer token。主管 `admin/admin-wangxu-demo` 登演出、角色和备服，签上场单。值班 `operator/operator-wangxu-demo` 报损、派匹配、封原衣和见证试穿。阅读 `viewer/viewer-wangxu-demo` 查演员穿用状态及交接。

1. 16:15 在 `CALL-MAT` 核对 `ROLE-SAGE` 的演员 `ACTOR-S6`，墨蓝长衣。原服 `COAT-OLD` 扣件损坏。
2. 录原服事故。原责物必须属于当天角色，不能拿另一演员的衣物报损。
3. worker 用 22 条试穿样本学习 Gower 距离下的五近邻加权表决。墨蓝 `COAT-GOOD` 最相似。红衣尺寸相当但不能作为同阵营替换。
4. 当场由该演员验证活动和快换，记录 `FIT-A`。原衣贴 `BAG-A` 临时保留在返修架。两件物资各留自己的编号。
5. 主管查试穿与留置后签演员交接。两角色都曾提同一件合用替换，先签的角色锁定实物，另一条留在待补。
6. 晚场另建一次通知并领可用蓝衣。返修袋中的原衣不能挪给另一场演员。

对胸围差、身高差、弹性按历史跨度缩放；阵营色、造型及快换用类别差，算 Gower 距离再找五个有结果的历史试穿。硬条件始终核对同色、轮廓、对象和物品独占。所有示例均为原创演出业务数据。

## 合格结论与留待试穿

备服不再只靠衣架尺码和一个表决分判定。每条候选都对照**本团自己的**历史试穿给出三态结论（`backup_ranks.decision`）：

- `eligible` 合格：同阵营色、同轮廓、满足快换且胸围差 ≤ 10cm、身高差 ≤ 12cm，并且在 Gower 证据半径内存在**相近的合格穿成记录**、加权表决足够强。可直接上场。
- `edge` 留待试穿：硬条件都满足，但历史上没有足够相近的合格穿成记录（例如胸围差 8cm、身高差 12cm 却无相近穿成）。纸面不判合格，须由该演员当场活动试穿通过后，在**同一条候选**上转为合格，不新增第二份候选。
- `ineligible` 不合格：阵营色、轮廓、快换等硬条件不符，或超出尺码允许范围；表决分再高也不通过。

每条结论同时回读依据：最近邻距离 `gower_distance`、最近合格穿成编号 `nearest_accepted_ref`、证据半径内的合格近邻数 `accepted_neighbors` 以及历史快照哈希 `reference_hash`。

### 中断恢复、重试与已签上场单

- 排队与排序幂等：同一单中断后重试，按同一份历史快照对 `backup_ranks` 做 upsert，不会产生第二条同物候选；已排序的单重试时直接回读原结论与依据。
- 已见证/已签上场单引用的候选行在重排时保持原结论，不会被覆盖。
- 批量：`POST /rank-batch` 传 `{"codes":[...]}` 一次入队一个批处理任务，worker 用同一份学习模型快照排完所有在队单（三百条历史、四十件备服、两百张报损单在预算内出齐）。

五服务为 Python 3.11/FastAPI、PostgreSQL、Redis、worker、Nginx。代码在 `backend/domain`、业务约束在 `backend/migrations`、种子在 `backend/scripts/seed_demo.py`。权限与状态见 `001_core.sql`、`020_damage_and_rank.sql`、`incident_book.py`。本地安装 `backend/requirements.txt`，配置数据库、Redis、JWT 后在 `backend` 运行 `uvicorn main:app` 及 `python -m core.queue_worker`。许可证见 [LICENSE](LICENSE)。

## 本地测试

无需 Docker 或外部数据库即可跑领域逻辑测试：测试用内置的内存连接执行 `backend/migrations` 下的真实建表语句和业务 SQL（仅为离线测试替身，生产仍用 PostgreSQL）。

```sh
cd backend
python -I -m pytest -q
```

覆盖：边缘尺码留待试穿、有把握备服合格、错阵营色硬否决、超尺码否决、排序幂等不产生重复候选、中断重试回读原结论、试穿在同一候选上转合格、已签上场单重排保持原样，以及批量排服与 20 秒预算。

## 目录结构

```text
├── backend/                   FastAPI 应用、业务处理和后台任务
│   ├── main.py                应用入口，注册 API 路由并在启动时执行数据库迁移
│   ├── Dockerfile             构建 API 和 worker 共用的 Python 镜像
│   ├── requirements.txt       Python 依赖清单
│   ├── core/                  运行配置、权限、数据库、审计与任务队列
│   │   ├── config.py          读取数据库、Redis 和应用运行配置
│   │   ├── auth_routes.py     登录和身份查询接口
│   │   ├── jobs.py            后台任务入队与状态查询
│   │   └── queue_worker.py    从 PostgreSQL 取任务，执行后记录结果并更新 Redis 心跳
│   ├── domain/                戏服库存、破损事件、替代兼容排序与上场交接
│   │   ├── routes.py          业务 API 的路由入口
│   │   ├── incident_book.py   登记演出中的戏服破损及换服需求
│   │   ├── gower_fit.py       以 Gower 距离比较混合型尺码和造型特征
│   │   ├── candidate_rack.py  筛选并排序可用的实物备服
│   │   ├── stage_handoff.py   核对试穿与原衣留置并登记上场交接
│   │   ├── tasks.py           为 worker 注册本项目的异步任务
│   │   └── seed.py            准备业务演示数据
│   ├── migrations/            按编号执行的 PostgreSQL 迁移，覆盖角色备服库存、破损排序及已签替代方案
│   │   └── 001_core.sql       创建账号、审计事件和任务队列表
│   └── scripts/               演示环境初始化命令
│       └── seed_demo.py       初始化演示账号并导入业务样例
├── gateway/                   Nginx 网关配置
│   └── default.conf           转发 HTTP 请求到 API，并限制登录频率
├── .env.example               本地启动所需的环境变量示例
└── docker-compose.yml         编排网关、API、worker、PostgreSQL 与 Redis
```
