# Triển khai online: GitHub + Supabase + host backend

Kiến trúc: **GitHub** (mã nguồn) → **Render/Railway/Fly** (chạy backend + web, 1 tiến trình luôn bật) → **Supabase Postgres** (dữ liệu). Frontend được backend phục vụ trực tiếp nên chỉ cần *một* dịch vụ.

> Vercel/Netlify (serverless) **không phù hợp** cho backend này vì cần tiến trình chạy nền (đồng bộ định kỳ, upload dài) và kết nối SSE.

## 1. Supabase
1. Tạo project tại <https://supabase.com>, đặt **Database password** mạnh (chỉ bạn biết).
2. *Project Settings → Database → Connection string → **Session pooler*** (hỗ trợ IPv4) → copy URI, thay `[YOUR-PASSWORD]`. Đây là `DATABASE_URL`.
3. Không cần tạo bảng thủ công: khi khởi động, app tự chạy `migrations/*.sql` (bảng + bật **Row Level Security** để API công khai của Supabase không đọc được token). Có thể chạy tay: dán nội dung `migrations/001_init.sql` rồi `002_rls.pg.sql` vào *SQL Editor*.
4. **Không** dùng `anon`/`service_role` key trong app này: backend nối thẳng Postgres bằng chuỗi kết nối server-side. Không đưa chuỗi này lên GitHub.

## 2. GitHub
Repo `ai-youtube-studio` (Public). Chỉ mã nguồn — `.env`, DB, media đã nằm trong `.gitignore`. Secrets nằm ở bước 3.

## 3. Host (ví dụ Render)
1. *New → Blueprint* → chọn repo (dùng `render.yaml`) hoặc *Web Service → Docker*.
2. Đặt biến môi trường (xem `.env.example`): `PUBLIC_URL` (https://…), `DATABASE_URL`, `APP_SECRET_KEY`, `AGENT_SHARED_SECRET`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `TRUST_PROXY=1`.
3. Dùng gói **luôn bật** (free tier ngủ → scheduler/SSE dừng). Chỉ chạy **1 instance** (hàng đợi SSE và rate-limit nằm trong bộ nhớ).
4. Cập nhật *Authorized redirect URI* trong Google Cloud thành `https://<PUBLIC_URL>/api/integrations/google/callback` (xem `GOOGLE_SETUP.md`).
5. Mở `https://<PUBLIC_URL>` → đăng nhập bằng `ADMIN_*` → kết nối Google.

## 4. File video trên host
Upload đọc file từ `MEDIA_DIR` của máy chủ. Trên Render cần gắn **Persistent Disk** (mount vào `/app/media`) rồi đưa file vào đó. Đây là điểm hạn chế hiện tại (chưa có object storage); xem `CLAUDE_INTEGRATION.md`.

## 5. Bảo mật khi public
- Website có **một tài khoản quản trị** (mật khẩu trong env, cookie ký HMAC, CSRF token, giới hạn thử đăng nhập, CSP, HSTS khi https). Đặt mật khẩu dài. Chưa có đa người dùng/2FA.
- Token Google mã hóa Fernet bằng `APP_SECRET_KEY` trước khi lưu DB; đổi khóa này = phải kết nối lại Google.
- Sao lưu: dùng backup của Supabase.
