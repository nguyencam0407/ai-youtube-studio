# AI YouTube Studio

Website quản lý nhiều kênh YouTube, kế hoạch nội dung/lịch đăng và tiến độ sản xuất của Claude. Mã nguồn trên GitHub, dữ liệu trên **Supabase (Postgres)**, backend chạy trên host luôn bật (Render/Railway/Fly).

Ba khu vực: **Dashboard** · **Nội dung & Lịch đăng** (lịch ngày/tuần/tháng, kéo thả, lọc kênh/Shorts/Long/trạng thái) · **Claude & Đồng bộ** (tác vụ Claude, duyệt upload, tài khoản Google, đồng bộ).

## Trạng thái thực tế
| Hạng mục | Tình trạng |
|---|---|
| CRUD video/kênh, lịch, trạng thái, dashboard, SSE realtime, login, API cho Claude, idempotency, audit | Hoàn thành, **24 test tự động pass** |
| Google OAuth, YouTube Data/Analytics, upload resumable, đặt lịch, refresh/thu hồi token | Đã viết và test với Google **giả lập**; **chưa chạy với Google thật** (cần OAuth client của bạn) |
| Supabase/Postgres | Schema + migration + RLS đã viết; **chưa chạy với Supabase thật** (cần chuỗi kết nối của bạn). Test chạy trên SQLite |
| Chưa có | Đa người dùng/2FA, object storage cho video, Next.js (chủ ý dùng Python thuần), WebSub |

Chưa kết nối OAuth ⇒ giao diện hiển thị “Chưa kết nối”, không có dữ liệu giả thay thế. Xem giới hạn quota/audit của YouTube trong `docs/GOOGLE_SETUP.md`.

## Chạy thử trên Windows (local)
Cần Python 3.10+ (python.org, tick *Add to PATH*). Double-click `START.bat` → điền `ADMIN_PASSWORD` trong `.env` → chạy lại → mở <http://localhost:8765>.
Xem giao diện với dữ liệu mẫu (tách biệt, tự gắn nhãn DEMO):
```powershell
python seed/demo_seed.py
$env:STUDIO_DEMO="1"; $env:DATABASE_URL="sqlite:///data/demo.db"; python -m studio
```
Test: `python tests/test_core.py`

## Đưa lên mạng
1. `docs/DEPLOY_SUPABASE.md` — Supabase + host + biến môi trường.
2. `docs/GOOGLE_SETUP.md` — Google Cloud, YouTube API, redirect URI.
3. `docs/CLAUDE_INTEGRATION.md` — cách để Claude Code/Agent báo cáo tiến độ (`tools/claude_client.py`).
4. `docs/ARCHITECTURE.md` — kiến trúc, nguồn sự thật, giới hạn.

## Bảo mật
Không có secret nào trong repo (`.env.example` chỉ có chỗ trống). Token Google mã hóa trước khi lưu; RLS bật trên mọi bảng; API Claude dùng Bearer secret riêng, không thể duyệt/đăng; log không ghi query string, token hay body.

## Cấu trúc
`studio/` backend · `web/` giao diện · `migrations/` SQL · `seed/` dữ liệu demo · `tests/` · `tools/` · `docs/`
