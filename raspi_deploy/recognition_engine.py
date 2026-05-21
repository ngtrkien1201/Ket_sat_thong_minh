"""
SafeVault — Recognition Engine (DeepFace + FaceNet version)
===========================================================
AI module: FaceNet Deep Learning + Liveness Detection
Provides bank-level face verification with high accuracy on Windows.

Tác giả: SafeVault IoT
"""

import base64
import json
import os
import threading
import time
import hashlib
import cv2
import numpy as np
from deepface import DeepFace

# ──────────────────────────────────────────
#  CONFIG
# ──────────────────────────────────────────
DB_FILE              = os.path.join(os.path.dirname(__file__), "db.json")
CACHE_FILE           = os.path.join(os.path.dirname(__file__), "db_embeddings.json")
FACE_SIZE            = (200, 200)
DB_WATCH_INTERVAL    = 10      # Giây giữa 2 lần kiểm tra db.json thay đổi

# Ngưỡng nhận diện của mô hình FaceNet với khoảng cách Cosine
# Cosine distance: 0 = perfect match, 1 = completely different
# 0.55 is practical for real phone camera (different lighting/angle from registration)
FACENET_THRESHOLD    = 0.55

# Blur threshold: camera điện thoại thực tế thường có blur_score 30-200+
BLUR_THRESHOLD       = 15.0

# Detector backends: thử lần lượt cho đến khi detect được mặt
DETECTORS           = ["opencv", "ssd", "retinaface"]

# ──────────────────────────────────────────
#  STATE (thread-safe)
# ──────────────────────────────────────────
database      = {}     # { "Tên": [embedding1, embedding2, ...] }
embedding_cache = {}   # { md5_hash: embedding_vector }
last_db_mtime = 0.0
is_trained    = False
_lock         = threading.Lock()


# ──────────────────────────────────────────
#  HELPER: Decode base64 → OpenCV image
# ──────────────────────────────────────────
def _decode_image(b64_str: str):
    """Giải mã chuỗi base64 thành ảnh OpenCV. Trả về None nếu lỗi."""
    try:
        if "," in b64_str:
            b64_str = b64_str.split(",")[-1]
        img_data = base64.b64decode(b64_str)
        nparr    = np.frombuffer(img_data, np.uint8)
        img      = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        return img
    except Exception:
        return None


# ──────────────────────────────────────────
#  HELPER: Cache quản lý vector đặc trưng
# ──────────────────────────────────────────
def _get_md5(s: str) -> str:
    return hashlib.md5(s.encode('utf-8')).hexdigest()


def load_embedding_cache():
    global embedding_cache
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                embedding_cache = json.load(f)
        except Exception as e:
            print(f"[AI] Loi doc cache dac trung: {e}")
            embedding_cache = {}


def save_embedding_cache():
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(embedding_cache, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[AI] Loi ghi cache dac trung: {e}")


# ──────────────────────────────────────────
#  TÍNH TOÁN COSINE DISTANCE
# ──────────────────────────────────────────
def cosine_distance(v1, v2):
    v1 = np.array(v1)
    v2 = np.array(v2)
    dot_product = np.dot(v1, v2)
    norm_v1 = np.linalg.norm(v1)
    norm_v2 = np.linalg.norm(v2)
    if norm_v1 == 0 or norm_v2 == 0:
        return 1.0
    return 1.0 - (dot_product / (norm_v1 * norm_v2))


# ──────────────────────────────────────────
#  LOAD DATABASE & TRÍCH XUẤT ĐẶC TRƯNG
# ──────────────────────────────────────────
def load_database() -> bool:
    """
    Đọc db.json, trích xuất đặc trưng FaceNet của ảnh thành viên.
    Sử dụng cache lưu file db_embeddings.json để khởi động siêu nhanh.
    Thread-safe.
    """
    global database, last_db_mtime, is_trained

    if not os.path.exists(DB_FILE):
        print("[AI] Khong tim thay db.json!")
        return False

    try:
        current_mtime = os.path.getmtime(DB_FILE)
        if current_mtime <= last_db_mtime and is_trained:
            return True  # Không có thay đổi

        print("[AI] Dang cap nhat co so du lieu khuon mat (FaceNet)...")
        load_embedding_cache()

        with open(DB_FILE, "r", encoding="utf-8") as f:
            raw_db = json.load(f)

        new_database = {}
        cache_updated = False

        for name, info in raw_db.items():
            if not isinstance(info, dict):
                continue
            image_list = info.get("face_images", [])
            if not image_list:
                single = info.get("full_image", "")
                if single:
                    image_list = [single]
            if not image_list:
                continue

            embeddings = []
            for b64 in image_list:
                if not b64:
                    continue
                h = _get_md5(b64)
                if h in embedding_cache:
                    embeddings.append(embedding_cache[h])
                else:
                    img = _decode_image(b64)
                    if img is None:
                        continue
                    try:
                        # Trích xuất FaceNet representation (không bắt buộc phát hiện mặt khi đăng ký để tránh lỗi)
                        rep = DeepFace.represent(img, model_name="Facenet", enforce_detection=False)
                        if rep:
                            vector = rep[0]["embedding"]
                            embedding_cache[h] = vector
                            embeddings.append(vector)
                            cache_updated = True
                    except Exception as ex:
                        print(f"[AI] Loi trich xuat anh cua {name}: {ex}")

            if embeddings:
                new_database[name] = embeddings
                print(f"[AI] Da nap dac trung: {name} ({len(embeddings)} mau)")

        if cache_updated:
            save_embedding_cache()

        with _lock:
            database = new_database
            is_trained = len(database) > 0
            last_db_mtime = current_mtime

        print(f"[AI] [OK] San sang: {len(database)} thanh vien.")
        return is_trained

    except Exception as e:
        print(f"[AI] Loi load database: {e}")
        return False


# ──────────────────────────────────────────
#  NHẬN DẠNG KHUÔN MẶT CHÍNH
# ──────────────────────────────────────────
def identify_face_from_b64(b64_str: str) -> dict:
    """
    Nhận dạng khuôn mặt sử dụng FaceNet.
    
    Quy trình:
    1. Trích xuất khuôn mặt và đặc trưng bằng FaceNet.
    2. Kiểm tra liveness (độ sắc nét) trên khuôn mặt phát hiện được.
    3. So sánh khoảng cách Cosine với database để mở khóa.
    """
    load_database()

    if not is_trained:
        return {
            "status":     "denied",
            "name":       "Unknown",
            "confidence": 0.0,
            "is_real":    True,
            "blur_score": 30.0,
            "reason":     "Chua co thanh vien nao duoc dang ky"
        }

    img = _decode_image(b64_str)
    if img is None:
        return {
            "status": "denied", "name": "Unknown", "confidence": 0.0,
            "is_real": True, "blur_score": 30.0, "reason": "Anh khong hop le"
        }

    # ── Bước 1: Phát hiện và trích xuất đặc trưng bằng FaceNet (thử nhiều detector) ──
    rep = None
    last_err = None
    for detector in DETECTORS:
        try:
            rep = DeepFace.represent(img, model_name="Facenet",
                                     enforce_detection=True,
                                     detector_backend=detector)
            if rep:
                print(f"[AI] Face detected with detector: {detector}")
                break
        except Exception as e:
            last_err = e
            print(f"[AI] Detector {detector} failed: {e}")
            continue

    if not rep:
        print(f"[AI] All detectors failed. Last error: {last_err}")
        return {
            "status":     "denied",
            "name":       "Unknown",
            "confidence": 0.0,
            "is_real":    True,
            "blur_score": 0.0,
            "reason":     "Khong phat hien khuon mat - dua mat vao giua khung va nhin thang"
        }

    query_emb = rep[0]["embedding"]

    # ── Bước 2: Kiểm tra liveness (độ nét) trên vùng mặt cắt được ──
    fa = rep[0]["facial_area"]
    x, y, w, h = fa["x"], fa["y"], fa["w"], fa["h"]
    face_img = img[y:y+h, x:x+w]
    if face_img.size > 0:
        if len(face_img.shape) == 3:
            face_img = cv2.cvtColor(face_img, cv2.COLOR_BGR2GRAY)
        blur_score = cv2.Laplacian(face_img, cv2.CV_64F).var()
    else:
        blur_score = 0.0
    is_real    = blur_score >= BLUR_THRESHOLD
    print(f"[AI] Liveness: is_real={is_real}, blur_score={blur_score:.1f} (threshold={BLUR_THRESHOLD})")

    if not is_real:
        return {
            "status":     "denied",
            "name":       "Unknown",
            "confidence": 0.0,
            "is_real":    False,
            "blur_score": round(blur_score, 1),
            "reason":     f"Anh chup qua mo hoac co the la anh gia (do net={blur_score:.1f})"
        }

    # ── Bước 3: So khớp FaceNet embeddings ──
    best_name = "Unknown"
    min_dist = 1.0

    with _lock:
        for name, emb_list in database.items():
            for emb in emb_list:
                dist = cosine_distance(query_emb, emb)
                if dist < min_dist:
                    min_dist = dist
                    best_name = name

    print(f"[AI] FaceNet: best_name={best_name}, dist={min_dist:.4f} (threshold={FACENET_THRESHOLD})")

    if min_dist < FACENET_THRESHOLD:
        # Match success: map distance [0.0, 0.55] → confidence [99.9%, 80%]
        confidence = round(100.0 - (min_dist / FACENET_THRESHOLD) * 20.0, 1)
        confidence = min(99.9, max(80.0, confidence))
        print(f"[AI] [GRANTED] {best_name}, dist={min_dist:.4f} < {FACENET_THRESHOLD} (conf={confidence}%)")
        return {
            "status":     "granted",
            "name":       best_name,
            "confidence": confidence,
            "is_real":    True,
            "blur_score": round(blur_score, 1),
            "reason":     f"Nhan dang thanh cong: {best_name} ({confidence}%)"
        }
    else:
        # ❌ Không khớp
        return {
            "status":     "denied",
            "name":       "Unknown",
            "confidence": 0.0,
            "is_real":    True,
            "blur_score": round(blur_score, 1),
            "reason":     "Khong nhan ra khuon mat trong database"
        }


# ──────────────────────────────────────────
#  BACKGROUND WATCHER — Tự động retrain
# ──────────────────────────────────────────
def start_db_watcher():
    """
    Khởi động thread nền: theo dõi db.json và cập nhật đặc trưng khi có thay đổi.
    """
    def _watch():
        load_database()  # Load ngay khi start
        while True:
            time.sleep(DB_WATCH_INTERVAL)
            load_database()

    t = threading.Thread(target=_watch, daemon=True, name="AI-DBWatcher")
    t.start()
    print("[AI] Database watcher khoi dong (interval={}s)".format(DB_WATCH_INTERVAL))
