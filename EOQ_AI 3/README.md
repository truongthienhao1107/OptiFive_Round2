# EOQ AI – Dự báo nhu cầu và tối ưu quản trị tồn kho

**AI in Economics 2026 · HCMUTE**

Ứng dụng web hỗ trợ chủ cửa hàng bán lẻ thực phẩm và đồ uống dự báo nhu cầu, xác định thời điểm và lượng đặt hàng phù hợp, kiểm tra các ràng buộc thực tế và đối chiếu hiệu quả của ba chính sách tồn kho. Đây là nguyên mẫu hỗ trợ ra quyết định, không tự động phát đơn cho nhà cung cấp.

## 1. Cấu trúc mã nguồn

```text
EOQ_AI/
├── 01_data_loader.py
├── 02_demand_forecasting.py
├── 03_inventory_management.py
├── 04_policy_simulation.py
├── 05_report_export.py
├── web_flask.py
├── static/
│   ├── css/
│   │   ├── auth.css
│   │   └── decisions.css
│   └── js/
│       ├── firebase-config.js
│       ├── login.js
│       ├── register.js
│       └── decisions.js
├── templates/
│   ├── login.html
│   └── register.html
├── requirements.txt
└── README.md
```

| File | Chức năng |
|---|---|
| `01_data_loader.py` | Đọc Excel, chuẩn hóa tên cột, kiểm tra dữ liệu, phân bổ ngân sách và áp dụng cập nhật ràng buộc. |
| `02_demand_forecasting.py` | Moving Average, Random Forest, kiểm định theo tháng và lựa chọn mô hình. |
| `03_inventory_management.py` | EOQ, chi phí tồn kho, ROP, Safety Stock, phân tích lead time, bốn ràng buộc và lượng đặt khả thi. |
| `04_policy_simulation.py` | Mô phỏng tồn kho theo ngày và đối chiếu chính sách A/B/C. |
| `05_report_export.py` | Tạo báo cáo Excel hai sheet, định dạng Times New Roman. |
| `web_flask.py` | Điều phối module, API, dashboard, bộ nhớ đệm backtest và AI Advisor. |
| `static/`, `templates/` | Giao diện, Firebase Authentication và các thành phần tương tác trên trình duyệt. |

Bản tinh gọn gồm 6 file Python và 16 file mã nguồn/tài liệu tổng cộng. Không kèm Excel mẫu; người dùng tự tải workbook lên. Các thư mục `.cache/`, `.venv/`, `__pycache__/` có thể phát sinh khi sử dụng, không thuộc cấu trúc phân phối ban đầu. Module đánh số được import bằng `importlib`.

## 2. Cài đặt và khởi chạy

Khuyến nghị Python 3.10 trở lên, pip, trình duyệt hiện đại và Internet để sử dụng Firebase, Chart.js và Gemini.

```bash
python -m venv .venv
```

Kích hoạt môi trường ảo trên Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Trên macOS/Linux:

```bash
source .venv/bin/activate
```

Cài đặt và chạy:

```bash
python -m pip install -r requirements.txt
python web_flask.py
```

Mở `http://127.0.0.1:5000` (hoặc cổng được thiết lập qua biến `PORT`). Đăng nhập rồi chọn file Excel.

| Thư viện | Vai trò |
|---|---|
| pandas | Đọc và xử lý dữ liệu |
| numpy | Tính toán số học và thống kê |
| scikit-learn | Random Forest và đánh giá dự báo |
| openpyxl | Đọc/ghi Excel |
| flask | Web và API |
| gunicorn | Máy chủ WSGI khi triển khai Linux/Unix |
| google-genai | Kết nối Gemini |
| joblib | Cache kiểm định |

Gunicorn không cần để chạy Flask local; trên Windows dùng lệnh Flask/Python ở trên. Firebase và Chart.js chạy phía trình duyệt, không nằm trong requirements Python.

## 3. Chuẩn dữ liệu đầu vào

Hệ thống đọc bốn sheet cơ bản, cộng sheet `Lịch đặt Q0` khi cần đối chiếu đầy đủ A/B/C. Các tên cột dưới đây ưu tiên theo workbook `Du_lieu_8_SKU_demo.xlsx` được cung cấp; tên chuẩn nội bộ có thể khác do Data Loader chuẩn hóa.

### 3.1. Dữ liệu bán hàng hằng ngày

| Cột trong Excel | Ý nghĩa |
|---|---|
| Ngày bán | Ngày ghi nhận |
| Mã sản phẩm | Khóa liên kết SKU |
| Đơn vị bán | chai, lon, gói, hộp... |
| Số lượng bán | Lượng bán quan sát, dùng cho dự báo |
| Nhu cầu mô phỏng | Nhu cầu trước giới hạn tồn kho, ưu tiên dùng trong mô phỏng |
| Lượng mất bán | Nhu cầu chưa đáp ứng trong dữ liệu |
| Trạng thái nhu cầu | Trạng thái đáp ứng |
| Tồn đầu ngày | Tồn đầu kỳ khi bắt đầu mô phỏng |
| Nhập trong ngày | Lượng nhận trong ngày |
| Tồn cuối ngày | Tồn cuối ngày lịch sử |

Bắt buộc để đọc: mã sản phẩm, ngày bán, số lượng bán. Để mô phỏng cần thêm tồn đầu ngày hợp lệ và chuỗi nhu cầu đầy đủ trong kỳ. Nếu thiếu `Nhu cầu mô phỏng`, dùng `Số lượng bán` làm đại diện nhu cầu, có thể thấp hơn nhu cầu thật khi hết hàng.

### 3.2. Dữ liệu nhập hàng

| Nhóm | Các cột trong Excel |
|---|---|
| Định danh | Mã đơn nhập; Mã sản phẩm; Nhà cung cấp |
| Thời gian | Ngày đặt hàng; Ngày nhận dự kiến ban đầu; Ngày nhận thực tế |
| Đợt và lô | Đợt; Mã lô; Hạn sử dụng lô |
| Số lượng | Lượng đặt phân theo đợt; Thực nhận; Còn chờ (SR); Đơn vị bán |
| Theo dõi | Trạng thái đợt; Thời gian nhận đủ đơn (ngày); Thời gian đến đợt nhận (ngày); Ghi chú |

Bắt buộc để đọc: mã sản phẩm, ngày đặt hàng, cột ngày nhận thực tế. Đơn chưa nhận có thể để trống ngày nhận thực tế. Giữ mã đơn nhập và nhà cung cấp để tính lead time từ đơn hoàn tất; không coi từng đợt giao là một đơn độc lập. Không dùng thông tin giao hàng sau ngày chốt để ước lượng lead time tại ngày chốt.

### 3.3. Dữ liệu tồn kho hiện tại

Bảng tổng hợp gồm: `Ngày kiểm kê`, `Mã sản phẩm`, `Tên sản phẩm`, `Đơn vị bán`, `Tồn kho thực tế`, `Không thể bán`, `Tồn khả dụng`, `Hàng đang về`, `Còn nợ BO`, `Vị thế tồn IP`, `Tổng sức chứa`, `Sức chứa còn lại`.

Bảng chi tiết theo lô nằm phía dưới cùng sheet; giữ tiêu đề mã lô và hạn sử dụng để Data Loader tự nhận diện. Dữ liệu lô hỗ trợ ước tính khả năng bán theo FEFO (ưu tiên xuất lô hết hạn trước).

- Tồn khả dụng = tồn vật lý trừ hàng không thể bán (nếu chưa có tồn khả dụng trực tiếp).
- IP = tồn khả dụng + hàng đang về − hàng còn nợ chưa giao (BO).
- Sức chứa còn lại trên bảng kiểm kê = tổng sức chứa − tồn vật lý; khi đánh giá lô đặt, còn phải xét hàng đang về.
- Nếu thiếu cột BO, Data Loader cảnh báo và tạm mặc định 0; nên khai báo rõ giá trị thực tế.

### 3.4. Thông số kinh tế và đặt hàng

| Cột trong workbook | Ý nghĩa |
|---|---|
| Mã sản phẩm; Tên sản phẩm; Danh mục; Đơn vị bán; Nhà cung cấp chính | Thông tin SKU |
| Giá mua (đồng/đv) | C, giá mua trên một đơn vị bán |
| Chi phí đặt hàng S (đồng/lần) | Chi phí mỗi đơn |
| I (%/năm) | Tỷ lệ lưu kho năm, lưu dạng thập phân (0,18 = 18%) |
| Chi phí lưu kho H (đồng/đơn vị/năm) | Chi phí lưu kho đơn vị năm |
| Lead time dự kiến (ngày) | Thời gian giao hàng dự kiến |
| Đơn vị bán/thùng | Quy đổi đơn vị nhập/bán |
| Chi phí vốn một đơn hàng C | Cột có trong mẫu; không thay thế giá mua trên một đơn vị bán |
| MOQ (đv bán); Bội đặt (đv bán) | Lượng đặt tối thiểu và quy cách đặt |
| HSD danh nghĩa (ngày) | Hạn sử dụng danh nghĩa, không đồng nghĩa HSD khi nhận |
| Ngừng bán trước HSD (ngày) | Chính sách ngừng bán của cửa hàng |
| Số lượng bán 2 năm; Tỷ trọng bán; Ngân sách SKU (đ) | Căn cứ phân bổ ngân sách |

**Cần bổ sung cột `HSD còn lại khi nhận hàng (ngày)`** để đánh giá ràng buộc HSD. Không dùng HSD danh nghĩa thay cho giá trị này. Thời gian bán an toàn = max(0, HSD còn lại khi nhận − số ngày ngừng bán trước HSD). Ví dụ chính sách ngừng bán trước 7 ngày chỉ áp dụng khi dữ liệu khai báo 7 ngày.

Thông số chung có thể đặt ở phần dưới bảng: ngân sách tổng, số ngày hoạt động trong năm N, mức phục vụ. Nếu không có N, mặc định 250. Nếu chỉ có ngân sách tổng, hệ thống có thể phân bổ theo tỷ trọng bán. Chi phí S và lead time phải được khai báo; cần H hoặc C và I để tính H. Để đánh giá đầy đủ khả thi, khai báo giá mua, ngân sách, sức chứa, MOQ, bội đặt và HSD khi nhận.

### 3.5. Lịch đặt Q0 (bổ sung để mô phỏng A)

Tên sheet chính xác: `Lịch đặt Q0`.

| Mã sản phẩm | Mã đơn nhập | Ngày đặt hàng | Lượng đặt ghi nhận (đv bán) |
|---|---|---|---:|
| SKU001 | VD-001 | 01/12/2025 | 48 |
| SKU001 | VD-002 | 10/12/2025 | 72 |

Hai dòng trên chỉ minh họa định dạng, không phải lịch đặt thực tế. Nhập toàn bộ đơn ghi nhận trong phạm vi đánh giá, theo đơn vị bán, số nguyên dương; mã đơn không trùng trong cùng SKU. Phiên bản hiện tại yêu cầu tối đa một đơn mỗi SKU mỗi ngày. A dùng lượng đặt từng ngày, không yêu cầu Q0 cố định. Không tự suy diễn lượng đặt từ EOQ hoặc tự tạo lịch để lấp dữ liệu thiếu.

### 3.6. Kiểm tra workbook được cung cấp

Kết quả chạy trực tiếp `01_data_loader.py` trên `Du_lieu_8_SKU_demo.xlsx`:

| Chỉ tiêu | Kết quả |
|---|---|
| Số sheet | 4 |
| Số SKU | 8 |
| Lịch sử bán hàng | 01/01/2024–31/12/2025 |
| Dòng bán hàng | 5.848 |
| Dòng nhập hàng (gồm các đợt) | 520 |
| Dòng tồn kho tổng hợp | 8 |
| Dòng tồn theo lô | 10 |
| Ngân sách tổng | 50.000.000 đ |
| N | 354 ngày/năm |
| Mức phục vụ | 95% |
| Kết quả kiểm tra | Warning, không có lỗi Invalid |

Workbook hiện thiếu sheet `Lịch đặt Q0` và cột `HSD còn lại khi nhận hàng (ngày)`. Có thể đọc dữ liệu và tiếp tục phân tích với cảnh báo, nhưng chưa thể đánh giá đầy đủ HSD và chưa thể xuất báo cáo đối chiếu A/B/C hoàn chỉnh. Bổ sung hai phần này trước khi demo chức năng đầy đủ. Không sửa workbook gốc trong lần cập nhật README này.

Ngày cần là giá trị ngày Excel hợp lệ; mã SKU thống nhất giữa các sheet; số lượng và chi phí không âm, các tham số làm mẫu số phải dương. Nếu dùng công thức Excel, hãy mở, tính lại và lưu workbook trước khi upload để giá trị lưu sẵn được cập nhật.

## 4. Quy trình sử dụng

1. Đăng nhập hoặc đăng ký bằng giao diện Firebase.
2. Upload Excel (tối đa 50 MB), kiểm tra kết quả xác thực dữ liệu.
3. Chọn **Không thay đổi – Tiếp tục phân tích** hoặc **Cập nhật điều kiện**. Có thể chỉnh ngân sách khả dụng, sức chứa còn lại, MOQ và HSD còn lại khi nhận hàng theo từng SKU; xác nhận bảng ràng buộc trước khi phân tích.
4. **Tổng quan:** xem quyết định đặt hàng, lượng và tiền nhập theo SKU.
5. **Dự báo nhu cầu:** xem nhu cầu tháng tiếp theo, đường dự báo và kết quả kiểm định.
6. **EOQ & Tồn kho:** xem lượng đặt tối ưu, chi phí, ROP, SS, IP và bốn ràng buộc.
7. **Mô phỏng & so sánh:** chọn kỳ lịch sử, phạm vi và mục tiêu đáp ứng; chạy so sánh, xem kết quả tổng hợp và theo SKU.
8. **AI Advisor:** xem giải thích kết quả, thử kịch bản hoặc đặt câu hỏi khi có Gemini API key.
9. Xuất Excel sau khi có kết quả mô phỏng A/B/C đầy đủ trên dữ liệu hiện tại. Tab **Cài đặt** dùng để chỉnh mô hình, mức phục vụ và API key.

## 5. Phương pháp dự báo và tối ưu

### 5.1. Dự báo nhu cầu

- Moving Average: trung bình 30 ngày gần nhất, điều chỉnh theo hệ số thứ trong tuần từ tối đa 84 ngày gần nhất khi đủ dữ liệu.
- Random Forest: học từ lịch sử, dự báo theo ngày; tổng hợp các ngày thuộc tháng kế tiếp.
- Backtest theo tháng: chỉ dùng lịch sử trước tháng kiểm định; so sánh tổng nhu cầu tháng với thực tế. Các chỉ số gồm MAE, RMSE, MAPE và WAPE. Chế độ tự động ưu tiên RF khi mức cải thiện WAPE so với MA đạt ngưỡng 5% theo logic lựa chọn của code.
- Cache joblib lưu kết quả kiểm định dựa trên nội dung Excel, mã nguồn đọc/dự báo và phiên bản thư viện; không cần huấn luyện lại backtest khi cache còn hợp lệ.

### 5.2. EOQ, ROP và Safety Stock

```text
H = I × C (khi không cung cấp H trực tiếp)
d = D_tháng / số ngày dự báo
D = d × N
EOQ = sqrt(2 × D × S / H)
Chi phí đặt + lưu kho năm = D/Q × S + Q/2 × H
IP = tồn khả dụng + SR − BO
ROP = d × L + SS
```

ROP có bốn trường hợp, với L là lead time bình quân, sd là độ lệch chuẩn nhu cầu ngày, sl là độ lệch chuẩn lead time, z là hệ số mức phục vụ:

| Trường hợp | Safety Stock |
|---|---|
| Cơ bản | 0 |
| A – Nhu cầu biến động | z × sd × sqrt(L) |
| B – Lead time biến động | z × d × sl |
| C – Cả hai biến động | z × sqrt(L × sd² + d² × sl²) |

Lựa chọn tự động dựa trên đóng góp phương sai (L × sd² và d² × sl²), chỉ bỏ thành phần nhỏ nếu sai lệch SS so với công thức đầy đủ không vượt 5% (ngưỡng tỷ trọng 9,75%). CV phục vụ mô tả, không trực tiếp chọn công thức. Công thức đầy đủ giả định nhu cầu ngày và lead time độc lập, với các giả định thống kê phù hợp; khi thiếu dữ liệu, kết quả có thể chỉ mang tính tham chiếu. IP ≤ ROP là tín hiệu xét đặt lại; lượng đề xuất phải qua kiểm tra khả thi.

### 5.3. Bốn ràng buộc thực tế

| Ràng buộc | Cách sử dụng |
|---|---|
| Ngân sách | Giới hạn tiền mua theo SKU và ngân sách chung |
| Sức chứa kho | Xét tồn vật lý, hàng đang về và sức chứa tối đa |
| MOQ và bội đặt | Lượng tối thiểu, số lượng theo quy cách đặt |
| Hạn sử dụng | Ước tính lượng có thể bán trong thời gian an toàn, xét tồn hiện có theo FEFO khi có dữ liệu |

EOQ lý thuyết là mốc tham chiếu. Hệ thống chọn lượng đặt khả thi theo chi phí đặt và lưu kho, không mặc định đặt đúng EOQ nếu vi phạm giới hạn. HSD là giới hạn ước tính, không phải bảo đảm hàng sẽ bán hết trước hạn.

## 6. Mô phỏng và đối chiếu ba chính sách

| Chính sách | Cách ra quyết định |
|---|---|
| A – Hiện tại | Ngày đặt và lượng đặt ghi nhận từ Lịch đặt Q0 |
| B – EOQ/ROP truyền thống | Nhu cầu lịch sử, EOQ làm tròn đến đơn vị bán và ROP truyền thống |
| C – Dự báo + tối ưu | Dự báo tháng, ROP theo biến động và chọn lô khả thi |

Các ký hiệu A/B/C ở bảng này là chính sách mô phỏng, khác với A/B/C trong công thức ROP.

Cả ba dùng cùng chuỗi nhu cầu và điều kiện kiểm thử. Nhận hàng đầu ngày, phục vụ nhu cầu, xét đặt cuối ngày. Tồn đầu lấy từ lịch sử và giả định bán được, BO đầu kỳ bằng 0; đơn đang về trước kỳ được mang sang. Lead time đơn mới lấy từ lịch sử trước kỳ, làm tròn lên và sớm nhất nhận hôm sau. Ngân sách làm mới theo tháng, ưu tiên thứ tự SKU khi tranh ngân sách; đơn không đạt ràng buộc cứng bị từ chối. C áp dụng trần HSD ước tính, A/B có thể ghi cảnh báo. Lịch đặt A là quyết định lịch sử được tái hiện trong điều kiện mô phỏng, không phải bản sao tuyệt đối của hoạt động thực tế.

Chi phí trong kỳ = phí đặt hàng + phí lưu kho; tiền mua hàng theo dõi riêng. Tỷ lệ đáp ứng = lượng bán được ngay / tổng nhu cầu. Thiếu hàng được xem là mất bán; không quy đổi trực tiếp thành doanh thu hoặc lợi nhuận. Kết luận chọn chi phí thấp nhất trong nhóm đủ căn cứ, đạt mục tiêu đáp ứng và không có đề xuất bị từ chối. Không mặc định C luôn thắng hoặc luôn tiết kiệm chi phí. Nếu các SKU có đơn vị khác nhau, cần xem thêm chỉ tiêu từng SKU.

## 7. Báo cáo Excel đầu ra

File `Ket_qua_EOQ.xlsx` chỉ gồm:

- **Tóm tắt & Đối chiếu:** kỳ mô phỏng, mục tiêu đáp ứng, số SKU, chi phí, chênh lệch so với A, tỷ lệ đáp ứng, thiếu hụt, số đơn của A/B/C và kết luận tự động.
- **Chi tiết theo sản phẩm:** mỗi SKU một dòng; thông tin sản phẩm, mô hình áp dụng, kết quả A/C, chênh lệch chi phí, lượng hàng giảm thiếu và cảnh báo HSD; có công thức Excel, AutoFilter và Freeze Panes.

Font Times New Roman, định dạng VNĐ, số nguyên và phần trăm; không xuất nhật ký ngày hay biến thống kê trung gian. Chênh lệch chi phí = chi phí phương án − chi phí A (dương là tăng chi phí), khác dấu với chỉ tiêu tiết kiệm trên Web. Cảnh báo HSD là số đơn có rủi ro trong mô phỏng, không phải số lô cận hạn thực tế đã xác minh. Nếu thay đổi dữ liệu hoặc điều kiện, chạy lại mô phỏng trước khi xuất.

## 8. AI Advisor và cấu hình xác thực

AI Advisor diễn giải số liệu đã tính; không thay thế thuật toán tối ưu. Có thể nhập Gemini API key ở Cài đặt hoặc đặt biến môi trường trước khi chạy:

```powershell
$env:GEMINI_API_KEY="YOUR_GEMINI_API_KEY"
python web_flask.py
```

macOS/Linux:

```bash
export GEMINI_API_KEY="YOUR_GEMINI_API_KEY"
python web_flask.py
```

Nếu thiếu key hoặc gọi API không thành công, báo cáo cục bộ vẫn có thể dùng; câu hỏi tự do cần kết nối Gemini thành công. Model Gemini được cấu hình trong `web_flask.py`, cần kiểm tra quyền truy cập model của API key. Không đưa key thật vào README hoặc kho mã nguồn công khai.

Firebase được cấu hình tại `static/js/firebase-config.js`. Bật các phương thức đăng nhập cần dùng trong Firebase Console; với tên miền ngrok/hosting, bổ sung tên miền được phép xác thực. Không coi đăng nhập phía trình duyệt là bảo vệ đầy đủ cho API backend.

## 9. Giới hạn triển khai

- Đây là MVP chạy local, trạng thái dữ liệu nằm trong bộ nhớ tiến trình Flask; chưa có cơ chế cô lập dữ liệu theo người dùng ở backend. Không triển khai công khai với dữ liệu nhạy cảm khi chưa bổ sung xác thực API, quản lý phiên và phân quyền.
- Lệnh chạy hiện bật debug/auto reload; tắt debug trước khi công khai. Không chạy nhiều worker độc lập với trạng thái RAM hiện tại nếu chưa thiết kế lưu trữ dùng chung.
- Dữ liệu mẫu có trường nhu cầu mô phỏng, không được trình bày như bằng chứng khảo sát thực địa. Kết quả mô phỏng phụ thuộc giả định, chất lượng lịch sử và các giới hạn nhập vào.
- EOQ/ROP và kiểm tra ràng buộc là thuật toán định lượng; MA/RF cung cấp dự báo, Gemini hỗ trợ diễn giải. Người quản lý chịu trách nhiệm quyết định cuối cùng.
