# OpsPilot

AI Incident Copilot cho hệ thống chạy trên Kubernetes — kế hoạch nghiên cứu và thực hiện chi tiết

> **Mục tiêu:** khi hệ thống báo lỗi, agent AI điều tra qua công cụ chỉ đọc, đưa ra nguyên nhân có xếp hạng kèm bằng chứng kiểm chứng được, và đề xuất hành động — mọi hành động phải được người duyệt.

> **Ngôn ngữ chính:** Python 3.12 · **Cloud:** Azure (VM + k3s) · **Thời gian:** tuần 0 + 8 tuần (~10–12 giờ/tuần)

> **Điểm nhấn để phỏng vấn:** evidence kiểm chứng theo số liệu, Snapshot Record & Replay, ablation tool có tham số vs PromQL tự do

_Dự án 1/2 · Người đọc: AnhSangNguyen0102 · Ngày lập: 13/12/2026_

---

## 1. Tổng quan

### Phạm vi và kết quả cần đạt

| Hạng mục | Nội dung |
|---|---|
| Bài toán | Rút ngắn thời gian tìm nguyên nhân sự cố (root cause analysis) cho kỹ sư trực, nhưng không để AI tự ý thao tác lên hệ thống |
| Hệ thống mục tiêu | ShopLite: 2–4 microservice FastAPI + PostgreSQL + Redis, có metric/log (trace thêm sau) |
| Sản phẩm | OpsPilot: nhận cảnh báo → điều tra → báo cáo có cấu trúc → người duyệt → executor thực thi hành động trong allowlist |
| Bộ đánh giá | 30–40 sự cố có nhãn, chạy lại bằng snapshot; 3–5 ca chạy thật đầu-cuối trên Azure |
| Kết quả trưng bày | Repo public, README có bảng số liệu + phân tích ca sai, video demo 2–3 phút, 1 bài blog kỹ thuật |

#### Không làm (để giữ phạm vi)

- Không tự động thực thi hành động khi chưa có người duyệt, kể cả trong demo.
- Không dùng Chaos Mesh hay thao tác tầng kernel; không dựng AKS chạy 24/7.
- Không làm giao diện phức tạp; không fine-tune model.

### Ngôn ngữ và vai trò

Python đảm nhận toàn bộ logic: ứng dụng mục tiêu, agent, công cụ, recorder/replay, eval, executor, bot duyệt và cả load test (Locust thay cho k6). Các ngôn ngữ khác chỉ xuất hiện ở đúng chỗ công cụ bắt buộc:

| Ngôn ngữ / định dạng | Dùng ở đâu | Tỷ trọng ước tính |
|---|---|---|
| Python 3.12 | Mọi service, agent, tool, eval, executor, Locust, script vận hành | ~80% |
| YAML (Helm, K8s, Prometheus rules) | Triển khai ShopLite, stack quan sát, alert rules | ~8% |
| PromQL / LogQL | Template bên trong các tool có tham số | ~3% |
| HCL (Terraform) | VM, registry, Key Vault, mạng trên Azure | ~5% |
| Bash, Dockerfile, SQL | Bootstrap VM, đóng gói image, schema/migration | ~4% |
| Tùy chọn: TypeScript | Chỉ khi muốn UI duyệt đẹp hơn; mặc định dùng FastAPI + Jinja2 + HTMX | 0–10% |

### Thư viện Python chính

| Nhóm | Thư viện | Vai trò |
|---|---|---|
| Web/API | fastapi, uvicorn, pydantic v2, pydantic-settings, httpx | Service ShopLite, API OpsPilot, gọi Prometheus/Loki/Toxiproxy |
| Quan sát | prometheus-client, opentelemetry-sdk, opentelemetry-instrumentation-fastapi, structlog | Xuất metric, trace, log JSON |
| Dữ liệu | sqlalchemy 2 / sqlmodel, psycopg, alembic, redis, pgvector | Incident, audit log, runbook embedding |
| Job nền | arq (hoặc celery) | Hàng đợi điều tra incident |
| LLM | google-genai (Gemini) qua lớp adapter riêng; tùy chọn pydantic-ai | Tool calling + structured output |
| Kubernetes | kubernetes (python client) | Đọc events/deploy; executor rollback/scale |
| Gây lỗi / tải | httpx gọi API Toxiproxy, locust | Fault injection, spike tải, ca nhiễu |
| Eval | pytest, sqlite3 / duckdb, pandas, matplotlib, typer | Snapshot, replay, chấm điểm, vẽ biểu đồ, CLI |
| Chất lượng | ruff, mypy, pytest-cov, pre-commit, gitleaks (CI) | Lint, type check, coverage, chặn lộ secret |
| Duyệt | python-telegram-bot hoặc FastAPI + Jinja2 + HTMX | Nút Approve/Reject |

---

## 2. Bảng nội dung nghiên cứu

Mỗi chủ đề nghiên cứu kết thúc bằng một **đầu ra cụ thể** (ghi chú, ADR, thử nghiệm nhỏ) lưu trong thư mục `docs/research/` của repo — đây vừa là bằng chứng bạn hiểu vấn đề, vừa là tài liệu để kể khi phỏng vấn. Cột "Tuần" là thời điểm nên nghiên cứu, ngay trước khi cài đặt phần liên quan.

| Mã | Chủ đề | Câu hỏi cần trả lời | Tài liệu gợi ý | Đầu ra | Tuần |
|---|---|---|---|---|---|
| R1 | Quy trình xử lý sự cố & SRE | On-call làm gì từ lúc có cảnh báo đến khi khắc phục? Golden signals là gì? Postmortem không đổ lỗi viết thế nào? | Google SRE Book (chương Monitoring, Incident Management, Postmortem) | Ghi chú 1 trang + mẫu báo cáo incident | 0 |
| R2 | Các nghiên cứu RCA bằng LLM | Hệ thống thật thu thập chẩn đoán và dự đoán nguyên nhân ra sao? Đo bằng chỉ số nào? | RCACopilot (Microsoft, EuroSys 2024); OpenRCA (ICLR 2025); Cloud-OpsBench (2026) | Bảng so sánh 3 công trình + điều OpsPilot học theo | 0 |
| R3 | Instrument Python service | Xuất metric chuẩn Prometheus, log JSON có trace_id, trace OTel cho FastAPI thế nào? | Tài liệu prometheus-client, OpenTelemetry Python, structlog | Service mẫu có /metrics và log JSON | 1 |
| R4 | Prometheus, Loki, Grafana trên k3d | Cấu hình tối thiểu chạy mượt máy cá nhân? Giới hạn resource ra sao? | Helm chart kube-prometheus-stack, loki; tài liệu k3d | values.yaml tối giản + số đo RAM | 1 |
| R5 | PromQL / LogQL | rate, histogram_quantile, increase; lọc log theo label; khác biệt giữa chúng? | Tài liệu Prometheus Querying, Grafana Loki LogQL | File template truy vấn đã kiểm thử | 1–3 |
| R6 | Fault injection không cần privileged | Gây lỗi nào ở tầng ứng dụng, tầng mạng (Toxiproxy), tầng K8s? Reset ra sao? | Toxiproxy README; Principles of Chaos Engineering | Catalog lỗi + lệnh gây/reset | 2 |
| R7 | Alerting | Viết alert rule tránh báo giả thế nào (for, threshold)? Payload webhook gồm gì? | Tài liệu Alertmanager, alerting rules | File rules + payload mẫu | 2 |
| R8 | Agent & tool calling | Vòng lặp agent, giới hạn bước, xử lý lỗi tool, structured output với Pydantic | Tài liệu function calling của nhà cung cấp LLM; Anthropic "Building effective agents" | ADR: tự viết agent loop vs dùng framework | 3 |
| R9 | Thiết kế tool cho LLM | Tool có tham số vs truy vấn tự do; mô tả tool, danh mục metric giúp giảm lỗi ra sao? | Tài liệu tool use; kinh nghiệm từ OpenRCA (agent viết code truy vấn) | Giả thuyết cho ablation + danh mục metric | 3 |
| R10 | Grounding & kiểm chứng bằng chứng | Làm sao kiểm tra số liệu agent trích dẫn khớp dữ liệu thật? Chuẩn hóa đơn vị? | Tài liệu Pydantic validators; các bài viết về LLM grounding | Thiết kế Evidence schema + verifier | 4 |
| R11 | RAG cho runbook | Chunking Markdown, embedding, pgvector, khi nào RAG thực sự giúp? | Tài liệu pgvector; tài liệu embedding của nhà cung cấp LLM | Runbook mẫu 8–10 file + đo recall đơn giản | 4 |
| R12 | Phương pháp đánh giá tái lập | Snapshot state vs cache gọi hàm; đóng băng đồng hồ; chia dev/test | Cloud-OpsBench (State Snapshot Paradigm); OpenRCA evaluation | Đặc tả định dạng snapshot | 5 |
| R13 | Thiết kế thực nghiệm | Baseline, ablation, kích thước mẫu nhỏ thì báo cáo thế nào cho trung thực? | Bài báo RCA ở R2 (phần Evaluation) | Kế hoạch thực nghiệm 1 trang | 5–6 |
| R14 | Guardrails & quyền tối thiểu | RBAC Kubernetes, allowlist hành động, audit log, che dữ liệu nhạy cảm | Tài liệu Kubernetes RBAC; OWASP Top 10 for LLM Applications | ADR guardrails + Role/RoleBinding YAML | 7 |
| R15 | Azure + Terraform + OIDC | Tạo VM, cài k3s bằng cloud-init, GitHub Actions đăng nhập Azure bằng federated credential | Tài liệu azurerm provider; Microsoft Entra workload identity federation; k3s docs | Module Terraform chạy được + ADR "k3s trên VM thay AKS" | 0, 7 |

---

## 3. Kiến trúc và cấu trúc repo

```mermaid
flowchart LR
    A["ShopLite trên k3s<br/><small>FastAPI services</small>"] --> B["Prometheus / Loki<br/><small>Grafana (+Tempo)</small>"]
    B --> C["OpsPilot<br/><small>FastAPI + arq worker</small>"]
    C --> D["LLM adapter<br/><small>tool calling</small>"]
    C --> E["Snapshot store<br/><small>SQLite / DuckDB</small>"]
    C --> F["Postgres + pgvector<br/><small>incident, audit</small>"]
    E --> G["Người duyệt<br/><small>Telegram / web</small>"]
```

_Hình 1. Kiến trúc OpsPilot_

### Cấu trúc thư mục đề xuất

```text
opspilot/
├── shoplite/                # target app (Python, FastAPI)
│   ├── gateway/ orders/ payments/ inventory/
│   └── common/ (metrics.py, logging.py, faults.py)   # feature-flag faults
├── opspilot/
│   ├── api/ (alerts.py, incidents.py, approvals.py)
│   ├── agent/ (loop.py, prompts.py, schema.py, verifier.py)
│   ├── tools/ (metrics.py, logs.py, k8s.py, deploys.py, runbooks.py, catalog.yaml)
│   ├── backends/ (live.py, snapshot.py)   # same interface, two implementations
│   ├── executor/ (actions.py, allowlist.py, audit.py)
│   ├── llm/ (adapter.py, cost.py, cache.py)
│   └── worker.py
├── faults/ (catalog.yaml, inject.py, reset.py)   # typer CLI
├── eval/ (record.py, replay.py, score.py, report.py, labels/, snapshots/)
├── loadtest/ (locustfile.py)
├── deploy/ (helm/, k8s/, prometheus-rules/, terraform/)
├── docs/ (research/, adr/, runbooks/)
└── tests/ (unit/, integration/)
```

Quyết định thiết kế quan trọng nhất: thư mục `backends/` có **hai cài đặt cùng một interface** — `LiveBackend` gọi Prometheus/Loki/Kubernetes thật, `SnapshotBackend` đọc từ file snapshot. Agent và tool không biết mình đang chạy live hay replay, nhờ vậy eval tái lập mà không cần mock riêng.

#### Interface backend (Python)

```python
class TelemetryBackend(Protocol):
    def now(self) -> datetime: ...  # frozen in snapshot mode
    def query_range(
        self, promql: str, start: datetime, end: datetime, step: str
    ) -> list[Series]: ...
    def query_logs(
        self, logql: str, start: datetime, end: datetime, limit: int
    ) -> list[LogLine]: ...
    def k8s_events(self, namespace: str, since: datetime) -> list[K8sEvent]: ...
    def deploy_history(self, since: datetime) -> list[DeployEvent]: ...
```

---

## 4. Bảng thực hiện chi tiết

Mỗi dòng là một đơn vị công việc nên làm trong một buổi (2–4 giờ) và có tiêu chí hoàn thành kiểm tra được. Tổng thời gian ước tính khoảng 95–105 giờ.

### Tuần 0 — Nền tảng và kiểm tra Azure

| Mã | Công việc | Module / thư viện | Tiêu chí hoàn thành | Giờ |
|---|---|---|---|---|
| 0.1 | Tạo repo, cấu hình uv/pyproject, ruff, mypy, pytest, pre-commit | uv, ruff, mypy, pytest | CI chạy lint + test xanh | 3 |
| 0.2 | Đăng ký Azure for Students; budget alert; tag chuẩn | Azure Portal | Có alert $5/$15/$30 | 1 |
| 0.3 | Terraform tạo 1 VM Linux nhỏ + Container Registry, rồi destroy | HCL, azurerm | Ghi lại region/dòng VM dùng được | 3 |
| 0.4 | GitHub Actions đăng nhập Azure bằng OIDC | azure/login, Entra federated credential | Job "az account show" chạy được | 2 |
| 0.5 | Lớp LLM adapter + ghi log token/chi phí + cache theo hash | llm/adapter.py, google-genai, sqlite3 | Test gọi thử ghi đúng log | 3 |

### Tuần 1 — ShopLite và observability tối giản

| Mã | Công việc | Module / thư viện | Tiêu chí hoàn thành | Giờ |
|---|---|---|---|---|
| 1.1 | Viết 2–3 service FastAPI (orders, payments, inventory) gọi nhau qua httpx | fastapi, httpx, sqlalchemy, redis | docker compose up chạy luồng đặt hàng | 4 |
| 1.2 | Thêm /metrics, log JSON có service + request_id | prometheus-client, structlog | Thấy metric trên /metrics | 2 |
| 1.3 | Helm chart ShopLite; chạy trên k3d | YAML, Helm | kubectl get pods đều Running | 3 |
| 1.4 | Cài Prometheus + Loki + Grafana tối giản, giới hạn resource | Helm values | Dashboard có dữ liệu; đo RAM toàn cụm | 3 |

### Tuần 2 — Fault injection và cảnh báo

| Mã | Công việc | Module / thư viện | Tiêu chí hoàn thành | Giờ |
|---|---|---|---|---|
| 2.1 | Module faults.py: feature flag gây 500, chậm, giảm pool, rò bộ nhớ | common/faults.py | Bật/tắt qua endpoint admin nội bộ | 3 |
| 2.2 | Toxiproxy chen giữa service ↔ Redis/Postgres/payment mock | Toxiproxy, httpx | Thêm/xóa độ trễ bằng 1 lệnh | 2 |
| 2.3 | Kịch bản K8s: deploy image lỗi, env sai, memory limit thấp, replicas=0 | kubernetes client | Mỗi kịch bản có lệnh reset | 2 |
| 2.4 | CLI faults: inject / reset / list từ catalog.yaml | typer | faults inject redis_latency chạy được | 2 |
| 2.5 | Alert rules (error rate, p95, restart) + webhook nhận thử | Prometheus rules YAML | Cảnh báo đến trong 1–2 phút | 2 |
| 2.6 | Locust: tải nền + spike (ca nhiễu) | locust | Kịch bản tải chạy ổn định | 1 |

### Tuần 3 — Khung OpsPilot và bộ công cụ

| Mã | Công việc | Module / thư viện | Tiêu chí hoàn thành | Giờ |
|---|---|---|---|---|
| 3.1 | API nhận alert, dedupe theo fingerprint, tạo incident | fastapi, sqlalchemy, alembic | Test webhook lặp không tạo trùng | 3 |
| 3.2 | TelemetryBackend + LiveBackend | backends/live.py, httpx | Truy vấn Prometheus/Loki qua interface | 3 |
| 3.3 | 7 tool có tham số + catalog metric/label | tools/*.py, catalog.yaml | Unit test từng tool với dữ liệu mẫu | 4 |
| 3.4 | Ghi tool log: tool_call_id, tham số, payload JSON | sqlalchemy | Mọi lần gọi tool đều truy vết được | 1 |

### Tuần 4 — Agent, verifier, RAG

| Mã | Công việc | Module / thư viện | Tiêu chí hoàn thành | Giờ |
|---|---|---|---|---|
| 4.1 | Agent loop: giới hạn 12 tool call, 60 giây, ngân sách token | agent/loop.py, arq | Dừng đúng khi vượt giới hạn | 3 |
| 4.2 | Output schema IncidentReport / Hypothesis / Evidence | pydantic | Output sai schema bị từ chối | 2 |
| 4.3 | Evidence verifier: chuẩn hóa đơn vị, so số với payload ±1% | agent/verifier.py | Test với số đúng/sai/đổi đơn vị | 3 |
| 4.4 | Runbook RAG: 8–10 runbook Markdown, chunk + embed + pgvector | pgvector, psycopg | search_runbooks trả đúng runbook cho 5 câu thử | 3 |

### Tuần 5 — Snapshot Record & Replay

| Mã | Công việc | Module / thư viện | Tiêu chí hoàn thành | Giờ |
|---|---|---|---|---|
| 5.1 | Recorder: dump metric/log/events/deploy trong cửa sổ ±15 phút | eval/record.py, httpx | 1 snapshot SQLite đầy đủ | 3 |
| 5.2 | SnapshotBackend + đóng băng đồng hồ | backends/snapshot.py | Agent chạy trên snapshot không gọi mạng | 3 |
| 5.3 | Thu 30–40 sự cố có nhãn (category, cause, action đúng) | faults CLI + record | Thư mục snapshots + labels/*.yaml | 4 |
| 5.4 | Scorer + 2 baseline (luật thủ công, LLM không tool) | eval/score.py, pandas | Bảng Top-1/Top-3 đầu tiên | 2 |

### Tuần 6 — Thực nghiệm và phân tích

| Mã | Công việc | Module / thư viện | Tiêu chí hoàn thành | Giờ |
|---|---|---|---|---|
| 6.1 | Ablation: tool có tham số vs query_promql tự do | eval/replay.py | Bảng Top-1, tool error rate, token | 3 |
| 6.2 | So sánh 2 model (rẻ vs mạnh), chạy mỗi cấu hình ≥3 lần | llm adapter | Báo cáo trung bình + độ lệch | 2 |
| 6.3 | Error analysis: phân loại các ca sai | pandas, notebook | Bảng nguyên nhân sai + ví dụ | 3 |
| 6.4 | Biểu đồ kết quả + thêm Tempo nếu máy còn dư RAM | matplotlib | Hình trong docs/results | 2 |

### Tuần 7 — Guardrails và triển khai Azure

| Mã | Công việc | Module / thư viện | Tiêu chí hoàn thành | Giờ |
|---|---|---|---|---|
| 7.1 | Executor: rollback/scale/restart qua allowlist + RBAC tối thiểu | kubernetes client, YAML Role | Hành động ngoài allowlist bị chặn (có test) | 3 |
| 7.2 | Bot/UI duyệt + audit log | python-telegram-bot hoặc Jinja2 + HTMX | Approve → thực thi; Reject → ghi log | 3 |
| 7.3 | Che dữ liệu nhạy cảm trước khi gửi LLM | regex + test | Không còn email/token trong prompt log | 1 |
| 7.4 | Terraform VM + cloud-init cài k3s; CI build/push/deploy bằng OIDC | HCL, GitHub Actions, Helm | Deploy lên Azure bằng 1 workflow | 3 |
| 7.5 | Chạy 3–5 ca Live E2E trên Azure, quay video | faults CLI | Video lỗi → báo cáo → duyệt → rollback | 2 |

### Tuần 8 — Hoàn thiện

| Mã | Công việc | Module / thư viện | Tiêu chí hoàn thành | Giờ |
|---|---|---|---|---|
| 8.1 | README: kết quả, kiến trúc, cách chạy lại, giới hạn | Markdown | Người lạ chạy được theo README | 3 |
| 8.2 | ADR (5–7 quyết định) + tổng hợp docs/research | Markdown | Mỗi ADR có bối cảnh, lựa chọn, hệ quả | 2 |
| 8.3 | Bài blog: "AI điều tra 40 sự cố: đúng bao nhiêu, sai ở đâu" | — | Đăng blog/LinkedIn | 3 |
| 8.4 | terraform destroy, kiểm tra hóa đơn về 0 | Terraform | Không còn tài nguyên chạy | 0.5 |

---

## 5. Đặc tả đánh giá

| Thành phần | Đặc tả |
|---|---|
| Tập sự cố | 30–40 ca: 6 nhóm lỗi × 4–6 biến thể + 4–6 ca nhiễu; tách dev (để chỉnh prompt) và test (chỉ chạy khi báo cáo) |
| Nhãn | category, cause (component + reason), correct_action, ghi trong `labels/<id>.yaml` |
| Snapshot | Cửa sổ ±15 phút: metric mọi service (step 15s), log, k8s events, lịch sử deploy, alert payload; đồng hồ khóa tại thời điểm cảnh báo |
| Live E2E | 3–5 ca chạy thật qua Alertmanager trên Azure để chứng minh không chỉ chạy trên dữ liệu ghi sẵn |
| Chỉ số | Top-1/Top-3 accuracy, evidence verification rate, false-alarm handling, unsafe action rate (mục tiêu 0), tool error rate, cost và latency mỗi incident |
| So sánh | 2 baseline; ablation tool; 2 model; mỗi cấu hình chạy ≥3 lần, báo trung bình và độ lệch |
| Báo cáo | Bảng + biểu đồ + phân tích ca sai; ghi rõ kích thước mẫu nhỏ và giới hạn của dữ liệu tự tạo |

---

## 6. Rủi ro, mốc kiểm tra và Definition of Done

| Rủi ro | Dấu hiệu sớm | Cách xử lý |
|---|---|---|
| Máy thiếu RAM | k3d chậm, pod bị evict | Giới hạn resource trong Helm; tắt Tempo; giảm số service |
| Azure giới hạn VM/region | Terraform lỗi quota ở tuần 0 | Đổi region/dòng VM; ghi vào README |
| Agent đoán sai nhiều | Top-3 < baseline | Xem error analysis trước khi sửa prompt; bổ sung tool, không sửa nhãn |
| Snapshot thiếu dữ liệu | Agent cần dữ liệu không có trong file | Dump toàn bộ cửa sổ, không chỉ thứ đã truy vấn |
| Trễ tiến độ | Hết tuần 4 chưa có báo cáo đầu tiên | Giảm còn 20 sự cố; giữ nguyên chất lượng eval |

### Definition of Done

- [ ] Clone repo → làm theo README → chạy được ShopLite, gây lỗi và thấy OpsPilot ra báo cáo.
- [ ] `make eval` chạy toàn bộ replay trong vài phút và in ra bảng kết quả.
- [ ] Có test tự động chứng minh: agent không có tool ghi; hành động ngoài allowlist bị chặn; verifier bắt được số sai.
- [ ] README có bảng baseline, ablation, so sánh model, phân tích ca sai và giới hạn.
- [ ] Hạ tầng Azure tạo và hủy hoàn toàn bằng Terraform; không có secret trong repo.

### Tài liệu tham khảo chính

- Chen et al., *Automatic Root Cause Analysis via Large Language Models for Cloud Incidents* (RCACopilot) — [arxiv.org/abs/2305.15778](https://arxiv.org/abs/2305.15778)
- Xu et al., *OpenRCA: Can Large Language Models Locate the Root Cause of Software Failures?* (ICLR 2025) — [github.com/microsoft/OpenRCA](https://github.com/microsoft/OpenRCA)
- *Cloud-OpsBench: A Reproducible Benchmark for Agentic Root Cause Analysis in Cloud Systems* (2026) — [arxiv.org/abs/2603.00468](https://arxiv.org/abs/2603.00468)
- Google SRE Book — [sre.google/books](https://sre.google/books); tài liệu Prometheus, Grafana Loki, OpenTelemetry Python, Toxiproxy, k3s, Terraform azurerm
