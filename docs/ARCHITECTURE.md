# Kiến trúc

```
Browser (web/: HTML+JS, 3 khu vực) ──cookie+CSRF──▶ studio/server.py ──▶ services.py ──▶ Database (Postgres | SQLite)
Claude (Bearer) ───────────────────▶ /api/agent/*          │                 ▲
                                                           ├─ jobs.py (sync, analytics, upload, scheduler thread)
                                                           ├─ youtube.py (OAuth, Data API v3, Analytics API)
                                                           └─ Bus ──SSE /api/events──▶ Browser (cập nhật không cần tải lại)
```
**Lựa chọn công nghệ & lý do:** backend Python thuần (stdlib `http.server` + `psycopg` + `cryptography`) và frontend không cần bước build — chạy được trên Windows chỉ cần Python, deploy bằng một Dockerfile. Đây là chủ ý thay cho Next.js/FastAPI để giảm phụ thuộc; nếu sau này cần, lớp `services.py` tách biệt giúp đổi khung web mà giữ nguyên nghiệp vụ.

## Nguồn sự thật
- Quy trình sản xuất nội bộ: DB. Backend giữ mọi quy tắc nghiệp vụ, UI/Claude chỉ gọi API.
- **Scheduled / Published chỉ do dữ liệu YouTube quyết định** (`youtube.map_video_status`): Scheduled = `private` + `publishAt` tương lai; Published = `privacyStatus=public`. API từ chối đặt tay 2 trạng thái này; giờ đã qua **không** suy ra Published.
- Planned = có kế hoạch, chưa có `youtube_video_id`.

## Realtime thật sự và không thật sự
- Realtime (SSE): sự kiện Claude, tiến độ upload, thay đổi dữ liệu trong DB.
- Định kỳ (mặc định 30 phút) + nút “Đồng bộ”: video/trạng thái từ YouTube. Analytics: tối đa 6 giờ/lần, trễ 24–48h. Không gọi là realtime.

## Dữ liệu (`migrations/001_init.sql`)
users · google_accounts · oauth_tokens (mã hóa) · youtube_channels · videos · publishing_schedules · claude_tasks (idempotency_key UNIQUE) · sync_logs · analytics_snapshots · audit_log · meta (state OAuth một lần dùng). Thời gian lưu ISO-8601 UTC dạng TEXT để cùng một mã chạy trên Postgres và SQLite.
Dữ liệu demo tách riêng: `seed/demo_seed.py` → `data/demo.db`, từ chối chạy trên Postgres.

## Chống lỗi/trùng
- Upload: “claim” nguyên tử (`UPDATE … WHERE upload_state NOT IN (...) AND youtube_video_id IS NULL`), lưu `youtube_video_id` ngay khi YouTube trả về → retry không tạo bản sao; upload resumable có hỏi lại offset khi lỗi mạng.
- Token hết hạn: tự refresh; `invalid_grant` → tài khoản `revoked`, kênh `needs_reauth`, UI hiện “Kết nối lại”.
- Quota: dừng đồng bộ, ghi `quota`. 429/5xx: backoff mũ.

## Giới hạn đã biết
Một người dùng quản trị (chưa đa người dùng/2FA) · một instance · file video trong `MEDIA_DIR` (chưa có object storage) · kéo thả lịch đổi giờ *kế hoạch*; đổi giờ đã Scheduled dùng nút “Đặt/đổi lịch trên YouTube” · chưa test với Google/Supabase thật (cần credentials của bạn).
