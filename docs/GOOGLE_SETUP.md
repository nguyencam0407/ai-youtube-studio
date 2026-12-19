# Cấu hình Google Cloud + YouTube API

1. Vào <https://console.cloud.google.com> → tạo **Project** mới.
2. **APIs & Services → Library**: bật **YouTube Data API v3** và **YouTube Analytics API**.
3. **OAuth consent screen**
   - User type: **External**. Điền tên app, email hỗ trợ.
   - Scopes: `openid`, `email`, `.../auth/youtube`, `.../auth/youtube.upload`, `.../auth/yt-analytics.readonly`.
   - **Publishing status**: nếu để *Testing*, Google **thu hồi refresh token sau 7 ngày** và chỉ cho tối đa 100 test user. Dùng thực tế → bấm **Publish app** (*In production*). Với scope nhạy cảm app sẽ hiện cảnh báo “chưa xác minh”; với 1 người dùng cá nhân bạn có thể bấm *Advanced → Continue*.
4. **Credentials → Create credentials → OAuth client ID** → *Web application*.
   - **Authorized redirect URIs** (khớp tuyệt đối, kể cả `https`):
     - Production: `https://<PUBLIC_URL>/api/integrations/google/callback`
     - Local: `http://localhost:8765/api/integrations/google/callback`
5. Đặt `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` trong biến môi trường của host (hoặc `.env` local). **Không commit**, không dán vào chat.
6. Mở website → **Claude & Đồng bộ → Kết nối** → chọn tài khoản → cấp quyền → tick kênh cần quản lý → **Đồng bộ**.

## Nhiều kênh / Brand account
- Tài khoản Google ≠ kênh. Một tài khoản có thể quản lý nhiều kênh Brand. Ở màn hình chọn tài khoản của Google, **chọn đúng kênh Brand** muốn cấp quyền; mỗi kênh Brand = một lần kết nối. Hệ thống định danh kênh bằng `youtube_channel_id` (không phải email) và từ chối đồng bộ nếu token trỏ sang kênh khác.

## Giới hạn thật của YouTube API (đọc trước khi vận hành)
- **Quota** mặc định 10.000 đơn vị/ngày/project; **mỗi lần upload ≈ 1.600 đơn vị** (≈ 6 video/ngày). Hết quota hệ thống hiển thị trạng thái “Hết quota” và dừng đồng bộ đến hôm sau. Xin tăng quota qua mẫu của Google nếu cần.
- **Project chưa qua kiểm định (API audit)**: video upload bằng API từ project *chưa được audit* bị YouTube **khóa ở chế độ riêng tư** (private), nên `publishAt`/xuất bản công khai có thể không hiệu lực. Muốn đăng công khai ổn định cần gửi *YouTube API Services Audit*. Hệ thống sẽ **không** gắn Scheduled/Published nếu YouTube không xác nhận.
- **Analytics** trễ 24–48 giờ và chỉ đồng bộ theo chu kỳ — không phải realtime.
- `channels.list?mine=true` chỉ trả kênh của danh tính đang đăng nhập; vì vậy cần kết nối từng kênh Brand như trên.
