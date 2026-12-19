# Kết nối Claude với AI YouTube Studio

> **Sự thật cần biết:** Claude **không tự động** truy cập website, thư mục máy bạn hay gọi API. Bạn phải chạy Claude Code (hoặc Claude Agent SDK) ở nơi có mạng và **hướng dẫn nó dùng API này** (bên dưới). Website chỉ *ghi nhận và hiển thị* những gì Claude gửi lên.

## 1. Cơ chế
```
Claude Code / Agent ──HTTPS + Bearer token──▶ /api/agent/*  ──▶ DB (Supabase) ──SSE──▶ Dashboard (realtime)
```
- Xác thực: header `Authorization: Bearer <AGENT_SHARED_SECRET>` (secret đặt trong biến môi trường máy chủ, không bao giờ nằm trong frontend/GitHub).
- Tùy chọn `X-Agent-Name: tên-agent` để nhật ký ghi rõ ai gọi.
- **Chống trùng:** mọi thao tác tạo đều cần `idempotency_key`. Gửi lại cùng key trả về bản ghi cũ (`"duplicate": true`) thay vì tạo mới.
- Rate limit 240 request/phút/IP. Mọi lệnh ghi được audit log.
- Claude **không có** quyền: đặt trạng thái `approved/planned/scheduled/published`, sửa kênh, đụng token OAuth/DB. Upload & đặt lịch YouTube chỉ là **yêu cầu chờ bạn bấm Duyệt** trên website.

## 2. Cấu hình phía Claude Code
Trên máy chạy Claude Code:
```powershell
$env:STUDIO_URL = "https://ten-mien-cua-ban"        # hoặc http://localhost:8765 khi chạy local
$env:STUDIO_AGENT_TOKEN = "<AGENT_SHARED_SECRET>"    # lấy từ biến môi trường của host; đừng dán vào chat/GitHub
python tools/claude_client.py ping
```
Thêm đoạn sau vào `CLAUDE.md` của dự án sản xuất nội dung để Claude biết cách báo cáo:
```
## Báo cáo tiến độ cho AI YouTube Studio
Dùng `python tools/claude_client.py` (đã có biến STUDIO_URL / STUDIO_AGENT_TOKEN).
1. Trước khi làm việc: `task --key <duy-nhat> --kind produce --title "..." --video <video_id> --status running`
2. Trong khi làm: `progress <task_id> --progress N --message "..."`
3. Xong: `progress <task_id> --status done`; lỗi: `progress <task_id> --status failed --error "..."`
4. Ý tưởng mới: `idea --channel <id> --title "..." --type short|long --key <duy-nhat>`
5. Cập nhật metadata: `video-update <video_id> --json '{...}'` (chỉ title, description, tags, thumbnail_url, script, notes, video_file_path, thumbnail_path, scheduled_at, production_status ∈ idea|script|production|review|failed)
6. Muốn đăng: `request-upload` / `request-schedule`, rồi DỪNG — chờ người dùng duyệt trên website. Không tự upload.
Key idempotency phải ổn định giữa các lần thử lại (vd. `render-<video_id>-v1`).
```

## 3. Endpoints (JSON)
| Method | Path | Mục đích |
|---|---|---|
| GET | `/api/agent/ping` | Kiểm tra kết nối/token (hiện trong mục Claude & Đồng bộ) |
| GET | `/api/agent/channels` | Danh sách kênh (id, title, connection) |
| GET | `/api/agent/videos?status=&channel=&type=&q=` | Danh sách video |
| GET | `/api/agent/videos/{id}` | Chi tiết (kèm script) |
| POST | `/api/agent/videos` | **Tạo ý tưởng/video**. Body: `idempotency_key, channel_id, title, content_type(short\|long)`, tùy chọn `description, tags[], script, notes, scheduled_at` |
| PATCH | `/api/agent/videos/{id}` | Cập nhật tiêu đề/mô tả/thumbnail/tiến độ (trường được phép ở trên) |
| POST | `/api/agent/tasks` | **Tạo task**. `idempotency_key, kind, title, status(queued\|running), video_id?, channel_id?, payload?` |
| GET | `/api/agent/tasks/{id}` | Xem task |
| PATCH | `/api/agent/tasks/{id}` | `status(running\|done\|failed\|cancelled), progress 0-100, message, error, result{}` |
| POST | `/api/agent/videos/{id}/link-youtube` | Claude đã tự upload bằng pipeline riêng (khi bạn cho phép tự đăng): `youtube_video_id` → máy chủ lưu id rồi đồng bộ kênh; trạng thái Scheduled/Published vẫn do YouTube xác nhận. Nếu lần đồng bộ trước đã nhập video đó thành dòng riêng thì gộp lại. |
| POST | `/api/agent/videos/{id}/request-upload` | Yêu cầu upload → task `awaiting_approval` |
| POST | `/api/agent/videos/{id}/request-schedule` | `idempotency_key, scheduled_at` → task `awaiting_approval` |

`kind` ∈ `idea, script, produce, render, thumbnail, metadata, upload_request, schedule_request, other`.
Lỗi: `401` sai token · `422` dữ liệu sai (`{"error","field"}`) · `409` trạng thái không cho phép · `429` rate limit.

Ví dụ:
```powershell
$h = @{ Authorization = "Bearer $env:STUDIO_AGENT_TOKEN" }
Invoke-RestMethod -Method Post "$env:STUDIO_URL/api/agent/videos" -Headers $h -ContentType "application/json" `
  -Body '{"idempotency_key":"idea-001","channel_id":"<id>","title":"How hydraulics work","content_type":"short"}'
```

## 4. Luồng đăng video chuẩn
1. Claude tạo ý tưởng (`idea`) → viết script (`script`) → sản xuất (`production`) → gửi `review`.
2. **Bạn** duyệt trên website (đặt `Approved`), kiểm tra file video nằm trong `MEDIA_DIR` của máy chủ.
3. Claude gọi `request-upload`; bạn thấy thẻ “Chờ bạn duyệt” trong **Claude & Đồng bộ** → *Duyệt & thực hiện*.
4. Máy chủ upload (resumable, riêng tư + `publishAt` nếu có giờ tương lai) rồi **đọc lại từ YouTube**; chỉ khi YouTube xác nhận mới thành `Scheduled`/`Published`.

> File video: máy chủ chỉ đọc file trong `MEDIA_DIR` của **chính nó**. Nếu Claude chạy trên máy khác, bạn cần đưa file lên thư mục đó (ví dụ volume/disk của host, hoặc chạy cả hai trên cùng máy). Kết nối object storage (S3/Supabase Storage) là hướng mở rộng, chưa có trong bản này.
