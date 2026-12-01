# Hướng dẫn chạy nhanh

1. Giải nén project, mở terminal tại thư mục chứa `app.py`.
2. Windows PowerShell / Terminal:
   ```powershell
   cd 'C:/download_link'
   python app.py
   ```
3. Mở `http://127.0.0.1:5000/client/login.html` để đăng nhập.
4. Tài khoản demo: `staff / staff123`; quản trị viên: `admin / admin123`; khách hàng: `customer / customer123`.

`init_db()` được gọi khi chạy `python app.py`; SQLite schema và dữ liệu demo được khởi tạo theo các script trong `database/`. Chỉ dùng thông tin đăng nhập demo cho môi trường học tập.
