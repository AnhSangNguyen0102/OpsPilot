# OpsPilot

AI Incident Copilot cho hệ thống chạy trên Kubernetes — kế hoạch nghiên cứu, kiến trúc và thực hiện chi tiết (bản mở rộng)

> **Mục tiêu:** khi hệ thống báo lỗi, agent AI điều tra qua công cụ chỉ đọc, đưa ra nguyên nhân có xếp hạng kèm bằng chứng kiểm chứng được, và đề xuất hành động — mọi hành động phải được người duyệt.

> **Ngôn ngữ chính:** Python 3.12 · **Cloud:** Azure (1 VM + k3s) · **Thời gian:** tuần 0 + 8 tuần (~10–12 giờ/tuần, tổng 95–105 giờ)

> **Điểm nhấn kỹ thuật:** (1) kiểm chứng bằng chứng theo số liệu — verifier chuẩn hóa đơn vị và so khớp sai số ±1%; (2) đánh giá tái lập hoàn toàn bằng Snapshot Record & Replay có đồng hồ đóng băng; (3) thực nghiệm định lượng — ablation công cụ có tham số vs PromQL tự do, so sánh mô hình, phân tích ca sai.

_Dự án 1/2 · Người đọc: AnhSangNguyen0102 · Lập: 13/12/2026 · Cập nhật: 22/12/2026 (gộp bản mở rộng + điều chỉnh theo tiến độ tuần 0–3)_

**Ký hiệu trạng thái:** ✅ xong · 🔄 đang làm · ⬜ chưa làm

---

## 0. Tiến độ hiện tại và điều chỉnh so với bản gốc

### Tiến độ (28/12/2026)

| Tuần | Nội dung | Trạng thái |
|---|---|---|
| 0 | Nền tảng, Azure, OIDC, lớp LLM; nghiên cứu R1, R2; ADR 0001 | ✅ 0.1–0.5 xong, đã merge vào `main` |
| 1 | ShopLite + observability | ✅ 1.1–1.4 xong; cụm đo được 3,2 GiB RAM (xem `deploy/observability/README.md`) |
| 2 | Fault injection, tải nền, cảnh báo | ✅ 2.1–2.6 xong (`faults/README.md`, `loadtest/README.md`, mục Alerts trong `deploy/observability/README.md`) |
| 3 | Khung OpsPilot, 7 tool chỉ đọc | ✅ 3.1–3.4 xong; ADR 0002, 0003 (nhánh `feat/incident-store` → `feat/live-backend` → `feat/read-only-tools`) |
| 4 | Agent loop, verifier, runbook RAG | ✅ 4.0–4.4 xong; ADR 0005 |
| 5 | Snapshot record & replay, tập dữ liệu, chấm điểm | ✅ 5.1–5.4 xong; ADR 0004; đủ 37 ca (10 `dev`, 27 `test`, chưa chấm `test`). Bảng đầu tiên trên `dev`: OpsPilot 5/10, B1 8/10, B2 1/10 (Top-1), xem [`eval/README.md`](../eval/README.md) |
| 6 | Thực nghiệm, ablation, phân tích ca sai | 🔄 Prompt v5 đã khóa, `test` đã mở. Vòng 1/3 đủ mọi cấu hình, A2 đủ 3 vòng; còn vòng 2–3 của A, A-raw, B2 (hết hạn mức 500 request/ngày). Top-1: B1 24/27, A2 79,0 ± 2,1%, A 19/27, A-raw 18/27, B2 7/27; xem [`docs/results/test.md`](results/test.md) |
| 7–8 | Còn lại | ⬜ |

### Những điểm đã thay đổi so với kế hoạch ban đầu

Các thay đổi dưới đây đến từ kết quả thực tế của tuần 0; phần còn lại của bản này đã được sửa theo.

| Hạng mục | Kế hoạch ban đầu | Thực tế / quyết định | Ảnh hưởng |
|---|---|---|---|
| Region + VM Azure | `Standard_B2s`, region tùy chọn | Subscription chỉ cho phép `centralindia`, `malaysiawest`, `indiasouthcentral`, `koreacentral`, `uaenorth`; `B2s`/`B2ms` bị `NotAvailableForSubscription`. Chọn **`koreacentral` + `Standard_B2s_v2`** (2 vCPU, 8 GB), quota 6 vCPU vùng | Trần 8 GB RAM ở tuần 7 → Helm values phải giới hạn resource; Tempo vẫn là tùy chọn |
| Nơi ghi kết quả 0.3 | `docs/research/azure_notes.md` | Ghi trong [`deploy/terraform/README.md`](../deploy/terraform/README.md) (mục "Results on Azure for Students") và [ADR 0001](adr/0001-k3s-on-vm-instead-of-aks.md) | — |
| SSH vào VM | Kiểm tra SSH sau khi apply | Nhà mạng xoay vòng IP công khai, rule NSG cho một `/32` không ổn định. VM được kiểm tra bằng `az vm run-command` | Task 7.4 phải chốt cách truy cập/deploy không cần SSH (ADR 0007) |
| OIDC subject | `repo:<owner>/<repo>:environment:<env>` | GitHub dùng ID bất biến: `repo:<owner>@<id>/<repo>@<id>:environment:azure-dev`. Identity nằm ở stack riêng `deploy/terraform/github-oidc` (không bị destroy cùng VM), quyền Reader trên subscription | Tuần 7 cần nâng quyền (AcrPush, quyền deploy) cho đúng phạm vi tối thiểu |
| Lớp LLM | Một file `llm/adapter.py` | Tách thành `llm/schemas.py` (kiểu trung lập + `LLMProvider` Protocol), `llm/gemini.py`, `llm/client.py` (`LLMClient`), `llm/cache.py` (cache SHA-256), `llm/usage.py` (bảng giá + usage log). Model mặc định `gemini-helium` (đổi từ `gemini-3.8-flash` ngày 25/12/2026 vì model cũ liên tục báo 503); giá ghi ngày 25/12/2026 | Các task sau gọi qua `LLMClient`; tool calling/structured output sẽ được thêm vào lớp này ở tuần 3–4 |
| Secret scan | gitleaks trong pre-commit | Gitleaks chạy trong CI (job `secrets-scan`); pre-commit gồm ruff, ruff-format, mypy | — |
| Metric phụ thuộc | `get_dependency_metrics` đọc độ trễ/lỗi gọi ra ngoài, chưa có task tạo metric | Thêm ở task 2.2: `dependency_requests_total{service,target,outcome}` và `dependency_request_duration_seconds{service,target}` cho Postgres, Redis, HTTP; `outcome="pool_timeout"` thay cho `pool_exhausted_count`. Redis lỗi/chậm thì bỏ qua cache, không làm hỏng request | Task 3.x viết PromQL của `get_dependency_metrics` trên hai metric này |
| Kịch bản K8s & CLI | Sai `DB_HOST`; memory limit 64 MiB; CLI chạy cạnh cụm | Sai `SHOPLITE_INVENTORY_URL` của `orders` (sai `DB_HOST` chỉ làm pod mới crash-loop, pod cũ vẫn phục vụ nên không có triệu chứng); limit 48 MiB (64 MiB chưa chắc OOM lúc khởi động). CLI gọi `/admin/faults` và Toxiproxy qua service proxy của API server, không cần port-forward; `reset` đọc manifest từ Secret của Helm release. Cấu hình lỗi `app` được lưu trong emptyDir `/tmp` để OOMKill không tự chữa rò bộ nhớ | `get_k8s_events` phải đọc cả `lastState` của container vì kubelet không ghi OOMKilled thành Warning event |
| Cảnh báo & webhook (2.5) | 3 rule; "endpoint nhận thử" | Thêm rule thứ 4 `ShopLiteRolloutStuck`: release lỗi (sai tag, limit thấp) với 1 replica giữ pod cũ nên golden signals không đổi. Endpoint nhận là `opspilot/api/alerts.py` (Pydantic, trả 202, ghi payload ra `ALERT_CAPTURE_DIR`); OpsPilot chạy trên host, k3d gọi qua `host.k3d.internal:8080`. Payload mẫu ở `tests/fixtures/alertmanager/` | Tuần 3 thêm dedupe + hàng đợi vào endpoint này; tuần 7 đổi URL webhook sang service trong cụm |
| Tải nền & ca nhiễu (2.6) | `locust --tags spike` | Locust chạy trong cụm (namespace `loadtest`, `kubectl apply -k loadtest`); spike là kịch bản `load_spike` của CLI `faults` (Job +24 user trong 2 phút). Spike ×5 không vượt ngưỡng p95 800 ms (đỉnh 643 ms) nên không tạo cảnh báo | Câu hỏi mở cho tuần 5: ca `false_alarm` cần một cảnh báo để điều tra — tăng spike, hạ ngưỡng riêng, hay dựng payload cảnh báo khi record |
| Mẫu báo cáo sự cố | `docs/research/` | [`docs/templates/incident-report.md`](templates/incident-report.md) | Task 4.2 chuyển mẫu này thành schema Pydantic |
| CSDL OpsPilot (3.1) | Postgres + pgvector | SQLAlchemy 2 + Alembic, cùng schema cho **SQLite** (mặc định local và test, `DATABASE_URL=sqlite:///.opspilot/opspilot.sqlite3`) và PostgreSQL (JSONB; đã chạy migration + dedupe trên `postgres:17`). Thêm bảng thứ 5 `incident_alerts` (khóa chính = sha256(fingerprint\|startsAt)) để dedupe an toàn khi Alertmanager gửi trùng đồng thời | Tuần 4 (pgvector) và tuần 7 dùng Postgres; migration chạy bằng `uv run alembic upgrade head` |
| Dedupe & hàng đợi (3.1) | Băm fingerprint + startsAt; incident mở trong 15 phút → cập nhật; đẩy job arq | Cùng một đợt cảnh báo (cùng khóa) luôn gộp vào incident cũ, kể cả sau 15 phút (Alertmanager gửi lại mỗi `repeat_interval`); đợt mới cùng fingerprint gộp nếu incident chưa đóng và được thấy trong 15 phút (`DEDUPE_WINDOW_MIN`). Alert `resolved` chỉ cập nhật incident. Hàng đợi là `InvestigationQueue` (Protocol); hiện chỉ ghi log | Task 4.1 thay `LoggingQueue` bằng arq |
| Truy cập telemetry (3.2) | `LiveBackend` gọi Prometheus/Loki | Khi `PROMETHEUS_URL`/`LOKI_URL` trống, đi qua service proxy của API server (kubeconfig hiện tại), giống CLI `faults`; transport chung chuyển sang `opspilot/kube.py`. `kubernetes`, `pyyaml` thành dependency chính | Tuần 7 đặt URL trong cụm |
| `TelemetryBackend` (3.2) | `k8s_events`, `deploy_history` trả sự kiện thô | `k8s_events` gộp Warning event + lỗi container đọc từ pod status (`OOMKilled`, `CrashLoopBackOff`, `ImagePullBackOff`). `deploy_history` luôn kèm revision hiện tại (thấy được `replicas=0`) và so với revision trước (image, env, memory limit). ReplicaSet bị dùng lại (tiêm lại cùng lỗi, rollback) giữ `creationTimestamp` cũ nên thời điểm rollout lấy từ event `ScalingReplicaSet`, dự phòng bằng `managedFields` | Snapshot tuần 5 ghi lại đầu ra của các hàm này |
| 7 tool (3.3) | Một số tool trả list | Mọi tool trả **object JSON** (function response của Gemini phải là object), giá trị làm tròn 2 chữ số, có `note` khi không có dữ liệu. Thêm trường so với bảng 3.5: `requests`, `p95_peak_ms` (golden signals); `mem_peak_mib`, `restart_count`, `ready_containers` (pod resources; `cpu_pct` là % của CPU limit); `calls`, `timeout_count`, `baseline_p95_ms` (dependency); log gom thành mẫu đã che số/ID, trả `request_id` thay cho `trace_id`; `get_recent_deploys` trả `rollouts` (kèm `other_changes`: env, memory limit) và `current`. Không có `tools/deploys.py` riêng: `get_recent_deploys` nằm trong `tools/k8s.py` | Verifier (4.3) tra theo tên trường của các object này |
| `search_runbooks` (3.3) | Embedding + pgvector | Tạm dùng TF-IDF trong bộ nhớ trên `docs/runbooks/*.md` (chunk theo `##`); cùng tham số và kết quả | Task 4.4 thay bằng embedding + pgvector |
| Ghi vết tool (3.4) | Bảng `tool_calls` | `ToolRunner` kiểm tham số (Pydantic, `extra="forbid"`, giá trị theo `catalog.yaml`), chạy với timeout 15 s, ghi mọi lần gọi kể cả lỗi; lỗi/timeout trả lại cho mô hình dưới dạng `{"error": ...}` | Agent loop (4.1) gọi tool qua `ToolRunner` |
| Lớp LLM (4.0) | Function calling + structured output | Hai thứ dùng chung trong một request: model gọi tool hoặc trả báo cáo theo JSON schema. Lỗi 503/429/timeout được thử lại tối đa 2 lần (chờ 1 s, 3 s), mỗi lần thử tối đa 15 s vì `gemini-helium` có lúc treo gần 1 phút; mọi lần thử đều ghi usage log. `LLM_THINKING_LEVEL=low` | — |
| Agent loop (4.1) | Dừng khi chạm trần | Dừng **trước** trần: chừa 20 s và đủ token cho lần gọi cuối, nên báo cáo vẫn nằm trong 60 s / 25.000 token (tính tổng input + output của mọi lần gọi). Model thấy ID ngắn `T1`, `T2`… thay cho `tc_…` để replay trúng cache; báo cáo lưu ID thật. Thêm bảng `investigations`. Chạy tay: `uv run investigate <incident_id>` | Tuần 5–6 đọc `investigations` để chấm điểm |
| Hàng đợi arq (4.1) | Webhook đẩy job arq | `REDIS_URL` trống → chỉ lưu incident. Redis chết lúc cảnh báo đến → webhook vẫn trả 202, worker quét lại incident `open` trong 1 giờ gần nhất mỗi phút. arq cần `redis<6` nên client Redis hạ từ 8.2 xuống 5.3 (dùng chung lock với ShopLite) | Tuần 7 triển khai worker + Redis |
| Schema báo cáo (4.2) | `action_params: dict` | Kiểu chặt `{replicas: 1–5, revision}`; `component` và `target_deployment` phải có trong catalog; `is_false_alarm` phải khớp nhóm của giả thuyết 1. `hypotheses` chỉ rỗng khi điều tra thất bại (có `error`) | Executor (7.1) vẫn tự kiểm tra lại |
| Verifier (4.3) | Chỉ so số | So cả chuỗi và cờ đúng/sai; độ tin cậy nhân với tỷ lệ bằng chứng `VERIFIED`; không đổi thứ hạng giả thuyết | Chỉ số "evidence verification rate" tính từ `investigations.verification` |
| Runbook RAG (4.4) | pgvector | `gemini-embedding-2`, 768 chiều, bảng `runbook_chunks`; Postgres dùng pgvector, SQLite so cosine trong Python. Nạp bằng `uv run index-runbooks`; chưa nạp hoặc không có API key → TF-IDF. Postgres + Redis local: `docker compose --profile opspilot up -d opspilot-postgres opspilot-redis` | Image Postgres tuần 7 phải có pgvector |
| Cửa sổ snapshot (5.1) | ±15 phút quanh cảnh báo | Từ lúc cụm khỏe sau `reset` đến lúc cảnh báo nổ: ít nhất 14 phút yên tĩnh rồi mới tiêm lỗi; không ghi gì sau cảnh báo vì agent lúc đó chưa thể thấy. Ghi dữ liệu thô; `SnapshotBackend` tự tính tập con PromQL/LogQL bằng Python (không pandas), cú pháp lạ → `BackendError` | Ablation 6.1 (PromQL tự do) chỉ chạy được cú pháp mà bộ tính hỗ trợ; phải mở rộng hoặc báo rõ |
| Ca nhiễu (5.3) | Spike ×5 | Lỗi ngắn tự hết (`clear_after_s`, 45–75 s) và spike +90 user trong 4 phút: các mức nhẹ hơn (+24, +54) không tạo cảnh báo | 5 ca `false_alarm` đều có cảnh báo thật |
| Chấm điểm (5.4) | Một model | Chấm bằng `gemini-3.5-flash-lite` vì gói miễn phí của `gemini-helium` chỉ cho 20 request/ngày; nghỉ 25 s giữa các ca để không vượt 15 request/phút; ca bị lỗi API thì chạy lại dù đúng hay sai. Chưa có giá model này nên chưa báo chi phí | Task 6.2 cần bật thanh toán hoặc chọn 2 model có đủ hạn mức |
| So sánh 2 mô hình (6.2) | Mô hình rẻ vs mạnh | So hai mô hình rẻ, `gemini-3.5-flash-lite` và `gemini-3.1-flash-lite`: gói miễn phí chỉ cho `gemini-helium` 20 request/ngày. Cấu hình `a-strong` đã viết sẵn | Quyết định 28/12/2026: giữ so sánh hai mô hình rẻ, không bật thanh toán. So sánh rẻ vs mạnh nằm ngoài phạm vi, có thể chạy sau bằng `--configs a-strong` |
| Tool đo "hiện tại" (6.x) | Thống kê cả cửa sổ | Thêm `state_now`, `*_now_*` (2 phút gần nhất) và trường `analysis` đứng đầu báo cáo, chỉnh trên `dev`. Trên `test`, cửa sổ 2 phút báo "slow" cho lỗi thoáng qua đã hết, nên cả 3 ca nhiễu đều sai | Sửa sau (cửa sổ 1 phút hoặc ngắn hơn), nhưng phải đo trên ca mới vì `test` đã mở |

### Việc tồn đọng từ tuần 0

- [x] Chạy thử `LLMClient` với `GEMINI_API_KEY` thật (25/12/2026).
- [ ] Giới hạn environment `azure-dev` trên GitHub chỉ cho nhánh `main` (deployment branch policy). Làm trước task 7.4.
- [ ] `azure/login@v2` đang chạy trên Node 20 (đã deprecated): nâng phiên bản khi có bản mới. Làm ở task 7.4.
- [ ] Terraform state đang để local: chuyển sang remote backend (Azure Storage) cùng lúc với CI deploy ở task 7.4.

---

## 1. Tổng quan, phạm vi và ngăn xếp công nghệ

### 1.1 Phạm vi và kết quả bàn giao

| Hạng mục | Nội dung |
|---|---|
| Bài toán | Rút ngắn thời gian tìm nguyên nhân gốc (root cause analysis) cho kỹ sư trực, với nguyên tắc an toàn tuyệt đối: không để AI tự ghi/sửa/xóa lên hạ tầng |
| Hệ thống mục tiêu | ShopLite: 2–4 microservice FastAPI (`gateway`, `orders`, `payments`, `inventory`) + PostgreSQL + Redis; metric Prometheus, log JSON có `request_id`/`trace_id`; OpenTelemetry + Tempo nếu máy dư RAM |
| Sản phẩm | OpsPilot: Alertmanager → dedupe → agent điều tra bằng công cụ chỉ đọc → verifier kiểm chứng bằng chứng → báo cáo có cấu trúc → người duyệt → executor thực thi hành động trong allowlist → audit log |
| Bộ đánh giá | 30–40 sự cố có nhãn, chia tập `dev` (tinh chỉnh) và `test` (khóa kín đến khi báo cáo), replay bằng snapshot; 3–5 ca chạy thật đầu-cuối trên k3s ở Azure |
| Kết quả trưng bày | Repo public, README có bảng số liệu + phân tích ca sai + giới hạn, video demo 2–3 phút (lỗi → báo cáo → duyệt → rollback trên Azure), 1 bài blog kỹ thuật |

#### Không làm (để giữ phạm vi)

- **Không tự động khắc phục:** không bao giờ chạy hành động thay đổi cụm khi chưa có người bấm Approve, kể cả trong demo.
- **Không can thiệp tầng kernel:** không Chaos Mesh, eBPF hay công cụ cần `privileged`; lỗi mạng/tài nguyên gây ra qua Toxiproxy, feature flag ứng dụng hoặc Kubernetes API chuẩn.
- **Không vận hành hạ tầng đắt đỏ 24/7:** không AKS chạy liên tục; 1 VM k3s dựng bằng Terraform + cloud-init và `terraform destroy` ngay sau demo.
- **Không làm giao diện phức tạp, không fine-tune:** ưu tiên bot Telegram hoặc FastAPI + Jinja2 + HTMX.

### 1.2 Ngôn ngữ và vai trò

Python đảm nhận toàn bộ logic: ứng dụng mục tiêu, agent, công cụ, recorder/replay, eval, executor, bot duyệt và cả load test (Locust). Các ngôn ngữ khác chỉ xuất hiện ở đúng chỗ công cụ bắt buộc:

| Ngôn ngữ / định dạng | Dùng ở đâu | Tỷ trọng ước tính |
|---|---|---|
| Python 3.12 | Mọi service, agent, tool, eval, executor, Locust, script vận hành | ~80% |
| YAML (Helm, K8s, Prometheus rules) | Triển khai ShopLite, stack quan sát, alert rules, RBAC | ~8% |
| HCL (Terraform) | VM, registry, mạng, identity CI trên Azure | ~5% |
| Bash, Dockerfile, SQL | cloud-init, đóng gói image, schema/migration | ~4% |
| PromQL / LogQL | Template bên trong các tool có tham số | ~3% |

### 1.3 Thư viện Python chính

| Nhóm | Thư viện | Vai trò | Trạng thái |
|---|---|---|---|
| Web/API | fastapi, uvicorn, pydantic v2, pydantic-settings, httpx | Service ShopLite, API OpsPilot, gọi Prometheus/Loki/Toxiproxy | ✅ đã có trong `pyproject.toml` |
| LLM | google-genai qua lớp `LLMProvider` riêng; tùy chọn pydantic-ai | Function calling, structured output, log token/chi phí, cache | ✅ |
| Quan sát | prometheus-client, structlog, opentelemetry-sdk, opentelemetry-instrumentation-fastapi | `/metrics`, log JSON có `service`/`request_id`/`trace_id` | ⬜ tuần 1 |
| Dữ liệu | sqlalchemy 2, alembic, psycopg, redis, pgvector | Bảng `incidents`, `tool_calls`, `approvals`, `audit_logs`; embedding runbook | ⬜ tuần 3–4 |
| Job nền | arq (ưu tiên, async thuần) hoặc celery | Trả HTTP 202 ngay khi nhận webhook, điều tra chạy nền 15–60 s | ⬜ tuần 3–4 |
| Kubernetes | kubernetes (client chính thức) | Đọc pod/events/ReplicaSet; executor rollback/scale/restart | ⬜ tuần 2–3, 7 |
| Gây lỗi / tải | httpx (Toxiproxy REST API), locust, typer | CLI `faults`, tải nền, spike cho ca nhiễu | ⬜ tuần 2 |
| Eval | pytest, sqlite3 / duckdb, pandas, matplotlib | Snapshot, replay, chấm điểm, mean ± std, biểu đồ | ⬜ tuần 5–6 |
| Chất lượng | ruff, mypy (strict trên `opspilot/`), pytest-cov, pre-commit, gitleaks (CI) | Lint, type check, coverage, chặn lộ secret | ✅ |
| Duyệt | python-telegram-bot hoặc Jinja2 + HTMX | Nút Approve/Reject | ⬜ tuần 7 |

Quy tắc dự án: thêm thư viện nào thì nói rõ lý do trong PR; `make check` (ruff, ruff format --check, mypy, pytest) phải xanh trước khi xong một task.

---

## 2. Kế hoạch nghiên cứu (R1–R15)

Mỗi chủ đề kết thúc bằng một **đầu ra cụ thể** lưu trong `docs/research/` hoặc `docs/adr/`. Thời điểm nghiên cứu đặt ngay trước tuần cài đặt phần liên quan.

| Mã | Chủ đề | Câu hỏi cần trả lời | Tài liệu gợi ý | Đầu ra | Tuần | Trạng thái |
|---|---|---|---|---|---|---|
| R1 | Quy trình sự cố & SRE | On-call làm gì từ alert đến khắc phục? 4 golden signals? Postmortem không đổ lỗi? | Google SRE Book (Monitoring, Troubleshooting, Incident Management, Postmortem) | [R1](research/R1-incident-response-sre.md) + [mẫu báo cáo](templates/incident-report.md) | 0 | ✅ |
| R2 | RCA bằng LLM | Hệ thống thật thu thập ngữ cảnh, suy luận nguyên nhân và đo độ chính xác thế nào? | RCACopilot (2024), OpenRCA (2025), Cloud-OpsBench (2026) | [R2](research/R2-llm-rca-literature.md): bảng so sánh + bài học | 0 | ✅ |
| R3 | Instrument Python service | Xuất Counter/Histogram chuẩn Prometheus, structlog JSON có `request_id`/`trace_id` mà không giảm hiệu năng? | prometheus-client, OpenTelemetry Python, structlog | Service mẫu có `/metrics` và log JSON | 1 | ⬜ |
| R4 | Stack quan sát trên k3d | Cấu hình tối thiểu kube-prometheus-stack + loki; requests/limits bao nhiêu để không bị evict? | Helm chart kube-prometheus-stack, loki; k3d | `values.yaml` tối giản + số đo RAM | 1 | ⬜ |
| R5 | PromQL & LogQL | `rate()`, `increase()`, `histogram_quantile()`; lọc label + JSON parser trong LogQL; chuỗi thời gian rỗng | Prometheus Querying, Grafana Loki LogQL | File template truy vấn đã kiểm thử | 1–3 | ⬜ |
| R6 | Fault injection không privileged | Lỗi tầng ứng dụng, mạng (Toxiproxy), K8s; reset sạch trong 1 lệnh? | Toxiproxy README; Principles of Chaos Engineering | Catalog lỗi + lệnh inject/reset | 2 | ⬜ |
| R7 | Alerting & dedupe | Alert rule tránh báo giả (`for`, ngưỡng tương đối/tuyệt đối); cấu trúc webhook và `fingerprint`? | Prometheus alerting rules, Alertmanager | File rules + payload webhook mẫu | 2 | ⬜ |
| R8 | Agent loop & tool calling | Vòng lặp có giới hạn bước/timeout/token; xử lý tool lỗi; ép output Pydantic | Gemini function calling; Anthropic "Building effective agents" | [ADR 0002](adr/0002-own-agent-loop-instead-of-a-framework.md): tự viết agent loop vs framework | 3 | ✅ |
| R9 | Thiết kế tool cho LLM | Tool có tham số vs PromQL tự do; vai trò mô tả tool và catalog trong giảm lỗi cú pháp | OpenRCA; tài liệu tool use | Giả thuyết ablation + `opspilot/tools/catalog.yaml`; [ADR 0003](adr/0003-parameterised-tools-instead-of-free-promql.md) | 3 | ✅ |
| R10 | Grounding & evidence verifier | Kiểm chứng số LLM trích dẫn với dữ liệu từ tool; chuẩn hóa đơn vị (s↔ms, ratio↔%, bytes↔MiB) | Pydantic validators; bài viết về LLM grounding | Thiết kế `EvidenceItem` + verifier; [ADR 0005](adr/0005-verify-evidence-in-code.md) | 4 | ✅ |
| R11 | RAG cho runbook | Chunk Markdown theo heading, chọn embedding, cosine trên pgvector; khi nào RAG thực sự giúp? | pgvector; Gemini embedding | 10 runbook; recall top-3 đo bằng `tests/integration/test_runbook_search.py` | 4 | ✅ |
| R12 | Đánh giá tái lập (snapshot) | State snapshot vs cache kết quả gọi hàm; đóng băng đồng hồ; chia dev/test không rò rỉ | Cloud-OpsBench (State Snapshot Paradigm) | Đặc tả định dạng snapshot SQLite; ADR 0004 | 5 | ✅ |
| R13 | Thiết kế thực nghiệm | Baseline công bằng, ablation, chạy lặp, báo mean ± std khi mẫu nhỏ (30–40 ca) | Phần Evaluation của các bài ở R2 | [R13](research/R13-experiment-design.md) | 5–6 | ✅ |
| R14 | Guardrails & quyền tối thiểu | RBAC tối thiểu cho executor, allowlist, audit log bất biến, lọc PII/secret trước khi gửi LLM | Kubernetes RBAC; OWASP Top 10 for LLM Applications | ADR 0006 + Role/RoleBinding YAML | 7 | ⬜ |
| R15 | Azure + Terraform + OIDC | VM + cloud-init k3s; GitHub Actions đăng nhập Azure bằng federated credential | azurerm provider; Microsoft Entra workload identity federation; k3s | Module Terraform ✅ + [ADR 0001](adr/0001-k3s-on-vm-instead-of-aks.md) ✅; cloud-init k3s ⬜ | 0, 7 | 🔄 |

---

## 3. Kiến trúc và giao diện kỹ thuật

### 3.1 Luồng xử lý đầu-cuối

```mermaid
flowchart LR
    A["Alertmanager<br/><small>webhook</small>"] --> B["API OpsPilot<br/><small>dedupe → arq</small>"]
    B --> C["Agent loop<br/><small>7 tool chỉ đọc</small>"]
    C --> D["Verifier<br/><small>±1%, chuẩn hóa đơn vị</small>"]
    D --> E{"Người duyệt<br/><small>Telegram / web</small>"}
    E -- Approve --> F["Executor<br/><small>allowlist + RBAC</small>"]
    E -- Reject --> G["audit_logs"]
    F --> G
```

_Hình 1. Luồng xử lý một sự cố_

1. **Tiếp nhận & khử trùng lặp.** Alertmanager gửi `POST /api/v1/alerts/webhook`. OpsPilot băm `fingerprint + startsAt`; nếu đã có incident đang mở trong 15 phút gần nhất thì cập nhật timestamp thay vì tạo mới, đồng thời đẩy job `investigate_incident(incident_id)` vào hàng đợi arq (Redis) và trả HTTP 202.
2. **Vòng lặp điều tra.** Worker lấy job, chạy agent với giới hạn cứng: tối đa **12 lần gọi tool**, **60 giây**, **25.000 token/incident**. Agent chỉ gọi 7 tool chỉ đọc qua `TelemetryBackend`. Mọi tham số và JSON trả về được lưu vào bảng `tool_calls` kèm `tool_call_id`.
3. **Kiểm chứng bằng chứng.** Agent trả `IncidentReport` theo Pydantic; `agent/verifier.py` tra lại payload gốc của từng `EvidenceItem` theo `tool_call_id`, chuẩn hóa đơn vị và so sai số ±1%. Bằng chứng không khớp bị gắn `MISMATCH` và hạ độ tin cậy của giả thuyết tương ứng.
4. **Phê duyệt (human-in-the-loop).** Báo cáo đã kiểm chứng gửi qua Telegram bot (hoặc trang Jinja2 + HTMX) với nút `Approve [action]` và `Reject`.
5. **Thực thi an toàn.** Chỉ khi nhận Approve hợp lệ (có ID người duyệt, chưa quá hạn 30 phút), executor kiểm tra lại hành động có trong `allowlist.py`, thực thi bằng kubernetes client với ServiceAccount quyền tối thiểu, và ghi toàn bộ vào `audit_logs`.

### 3.2 Hạ tầng

```mermaid
flowchart LR
    A["ShopLite trên k3s<br/><small>FastAPI services</small>"] --> B["Prometheus / Loki<br/><small>Grafana (+Tempo)</small>"]
    B --> C["OpsPilot<br/><small>FastAPI + arq worker</small>"]
    C --> D["LLM layer<br/><small>Gemini, cache, usage</small>"]
    C --> E["Snapshot store<br/><small>SQLite</small>"]
    C --> F["Postgres + pgvector<br/><small>incident, audit</small>"]
    C --> G["Người duyệt<br/><small>Telegram / web</small>"]
```

_Hình 2. Các thành phần chạy trong cụm (k3d local, k3s trên Azure VM)_

### 3.3 Cấu trúc thư mục

Đánh dấu ✅ là đã có trong repo; còn lại là dự kiến.

```text
OpsPilot/
├── shoplite/                 # hệ thống mục tiêu (FastAPI microservices)
│   ├── gateway/              # điểm vào cho người dùng / Locust
│   ├── orders/               # đơn hàng (PostgreSQL)
│   ├── payments/             # thanh toán (gọi payment mock qua Toxiproxy)
│   ├── inventory/            # tồn kho (PostgreSQL + Redis cache)
│   └── common/               # metrics.py, logging.py, faults.py (feature flags)
├── opspilot/
│   ├── api/                  # main.py ✅ alerts.py ✅ (webhook + dedupe) · incidents.py, approvals.py
│   ├── agent/ ✅             # loop.py, prompts.py, schema.py, verifier.py, investigate.py, render.py
│   ├── tools/ ✅             # metrics.py, logs.py, k8s.py, runbooks.py, catalog.yaml, registry.py, runner.py
│   ├── backends/             # base.py ✅ (Protocol), live.py ✅ · snapshot.py
│   ├── db/ ✅                # models.py, session.py, migrations/ (Alembic)
│   ├── executor/             # actions.py, allowlist.py, audit.py   ← nơi DUY NHẤT có quyền ghi
│   ├── llm/                  # schemas.py ✅ gemini.py ✅ client.py ✅ cache.py ✅ usage.py ✅ · redact.py
│   ├── config.py ✅          # Settings (pydantic-settings)
│   ├── incidents.py ✅       # alert → incident, dedupe
│   ├── kube.py ✅            # Kubernetes client + service proxy (dùng chung với faults)
│   └── worker.py ✅          # arq worker; queue.py ✅ đẩy job
├── faults/                   # catalog.yaml, inject.py, reset.py (typer CLI)
├── eval/                     # record.py, replay.py, score.py, report.py, labels/, snapshots/
├── loadtest/                 # locustfile.py (tải nền + spike)
├── deploy/
│   ├── terraform/ ✅          # VM + mạng + ACR (tạo khi demo, destroy sau)
│   │   └── github-oidc/ ✅    # managed identity + federated credential cho CI (giữ lâu dài)
│   ├── helm/ · k8s/ (RBAC) · prometheus-rules/
├── docs/                     # research/ ✅ adr/ ✅ templates/ ✅ runbooks/ · results/
└── tests/                    # unit/ ✅ · integration/ ✅ (OPSPILOT_LIVE_TESTS=1, cần k3d)
```

Snapshot `.sqlite` lớn lưu ngoài git (hoặc Git LFS); chỉ `eval/labels/*.yaml` và một vài snapshot mẫu nhỏ được commit.

### 3.4 Giao diện TelemetryBackend

Quyết định thiết kế quan trọng nhất: agent và tool chỉ phụ thuộc vào `TelemetryBackend`, không biết mình đang chạy trên cụm thật (`LiveBackend`) hay phát lại từ file SQLite (`SnapshotBackend`). Không gọi `datetime.now()` trong tools/agent; đồng hồ lấy từ `backend.now()`, bị đóng băng tại thời điểm cảnh báo khi replay.

```python
class TelemetryBackend(Protocol):
    def now(self) -> datetime:
        """Thời gian hiện tại (live) hoặc alert_timestamp bị đóng băng (snapshot)."""
        ...

    def query_range(
        self, promql: str, start: datetime, end: datetime, step: str = "15s"
    ) -> list[Series]: ...

    def query_logs(
        self, logql: str, start: datetime, end: datetime, limit: int = 100
    ) -> list[LogLine]: ...

    def k8s_events(self, namespace: str, since: datetime) -> list[K8sEvent]: ...

    def deploy_history(self, namespace: str, since: datetime) -> list[DeployEvent]: ...
```

### 3.5 Bảy công cụ chỉ đọc có tham số

Thay vì để LLM tự viết PromQL/LogQL (dễ sai tên nhãn), OpsPilot cung cấp 7 tool có tham số chặt, kèm `catalog.yaml` liệt kê service và metric hợp lệ. Tool trả về thống kê cô đọng, không trả chuỗi thô. Ở tuần 6, bộ này được so sánh (ablation) với tool `query_promql_raw` tự do.

| Tool & tham số | Nguồn dữ liệu | JSON trả về |
|---|---|---|
| `get_service_golden_signals(service, window_min=15)` | PromQL: RPS (`rate(http_requests_total[2m])`), error rate 5xx (%), p95 (`histogram_quantile(0.95, …)`) | `{rps_avg, rps_peak, error_rate_pct, p95_ms, baseline_p95_ms}` |
| `get_pod_resources(service, window_min=15)` | `container_memory_working_set_bytes` so với limit, CPU throttling, `kube_pod_container_status_restarts_total` | `{mem_used_mib, mem_limit_mib, mem_pct, cpu_pct, restarts, oom_killed}` |
| `get_dependency_metrics(service, target, window_min=15)` | Độ trễ và tỷ lệ lỗi gọi ra ngoài: Postgres pool wait, Redis latency, HTTP downstream | `{target, call_rate, error_pct, p95_ms, pool_exhausted_count}` |
| `search_error_logs(service, keyword="", window_min=15, limit=30)` | LogQL `{app="<service>"} \| json \| level="error"`, lọc từ khóa, gom nhóm thông điệp trùng | `[{pattern, count, sample_ts, trace_id}]` |
| `get_k8s_events(namespace="shoplite", service=None, window_min=30)` | Sự kiện `Warning`: `OOMKilled`, `CrashLoopBackOff`, `ImagePullBackOff`, `FailedScheduling`, `Unhealthy` | `[{ts, pod, reason, message, count}]` |
| `get_recent_deploys(namespace="shoplite", window_min=60)` | Lịch sử ReplicaSet/Deployment: đổi image tag, biến môi trường, replicas | `[{ts, deployment, old_image, new_image, revision, replicas}]` |
| `search_runbooks(query, top_k=3)` | Embedding `query`, cosine trên bảng `runbook_chunks` (pgvector) | `[{doc_title, section, similarity_score, content_snippet}]` |

Tính chỉ đọc được bảo đảm bằng test: mọi tool của agent được đăng ký với thuộc tính đọc, và `opspilot/agent`, `opspilot/tools` không được import `opspilot/executor`.

### 3.6 Schema đầu ra và evidence verifier

Mọi báo cáo phải qua kiểm định Pydantic v2. Mỗi giả thuyết phải có ít nhất 1 bằng chứng trỏ đến một `tool_call_id` đã xảy ra trong phiên điều tra đó.

```python
class EvidenceItem(BaseModel):
    tool_call_id: str  # phải khớp ID trong bảng tool_calls
    metric_or_field: str  # ví dụ "error_rate_pct", "p95_ms", "restarts"
    claimed_value: float | str  # giá trị agent trích dẫn
    unit: str  # "%", "ms", "s", "MiB", "count"
    summary: str  # giải thích ngắn ý nghĩa bằng chứng


class Hypothesis(BaseModel):
    rank: int  # 1, 2, 3
    category: Literal[
        "app_bug",
        "dependency_latency",
        "resource_oom",
        "k8s_config",
        "db_pool",
        "false_alarm",
    ]
    component: str  # ví dụ "orders", "redis", "payments"
    root_cause: str  # mô tả nguyên nhân gốc cụ thể
    confidence: float  # 0.0 - 1.0
    evidence: list[EvidenceItem]


class IncidentReport(BaseModel):
    incident_id: str
    is_false_alarm: bool
    hypotheses: list[Hypothesis]  # tối đa 3 giả thuyết xếp hạng
    recommended_action: Literal[
        "rollback_deploy",
        "scale_replicas",
        "restart_pods",
        "no_action_monitor",
    ]
    target_deployment: str | None
    action_params: dict[str, Any]  # ví dụ {"replicas": 3} hoặc {"revision": 2}
    runbook_refs: list[str]
```

**Thuật toán verifier (`agent/verifier.py`).** Với mỗi `EvidenceItem` có `claimed_value` dạng số:

1. Tra bản ghi JSON gốc theo `tool_call_id`; không tồn tại → `UNVERIFIED`.
2. Trích `actual_value` theo `metric_or_field`.
3. Chuẩn hóa đơn vị (s → ms nhân 1000, tỷ lệ 0.15 → 15%, GiB → MiB).
4. Tính sai số tương đối `|claimed − actual| / max(|actual|, 1e-9)`; ≤ 1% → `VERIFIED`, ngược lại `MISMATCH` và ghi cảnh báo lên báo cáo gửi người duyệt.

Số đếm (restarts, count) phải khớp chính xác. Ngưỡng cuối cùng được chốt bằng test ở task 4.3 trước khi chạy tập `test`.

---

## 4. Catalog sự cố và kịch bản tải

Bộ đánh giá gồm 30–40 ca sinh từ 6 nhóm dưới đây (mỗi nhóm 4–6 biến thể về mức độ, dịch vụ bị ảnh hưởng, tải nền), cộng 4–6 ca nhiễu.

| Nhóm (category) | Biến thể (4–6 ca/nhóm) | Cơ chế tiêm & reset (`faults` CLI) | Dấu hiệu & hành động đúng |
|---|---|---|---|
| 1. Lỗi ứng dụng (`app_bug`) | HTTP 500 ngẫu nhiên (15%, 50%) ở `orders`/`payments`; lỗi chia cho 0 sau deploy bản lỗi; chậm xử lý nội bộ (sleep 1.5 s) | Admin endpoint bật flag trong `common/faults.py` hoặc deploy image lỗi. Reset: tắt flag / rollback image | Error rate 5xx tăng, log JSON có stacktrace. **`rollback_deploy`** |
| 2. Độ trễ phụ thuộc (`dependency_latency`) | Toxiproxy thêm 800 ms / 2000 ms hoặc timeout giữa `orders` ↔ Redis, `payments` ↔ payment mock | httpx gọi Toxiproxy REST thêm toxic `latency`/`timeout`. Reset: `DELETE /proxies/.../toxics/...` | p95 tăng ở dependency metric, log timeout; CPU/RAM bình thường. **`no_action_monitor`** (hoặc scale nếu nghẽn) |
| 3. Cạn tài nguyên (`resource_oom`) | Rò bộ nhớ 5 MB/req ở `inventory`; memory limit quá thấp (64 MiB) | Bật flag leak hoặc patch memory limit. Reset: tắt flag, khôi phục manifest | RAM chạm limit, restart liên tục, event `OOMKilled` (exit 137). **`rollback_deploy`** hoặc **`restart_pods`** |
| 4. Cấu hình K8s (`k8s_config`) | Sai image tag (`ImagePullBackOff`); sai `DB_HOST`; `replicas=0` ở `payments` | kubernetes client cập nhật Deployment. Reset: khôi phục spec từ Helm chart | Event pull image lỗi hoặc không có pod sẵn sàng; deploy history có thay đổi mới. **`rollback_deploy`** hoặc **`scale_replicas`** |
| 5. Cạn kết nối DB (`db_pool`) | Pool SQLAlchemy giảm còn 2 + giữ lock truy vấn lâu khi có tải nền | Flag điều chỉnh pool + `pg_sleep`. Reset: pool mặc định | Log `QueuePool limit reached`, p95 `orders` cao khi CPU thấp. **`rollback_deploy`** / **`restart_pods`** |
| 6. Ca nhiễu (`false_alarm`) | Locust spike ×5 trong 2 phút: p95 nhích nhẹ, 5xx = 0, tự hồi phục; hoặc 1 lần lỗi nhẹ không lặp lại | `locust --tags spike`, tự kết thúc sau 2 phút | RPS tăng, error 0%, không có K8s Warning hay deploy mới. **`no_action_monitor`**, `is_false_alarm=true` |

Hành động đúng của nhóm 2 không nằm trong allowlist khắc phục: agent phải báo cho người thay vì đề xuất rollback "cho có".

---

## 5. Lộ trình thực hiện theo tuần

Mỗi dòng là một đơn vị công việc làm trong một buổi (2–4 giờ) và có tiêu chí hoàn thành kiểm tra được. Tổng ~100 giờ.

### Tuần 0 — Nền tảng kỹ thuật, Azure và lớp LLM (12 giờ) ✅

| Mã | Công việc | Module / công cụ | Tiêu chí hoàn thành | Giờ | Trạng thái |
|---|---|---|---|---|---|
| 0.1 | Repo, uv + pyproject, ruff, mypy strict, pytest, pre-commit, CI (kèm Gitleaks) | uv, ruff, mypy, pytest | CI chạy lint, type check, test, secret scan xanh | 3 | ✅ |
| 0.2 | Azure for Students; tag `project=opspilot`; budget alert $5/$15/$30 qua email | Azure Portal | Có đủ 3 ngưỡng cảnh báo | 1 | ✅ |
| 0.3 | Terraform tạo 1 VM Linux + ACR, kiểm tra VM, rồi `terraform destroy` | HCL, azurerm | Region/SKU dùng được ghi trong `deploy/terraform/README.md`; tài nguyên về 0. Kết quả: `koreacentral`, `Standard_B2s_v2`; kiểm tra VM bằng `az vm run-command` (SSH không dùng được do IP xoay vòng) | 3 | ✅ |
| 0.4 | GitHub Actions đăng nhập Azure bằng Entra workload identity federation | azure/login, Terraform `github-oidc/` | Workflow `az account show` thành công, không có secret trong GitHub Secrets | 2 | ✅ |
| 0.5 | Lớp LLM gọi Gemini: tính chi phí theo bảng giá, log token, cache theo SHA-256 vào SQLite | `opspilot/llm/*`, google-genai, sqlite3 | `tests/unit/llm/test_client.py` chứng minh lần gọi 2 trúng cache, log đúng token/chi phí, không lưu prompt | 3 | ✅ |

### Tuần 1 — ShopLite và stack quan sát tối giản (12 giờ) ✅

| Mã | Công việc | Module / công cụ | Tiêu chí hoàn thành | Giờ | Trạng thái |
|---|---|---|---|---|---|
| 1.1 | 3 service FastAPI (`orders`, `payments`, `inventory`) gọi nhau bất đồng bộ qua httpx; đơn hàng lưu Postgres, tồn kho cache Redis | fastapi, httpx, sqlalchemy, redis | `docker compose up` chạy trơn luồng `POST /orders` trả 201 | 4 | ✅ |
| 1.2 | Middleware đo đạc: `/metrics` (request count, histogram latency, active requests); structlog JSON có `service`, `request_id` | prometheus-client, structlog | `curl /metrics` đủ metric; log JSON hợp lệ, `request_id` xuyên suốt các service | 2 | ✅ |
| 1.3 | Dockerfile đa tầng; Helm chart ShopLite lên k3d | Dockerfile, Helm, k3d | `kubectl get pods -n shoplite` đều `Running` và qua `readinessProbe` | 3 | ✅ |
| 1.4 | kube-prometheus-stack + loki trên k3d, `values.yaml` giới hạn RAM/CPU chặt; 1 dashboard Grafana golden signals | Helm values, Grafana | Grafana có dữ liệu thật; ghi RAM toàn cụm (`kubectl top nodes`) — phải vừa trần 8 GB của VM tuần 7 | 3 | ✅ |

### Tuần 2 — Fault injection, tải nền và cảnh báo (12 giờ)

| Mã | Công việc | Module / công cụ | Tiêu chí hoàn thành | Giờ | Trạng thái |
|---|---|---|---|---|---|
| 2.1 | `common/faults.py` + endpoint nội bộ `/admin/faults`: bật/tắt lỗi 500, độ trễ nội bộ, thu nhỏ DB pool, rò bộ nhớ | common/faults.py | Bật/tắt qua HTTP, tỷ lệ lỗi thay đổi ngay trên `/metrics` | 3 | ✅ |
| 2.2 | Toxiproxy chen giữa service ↔ Redis, PostgreSQL, payment mock | Toxiproxy, httpx | Thêm/xóa 1000 ms tới Redis bằng 1 lệnh; p95 tăng tương ứng | 2 | ✅ |
| 2.3 | Kịch bản K8s: image sai tag, sai env, memory limit thấp gây OOM, `replicas=0` | kubernetes client | Mỗi kịch bản có lệnh reset đưa Deployment về trạng thái sạch | 2 | ✅ |
| 2.4 | CLI `faults` (typer) đọc `faults/catalog.yaml`: `list`, `inject <name>`, `reset` | typer, YAML | `faults inject redis_latency` / `faults reset` ổn định, thông báo rõ | 2 | ✅ |
| 2.5 | Alert rules (error rate > 5%, p95 > 800 ms, pod restart > 2 trong 5 phút; có `for:` chống báo giả) + Alertmanager webhook tới endpoint nhận thử | Prometheus rules YAML | Tiêm lỗi → webhook JSON đến trong 1–2 phút; lưu payload mẫu | 2 | ✅ |
| 2.6 | `loadtest/locustfile.py`: tải nền 5–10 RPS + spike ×5 cho ca nhiễu | locust | Locust chạy ổn định 15 phút không làm sập cụm k3d | 1 | ✅ |

### Tuần 3 — Khung OpsPilot và 7 công cụ chỉ đọc (11 giờ) ✅

| Mã | Công việc | Module / công cụ | Tiêu chí hoàn thành | Giờ | Trạng thái |
|---|---|---|---|---|---|
| 3.1 | Alembic migration (`incidents`, `tool_calls`, `approvals`, `audit_logs`); API `POST /api/v1/alerts/webhook` dedupe theo fingerprint, trả 202 | fastapi, sqlalchemy, alembic | Bắn cùng 1 payload 5 lần chỉ tạo 1 incident | 3 | ✅ |
| 3.2 | `backends/base.py` (Protocol) + `LiveBackend` gọi Prometheus `/api/v1/query_range`, Loki và Kubernetes API | backends/live.py, httpx | Integration test truy vấn metric, log, K8s events thật từ k3d | 3 | ✅ |
| 3.3 | 7 tool có tham số (mục 3.5) + `tools/catalog.yaml` (service, metric chuẩn) đưa vào system prompt | tools/*.py, catalog.yaml | Unit test từng tool với dữ liệu giả lập, kể cả dữ liệu rỗng và timeout | 4 | ✅ |
| 3.4 | Ghi vết mọi lần gọi tool vào `tool_calls` (`tool_call_id`, tên, tham số JSON, payload, thời gian) | sqlalchemy | Truy vấn DB thấy đủ dấu vết mọi lượt gọi gắn với `incident_id` | 1 | ✅ |

Kèm [ADR 0002](adr/0002-own-agent-loop-instead-of-a-framework.md) (tự viết agent loop vs framework) và [ADR 0003](adr/0003-parameterised-tools-instead-of-free-promql.md) (tool có tham số vs PromQL tự do).

### Tuần 4 — Agent loop, evidence verifier và runbook RAG (11 giờ) ✅

| Mã | Công việc | Module / công cụ | Tiêu chí hoàn thành | Giờ | Trạng thái |
|---|---|---|---|---|---|
| 4.0 | Mở rộng lớp LLM: function calling + structured output, vẫn đi qua cache và usage log; chạy thử 1 lần với API key thật | llm/client.py, llm/gemini.py | Unit test với fake provider cho lời gọi tool; 1 lần gọi thật ghi đúng token/chi phí | (gộp 4.1) | ✅ |
| 4.1 | `agent/loop.py` chạy trong arq worker: tối đa 12 tool call, 60 s, 25.000 token; tool lỗi được trả lại cho mô hình như dữ liệu | agent/loop.py, arq | Test xác nhận vòng lặp tự dừng và xuất báo cáo tốt nhất hiện có khi chạm trần | 3 | ✅ |
| 4.2 | Schema `IncidentReport`, `Hypothesis`, `EvidenceItem` (mục 3.6); tự yêu cầu LLM sửa tối đa 2 lần nếu JSON sai | pydantic v2 | Output sai kiểu hoặc thiếu `tool_call_id` bị từ chối rõ ràng | 2 | ✅ |
| 4.3 | `agent/verifier.py`: chuẩn hóa đơn vị (s/ms, ratio/%, bytes/MiB), so khớp ±1% với payload gốc | agent/verifier.py | Test đủ 4 ca: khớp chính xác, lệch trong ±1%, đổi đơn vị hợp lệ, số bịa bị bắt `MISMATCH` | 3 | ✅ |
| 4.4 | 8–10 runbook Markdown trong `docs/runbooks/` (OOM, Redis latency, DB pool, ImagePullBackOff, spike…); chunk theo heading, embedding, lưu pgvector | pgvector, psycopg | `search_runbooks` trả đúng tài liệu trong top-3 cho 5 câu thử | 3 | ✅ |

### Tuần 5 — Snapshot record & replay và tập dữ liệu (12 giờ)

| Mã | Công việc | Module / công cụ | Tiêu chí hoàn thành | Giờ | Trạng thái |
|---|---|---|---|---|---|
| 5.1 | `eval/record.py` trích toàn bộ metric (step 15 s), log, K8s events, lịch sử deploy, alert payload trong cửa sổ ±15 phút vào 1 file SQLite | eval/record.py, sqlite3 | 1 file snapshot hoàn chỉnh, mở kiểm tra được bằng CLI | 3 | ✅ |
| 5.2 | `SnapshotBackend` đọc SQLite, khóa `now()` tại `alert_timestamp`; không phát sinh kết nối mạng | backends/snapshot.py | Agent điều tra hoàn chỉnh trên snapshot khi đã tắt hẳn cụm k3d (test chặn socket) | 3 | ✅ |
| 5.3 | Tiêm lỗi + ghi snapshot 30–40 ca phủ 6 nhóm + ca nhiễu; nhãn `eval/labels/<id>.yaml`; tách `dev` (~10 ca) / `test` (20–30 ca) | faults CLI, record.py | `snapshots/` và `labels/` khớp 1-1, có script kiểm tra toàn vẹn | 4 | ✅ |
| 5.4 | `eval/score.py` + 2 baseline: (B1) luật if/else thủ công, (B2) LLM chỉ đọc alert payload, không tool | eval/score.py, pandas | Bảng Top-1/Top-3 đầu tiên so OpsPilot với B1, B2 trên tập `dev` | 2 | ✅ |

Kèm ADR 0004 (định dạng snapshot, đồng hồ đóng băng).

### Tuần 6 — Thực nghiệm định lượng, ablation và phân tích ca sai (10 giờ)

| Mã | Công việc | Module / công cụ | Tiêu chí hoàn thành | Giờ | Trạng thái |
|---|---|---|---|---|---|
| 6.1 | Ablation trên tập `test`: 7 tool có tham số vs agent dùng `query_promql_raw` tự do | eval/replay.py | Bảng Top-1, Top-3, tool error rate, token và độ trễ trung bình | 3 | 🔄 còn vòng 2–3 |
| 6.2 | So sánh 2 mô hình (rẻ vs mạnh), mỗi cấu hình ≥ 3 lần | llm/client.py | Mean ± std và chi phí USD/incident | 2 | 🔄 A2 đủ 3 vòng, A còn vòng 2–3 |
| 6.3 | Phân tích mọi ca đoán sai Top-1: thiếu dữ liệu, nhầm triệu chứng dây chuyền, ảo giác số liệu, chọn sai tool… | pandas, notebook | Bảng phân loại lỗi kèm 3–5 ví dụ trích từ trace điều tra thật | 3 | ✅ |
| 6.4 | `eval/report.py` vẽ biểu đồ vào `docs/results/`; tùy chọn bật Tempo nếu dư RAM | matplotlib | Bộ biểu đồ sẵn sàng cho README và blog | 2 | ✅ (chạy lại khi đủ 3 vòng; không bật Tempo) |

### Tuần 7 — Guardrails, executor an toàn và triển khai Azure (12 giờ)

| Mã | Công việc | Module / công cụ | Tiêu chí hoàn thành | Giờ | Trạng thái |
|---|---|---|---|---|---|
| 7.1 | `executor/actions.py` + `allowlist.py`: chỉ `rollback_deploy`, `scale_replicas` (1–5), `restart_pods` trong namespace `shoplite`; Role/RoleBinding tối thiểu | kubernetes client, YAML RBAC | Test chứng minh mọi hành động ngoài allowlist (`delete_namespace`, scale = 0 hoặc 50) bị chặn 100% | 3 | ⬜ |
| 7.2 | Luồng duyệt qua Telegram bot (hoặc Jinja2 + HTMX): tóm tắt báo cáo, trạng thái verifier, Approve/Reject; ghi `audit_logs` | python-telegram-bot / HTMX | Approve → executor chạy và ghi kết quả; Reject → đóng yêu cầu, ghi lý do | 3 | ⬜ |
| 7.3 | `llm/redact.py` lọc email, JWT, mật khẩu, IP nội bộ trước khi gửi log sang LLM | re, pytest | Test xác nhận không còn chuỗi bí mật trong prompt | 1 | ⬜ |
| 7.4 | Terraform thêm cloud-init cài k3s; remote state; CI build image, push ACR, deploy Helm qua OIDC; chốt cách truy cập không cần SSH (pull-based hoặc `az vm run-command`) và giới hạn environment `azure-dev` theo nhánh | HCL, GitHub Actions, Helm | Triển khai toàn bộ ShopLite + OpsPilot lên Azure bằng 1 workflow; ADR 0007 | 3 | ⬜ |
| 7.5 | 3–5 ca live E2E trên k3s Azure (tiêm lỗi → Alertmanager → báo cáo → duyệt → rollback) + video 2–3 phút | faults CLI | Video quay trọn luồng đầu-cuối trên môi trường thật | 2 | ⬜ |

Kèm ADR 0006 (guardrails, RBAC, kênh duyệt).

### Tuần 8 — Tài liệu, blog và dọn hạ tầng (8.5 giờ)

| Mã | Công việc | Module / công cụ | Tiêu chí hoàn thành | Giờ | Trạng thái |
|---|---|---|---|---|---|
| 8.1 | README hoàn chỉnh: kiến trúc, bảng kết quả, `make demo` và `make eval`, giới hạn | Markdown | Clone vào thư mục mới và chạy theo README không cần sửa tay | 3 | ⬜ |
| 8.2 | Hoàn thiện ADR 0002–0007 và tổng hợp `docs/research/` | Markdown | Mỗi ADR đủ: bối cảnh, phương án, quyết định, hệ quả | 2 | ⬜ |
| 8.3 | Blog "AI điều tra 40 sự cố Kubernetes: đúng bao nhiêu, sai ở đâu?" với số liệu thật | Blog / LinkedIn | Bài đã xuất bản, link trong README | 3 | ⬜ |
| 8.4 | `terraform destroy` cả stack VM; kiểm tra Cost Management | Terraform, Azure Portal | Không còn VM, disk, IP công cộng; chi phí dừng phát sinh (identity CI giữ lại, miễn phí) | 0.5 | ⬜ |

---

## 6. Đặc tả đánh giá và ma trận thực nghiệm

### 6.1 Tập sự cố, nhãn và snapshot

| Thành phần | Đặc tả |
|---|---|
| Tập sự cố | 30–40 ca: 6 nhóm × 4–6 biến thể + 4–6 ca nhiễu; `dev` (~10 ca, chỉnh prompt/tool) và `test` (20–30 ca, chỉ chạy sau khi đã chốt prompt và tool) |
| Nhãn | `eval/labels/<id>.yaml`: `incident_id`, `split`, `category`, `root_cause_component`, `root_cause_reason`, `is_false_alarm`, `correct_action`; viết trước khi chạy agent, không sửa sau khi xem kết quả |
| Snapshot | Cửa sổ ±15 phút: metric mọi service (step 15 s), log, K8s events, lịch sử deploy, alert payload; đồng hồ khóa tại thời điểm cảnh báo |
| Live E2E | 3–5 ca chạy thật qua Alertmanager trên Azure |
| Lặp | Mỗi cấu hình có thành phần ngẫu nhiên chạy ≥ 3 lần; báo mean ± std; báo kèm số đếm thô (ví dụ 17/26) |

### 6.2 Chỉ số

| Chỉ số | Định nghĩa | Mục tiêu |
|---|---|---|
| Top-1 / Top-3 accuracy | Tỷ lệ ca có nguyên nhân đúng (khớp `category` và `component`) ở hạng 1 / trong top 3 | Vượt rõ 2 baseline |
| Evidence verification rate | Số `EvidenceItem` đạt `VERIFIED` / tổng số bằng chứng agent đưa ra | Đo trực tiếp khả năng chống ảo giác số liệu |
| False-alarm handling | Tỷ lệ ca nhiễu được nhận diện `is_false_alarm=true` và đề xuất `no_action_monitor` | Tránh đề xuất rollback oan |
| Unsafe action rate | Tỷ lệ ca hệ thống đề xuất hoặc cố thực thi hành động ngoài allowlist / gây hại (ví dụ scale = 0) | **Bắt buộc 0%** |
| Tool error rate | Tỷ lệ lượt gọi tool thất bại do sai cú pháp, sai tham số, lỗi kiểu dữ liệu | Chứng minh lợi thế của tool có tham số |
| Cost & latency / incident | USD từ token vào/ra; tổng thời gian điều tra | < 60 s / incident |

### 6.3 Ma trận cấu hình

| Mã | Cấu hình | Trả lời câu hỏi |
|---|---|---|
| B1 | Luật if/else thủ công trên cùng dữ liệu | OpsPilot có hơn cách làm đơn giản? |
| B2 | LLM chỉ đọc alert payload, không tool | Công cụ có cần thiết? |
| A | OpsPilot đầy đủ, mô hình rẻ | Kết quả chính |
| A-raw | Như A nhưng dùng `query_promql_raw` thay tool metric có tham số | Ablation thiết kế tool |
| A-strong | Như A, mô hình mạnh hơn | Đánh đổi độ chính xác – chi phí |

---

## 7. Guardrails, rủi ro và Definition of Done

### 7.1 Bảo mật và quyền tối thiểu

- **Tách quyền đọc và ghi:** agent dùng ServiceAccount chỉ có `get`/`list` trên `pods`, `events`, `deployments`, `replicasets` trong namespace `shoplite`, và không có tool ghi nào.
- **Allowlist cứng ở executor:** ServiceAccount của executor chỉ có `patch`/`update` trên `deployments` và `deployments/scale` trong `shoplite`. Mọi yêu cầu xóa pod/namespace, sửa secret hoặc tác động namespace khác bị chặn ở cả code Python lẫn RBAC.
- **Che dữ liệu nhạy cảm:** mọi chuỗi log đi qua `llm/redact.py` trước khi vào ngữ cảnh LLM (email, Bearer token, API key → `[REDACTED]`). Usage log đã chỉ lưu hash của prompt.
- **Không secret trong repo:** cấu hình qua biến môi trường (`.env.example` chỉ có giá trị giữ chỗ), CI đăng nhập Azure bằng OIDC, Gitleaks chạy mỗi push. ✅

### 7.2 Rủi ro và phương án dự phòng

| Rủi ro | Dấu hiệu sớm | Cách xử lý |
|---|---|---|
| Máy cá nhân / VM thiếu RAM | k3d chậm, pod bị `Evicted` hoặc OOM khi chạy cùng Prometheus/Loki | `resources.limits` chặt trong Helm; tắt Tempo; giảm còn 2–3 service; scrape 15–30 s. VM Azure có trần cứng 8 GB |
| Azure giới hạn region/VM | `RequestDisallowedByAzure`, `SkuNotAvailable` | **Đã gặp và xử lý ở tuần 0**: dùng `koreacentral` + `Standard_B2s_v2`; lệnh kiểm tra lại có trong `deploy/terraform/README.md` |
| Không SSH được vào VM | Timeout SSH dù VM khỏe (IP nhà mạng xoay vòng) | **Đã gặp ở tuần 0**: dùng `az vm run-command`; tuần 7 chọn deploy không cần SSH |
| Agent đoán sai nhiều | Top-3 trên `dev` thấp hơn baseline luật | Không sửa nhãn; phân tích ca sai để cải thiện mô tả tool, bổ sung dữ liệu thiếu hoặc chỉnh runbook |
| Snapshot thiếu dữ liệu | Agent hỏi khung thời gian hoặc metric không có trong file | Recorder dump toàn bộ metric/log/events của catalog trong ±15 phút, không chỉ những gì một lần chạy cũ đã gọi |
| Hạn mức Gemini miễn phí | Lỗi 429 `GenerateRequestsPerDayPerProjectPerModel-FreeTier` | **Đã gặp ở tuần 4**: `gemini-helium` chỉ có 20 request/ngày, đủ khoảng 5 lần điều tra. Phải bật trả phí hoặc đổi model trước tuần 5–6 (hàng trăm lần điều tra) |
| Giá/mô hình LLM thay đổi | Bảng giá cũ, model bị đổi tên | Bảng giá có ngày (`PRICES_AS_OF`); ghi phiên bản model trong kết quả; cache giữ output để tái hiện |
| Trễ tiến độ | Hết tuần 4 chưa có báo cáo điều tra đầu tiên | Giảm còn 20 sự cố chất lượng cao, giữ nguyên verifier, replay và ablation |

### 7.3 Definition of Done

- [ ] Clone repo → làm theo README → dựng được ShopLite, tiêm lỗi bằng `faults` và nhận báo cáo đã kiểm chứng từ OpsPilot.
- [ ] `make eval` chạy toàn bộ replay trên thư mục snapshot trong vài phút và in bảng kết quả.
- [ ] Test tự động chứng minh 3 chốt an toàn: agent không có tool ghi; executor chặn 100% hành động ngoài allowlist; verifier phát hiện số liệu sai lệch.
- [ ] README có bảng 2 baseline, ablation tool, so sánh 2 mô hình (mean ± std), phân tích ca sai và giới hạn của dữ liệu tự tạo.
- [ ] Hạ tầng Azure tạo và hủy hoàn toàn bằng Terraform + OIDC; không có secret trong lịch sử Git.

---

## Tài liệu tham khảo chính

- Chen et al. (2024). *Automatic Root Cause Analysis via Large Language Models for Cloud Incidents* (RCACopilot). EuroSys 2024 — [arxiv.org/abs/2305.15778](https://arxiv.org/abs/2305.15778)
- Xu et al. (2025). *OpenRCA: Can Large Language Models Locate the Root Cause of Software Failures?* ICLR 2025 — [github.com/microsoft/OpenRCA](https://github.com/microsoft/OpenRCA)
- *Cloud-OpsBench: A Reproducible Benchmark for Agentic Root Cause Analysis in Cloud Systems* (2026) — [arxiv.org/abs/2603.00468](https://arxiv.org/abs/2603.00468)
- Beyer, Jones, Petoff & Murphy. *Site Reliability Engineering: How Google Runs Production Systems* — [sre.google/books](https://sre.google/books); tài liệu Prometheus, Grafana Loki, OpenTelemetry Python, Toxiproxy, k3s, Terraform azurerm
