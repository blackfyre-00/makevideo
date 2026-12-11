# AI Video Maker (stock footage + Thai/English voice)

## เริ่มใช้ (Windows, ไม่ต้อง activate venv)
1. ติดตั้ง Python และ ffmpeg (`winget install Gyan.FFmpeg`) แล้วเปิดเทอร์มินัลใหม่ เช็กด้วย `ffmpeg -version`
2. ดับเบิลคลิก `setup.bat` (ทำครั้งเดียว) แล้วดับเบิลคลิก `run.bat` เพื่อเปิดหน้าเว็บ
3. ใส่ `GEMINI_API_KEY` (aistudio.google.com) และ `PIXABAY_API_KEY` (pixabay.com/api/docs) ที่แถบซ้ายของหน้าเว็บ

## เทอร์มินัล
    venv\Scripts\python.exe make_video.py "หัวข้อ" --type story --format short --duration 45
    venv\Scripts\python.exe make_video.py "หัวข้อ" --format long --duration 600 --resume   (ทำต่อจากงานที่ค้าง)
    venv\Scripts\python.exe make_video.py --selftest

## ถ้าติดปัญหา
- ไม่พบ ffmpeg/ffprobe: ติดตั้งแล้วเปิดเทอร์มินัลใหม่
- Gemini error: ข้อความจะบอกสาเหตุ (โมเดลถูกปิดจะสลับโมเดลให้เอง, ตั้งเองได้ด้วย GEMINI_MODEL)
- งานล้มกลางทาง: รันใหม่ด้วย `--resume` (หรือติ๊ก "ทำต่อจากงานที่ค้างไว้" ในหน้าเว็บ) โดยตั้งค่าเหมือนเดิมทุกอย่าง
- ฟอนต์ไทย Kanit (SIL OFL) โหลดอัตโนมัติครั้งแรกไปไว้ในโฟลเดอร์ `fonts/`
- ฟุตเทจจาก Pixabay แคชไว้ใน `cache/`, ผลลัพธ์อยู่ใน `out/` (หน้าเว็บ) หรือไฟล์ตาม `--out` (เทอร์มินัล)
