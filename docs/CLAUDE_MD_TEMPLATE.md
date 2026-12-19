# Mẫu CLAUDE.md cho dự án sản xuất nội dung (ví dụ: truyện ma)

Copy phần trong khung dưới vào `CLAUDE.md` ở thư mục gốc của dự án sản xuất. Thay các chỗ `<...>`.
Cài đặt một lần trên máy/runner chạy dự án: copy `tools/claude_client.py` từ repo này vào dự án và đặt 2 biến môi trường
`STUDIO_URL` và `STUDIO_AGENT_TOKEN` (giá trị lấy từ Render → Environment → `AGENT_SHARED_SECRET`; không dán vào chat/GitHub).

````markdown
## Báo cáo tiến độ cho AI YouTube Studio

Website quản lý: biến `STUDIO_URL`. Công cụ: `python claude_client.py` (cần biến `STUDIO_URL`, `STUDIO_AGENT_TOKEN`).
Website chỉ để THEO DÕI. Không bao giờ in/ghi token ra log, file hay commit.

### Kênh đích
- Truyện ma -> kênh "Story Hour Daily", `channel_id` = `<dán id lấy từ lệnh: python claude_client.py channels>`.
- Nếu yêu cầu không nói rõ kênh nào, HỎI người dùng, không đoán.

### Quy trình mỗi lần được yêu cầu làm một video
1. Kiểm tra kết nối: `python claude_client.py ping`. Nếu lỗi, vẫn tiếp tục làm việc chính nhưng báo lại cho người dùng là chưa báo cáo được.
2. Tạo task, KEY PHẢI ỔN ĐỊNH để chạy lại không bị trùng, ví dụ `<slug-truyen>-<yyyymmdd>`:
   `python claude_client.py task --key "<key>-produce" --kind produce --title "<tên truyện>" --channel <channel_id> --status running`
   Lệnh in ra JSON có `id`; dùng làm `<task_id>`.
3. Sau MỖI giai đoạn lớn, cập nhật tiến độ:
   `python claude_client.py progress <task_id> --progress 20 --message "Đã viết xong kịch bản"`
   Mốc gợi ý: kịch bản 20 · giọng đọc 40 · dựng hình/video 70 · upload 90 · xong 100.
4. Khi tự upload lên YouTube xong: báo kèm link video:
   `python claude_client.py progress <task_id> --progress 100 --status done --message "Đã đăng: https://youtu.be/<id>"`
5. Khi lỗi ở bất kỳ bước nào: báo lỗi RỒI mới dừng/xử lý:
   `python claude_client.py progress <task_id> --status failed --error "<mô tả ngắn, KHÔNG chứa khóa/mật khẩu>"`

### Quy tắc
- Việc upload lên YouTube do CHÍNH dự án này thực hiện (như quy trình hiện tại). Không gọi `request-upload` / `request-schedule`
  trừ khi người dùng bảo dùng cơ chế duyệt trên website.
- Website tự đọc lại kênh từ YouTube mỗi ~30 phút; video đã đăng sẽ tự xuất hiện trong Lịch nội dung với trạng thái do YouTube xác nhận.
  KHÔNG tự tạo `idea` cho video mà dự án sẽ upload ngay, để tránh trùng bản ghi.
- Dùng `idea` chỉ khi người dùng muốn lên kế hoạch nội dung chưa làm:
  `python claude_client.py idea --channel <channel_id> --title "..." --type short|long --key "<key-duy-nhat>"`
- Không sửa kênh, không đụng token OAuth hay database của website. Claude không được đặt trạng thái approved/planned/scheduled/published.
- Mọi lỗi mạng khi báo cáo KHÔNG được làm hỏng việc sản xuất chính: bắt lỗi, ghi chú, tiếp tục.
````

## Kiểm tra sau khi gắn
1. `python claude_client.py ping` trả `ok`.
2. Chạy một lệnh `task ... --status running`, rồi mở website → **Claude & Đồng bộ**: thấy task trong "Đang xử lý" ngay lập tức, không cần tải lại.
