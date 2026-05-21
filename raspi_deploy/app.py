from flask import Flask, request, jsonify, send_from_directory, Response
import json, time, os, threading, queue
import paho.mqtt.client as mqtt_client
import recognition_engine  # ← AI module mới

app = Flask(__name__, static_folder='static')

DB_FILE  = os.path.join(os.path.dirname(__file__), "db.json")
LOG_FILE = os.path.join(os.path.dirname(__file__), "log.json")

# ──────────────────────────────────────────
#  CẤU HÌNH MQTT
# ──────────────────────────────────────────
MQTT_BROKER  = "broker.hivemq.com"
MQTT_PORT    = 1883
MQTT_PREFIX  = "smartlock/quang_1307"
TOPIC_COMMAND   = f"{MQTT_PREFIX}/command"
TOPIC_STATUS    = f"{MQTT_PREFIX}/status"
TOPIC_HEARTBEAT = f"{MQTT_PREFIX}/heartbeat"

esp_online     = False
mqtt_client_   = None
mqtt_connected = False

# ── Trạng thái xác thực Layer 2 ──
waiting_for_face  = False
face_fail_count   = 0
_face_timeout_timer = None

def _reset_face_wait():
    global waiting_for_face, face_fail_count
    if waiting_for_face:
        waiting_for_face = False
        face_fail_count  = 0
        print("[APP] Timeout 15s: Huy cho quet khuon mat.")

# ── Vault Session State Machine ──
vault_open         = False     # Két đang mở?
current_member     = ""        # Tên người mở két
vault_start_time   = 0         # Timestamp bắt đầu phiên

# ──────────────────────────────────────────
#  MQTT CALLBACKS
# ──────────────────────────────────────────
def on_connect(client, userdata, flags, reason_code, properties):
    global mqtt_connected
    if reason_code == 0:
        mqtt_connected = True
        client.subscribe(TOPIC_STATUS)
        client.subscribe(TOPIC_HEARTBEAT)
        print("[MQTT] Ket noi thanh cong")
    else:
        mqtt_connected = False
        print(f"[MQTT] Ket noi that bai, code={reason_code}")

def on_message(client, userdata, msg):
    global esp_online
    try:
        payload = json.loads(msg.payload.decode())
        topic   = msg.topic
        print(f"[MQTT] Nhan [{topic}]: {payload}")

        if topic == TOPIC_HEARTBEAT:
            esp_online = True

        elif topic == TOPIC_STATUS:
            event  = payload.get("event", "")
            trigger = payload.get("trigger", "esp")
            esp_online = True

            # Layer 1 OK → chờ quét mặt từ điện thoại
            if event == "request_face":
                global waiting_for_face, face_fail_count, _face_timeout_timer
                waiting_for_face = True
                face_fail_count  = 0
                if _face_timeout_timer:
                    _face_timeout_timer.cancel()
                _face_timeout_timer = threading.Timer(15.0, _reset_face_wait)
                _face_timeout_timer.start()
                print("[APP] Layer 1 OK -> Yeu cau quet mat tu dien thoai")
                # Push SSE để trang mobile tự động bật camera
                sse_push("face_request", {
                    "message": "Vui lòng quét khuôn mặt",
                    "time": time.strftime("%H:%M:%S")
                })

            # Cảnh báo xâm nhập từ ESP32 (SW-420)
            elif event == "intrusion":
                log_data = {
                    "user": "Hệ thống",
                    "status": "intrusion",
                    "type": "intrusion",
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "timestamp": time.time()
                }
                threading.Thread(target=save_log, args=(log_data,), daemon=True).start()
                sse_push("intrusion_alert", {
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "message": "Phát hiện rung/va đập bất thường vào két sắt!"
                })
                print("[APP] [WARN] CANH BAO XAM NHAP!")

            elif event in ("unlocked", "locked"):
                log_data = {
                    "user": f"ESP ({trigger})",
                    "status": "granted" if event == "unlocked" else "locked",
                    "type": "esp_event", "event": event,
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "timestamp": time.time()
                }
                threading.Thread(target=save_log, args=(log_data,), daemon=True).start()

    except Exception as e:
        print(f"[MQTT] Loi xu ly message: {e}")

def on_disconnect(client, userdata, flags, reason_code, properties):
    global esp_online, mqtt_connected
    esp_online = mqtt_connected = False
    print(f"[MQTT] Ngat ket noi, code={reason_code}")

# ──────────────────────────────────────────
#  KHỞI ĐỘNG MQTT
# ──────────────────────────────────────────
def start_mqtt():
    global mqtt_client_
    while True:
        try:
            cid    = f"flask-safevault-{os.getpid()}"
            client = mqtt_client.Client(mqtt_client.CallbackAPIVersion.VERSION2, client_id=cid)
            client.on_connect    = on_connect
            client.on_message    = on_message
            client.on_disconnect = on_disconnect
            client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)
            mqtt_client_ = client
            client.loop_forever()
        except Exception as e:
            print(f"[MQTT] Loi: {e}. Thu lai sau 5s...")
            time.sleep(5)

_mqtt_thread = threading.Thread(target=start_mqtt, daemon=True)
_mqtt_thread.start()

# Khởi động AI engine
recognition_engine.start_db_watcher()

# ──────────────────────────────────────────
#  MQTT PUBLISH
# ──────────────────────────────────────────
def mqtt_publish_command(action: str, user: str = "Unknown"):
    if mqtt_client_ is None: return False
    for _ in range(8):
        if mqtt_connected: break
        time.sleep(0.5)
    if not mqtt_connected: return False
    try:
        payload = json.dumps({"action": action, "user": user, "time": time.strftime("%H:%M")})
        result  = mqtt_client_.publish(TOPIC_COMMAND, payload, qos=1)
        result.wait_for_publish(timeout=5)
        ok = result.is_published()
        print(f"[MQTT] Publish {'OK' if ok else 'FAILED'}: {payload}")
        return ok
    except Exception as e:
        print(f"[MQTT] Publish error: {e}")
        return False

# ──────────────────────────────────────────
#  SSE — SERVER-SENT EVENTS
# ──────────────────────────────────────────
_sse_lock        = threading.Lock()
_sse_subscribers = []

def sse_push(event_type: str, data: dict):
    msg = f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    with _sse_lock:
        dead = []
        for q in _sse_subscribers:
            try:    q.put_nowait(msg)
            except: dead.append(q)
        for q in dead: _sse_subscribers.remove(q)

# ──────────────────────────────────────────
#  HELPERS
# ──────────────────────────────────────────
def load_db():
    try:
        with open(DB_FILE, "r", encoding="utf-8") as f: return json.load(f)
    except: return {}

def save_db(db):
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, indent=4, ensure_ascii=False)

def load_logs():
    try:
        with open(LOG_FILE, "r", encoding="utf-8") as f: return json.load(f)
    except: return []

def save_log(data):
    logs = load_logs()
    logs.insert(0, data)
    with open(LOG_FILE, "w", encoding="utf-8") as f:
        json.dump(logs, f, indent=4, ensure_ascii=False)

# ──────────────────────────────────────────
#  SERVE FRONTEND
# ──────────────────────────────────────────
@app.route("/")
def index():
    return send_from_directory("static", "index.html")

@app.route("/mobile")
def mobile():
    """Trang quét mặt tối ưu cho điện thoại."""
    return send_from_directory("static", "mobile_scan.html")

# ──────────────────────────────────────────
#  MOBILE SCAN — nhận ảnh từ điện thoại → AI
# ──────────────────────────────────────────
@app.route("/mobile/scan", methods=["POST"])
def mobile_scan():
    """
    Nhận ảnh base64 từ camera điện thoại.
    Chạy AI nhận dạng (LBPH + liveness).
    Nếu waiting_for_face=True → thực hiện mở két.
    """
    global waiting_for_face, face_fail_count
    global vault_open, current_member, vault_start_time
    try:
        data    = request.json or {}
        b64_img = data.get("image", "")
        if not b64_img:
            return jsonify({"status": "error", "message": "Không có ảnh"}), 400

        # ── AI nhận dạng ──
        result = recognition_engine.identify_face_from_b64(b64_img)
        user   = result["name"]
        status = result["status"]

        print(f"[SCAN] Ket qua AI: {result['reason']}")

        # ── Ghi log ──
        log_data = {
            "user": user, "status": status, "type": "access",
            "confidence": result.get("confidence", 0),
            "is_real": result.get("is_real", True),
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "timestamp": time.time()
        }
        threading.Thread(target=save_log, args=(log_data,), daemon=True).start()

        # ── Xử lý kết quả ──
        if waiting_for_face:
            if status == "granted":
                # Cập nhật access count
                db = load_db()
                if user in db:
                    db[user]["access_count"] = db[user].get("access_count", 0) + 1
                    db[user]["last_access"]  = time.strftime("%Y-%m-%d %H:%M:%S")
                    save_db(db)

                # Vault session
                vault_open       = True
                current_member   = user
                vault_start_time = time.time()

                # Gửi lệnh mở két qua MQTT → ESP32 → STM32 → Servo
                mqtt_publish_command("unlock_door2", user)

                waiting_for_face = False
                face_fail_count  = 0
                if _face_timeout_timer:
                    _face_timeout_timer.cancel()

                print(f"[APP] [OK] Ket mo boi: {user} ({result['confidence']}%)")

                # Push SSE cập nhật dashboard
                sse_push("vault_update", {
                    "open": True, "member": user,
                    "start_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "timestamp": vault_start_time
                })

            elif status == "denied":
                face_fail_count += 1
                print(f"[APP] [FAIL] Xac minh that bai lan {face_fail_count}/3")
                if face_fail_count >= 3:
                    mqtt_publish_command("temp_lock")
                    waiting_for_face = False
                    face_fail_count  = 0
                    print("[APP] Khoa tam 3 lan that bai")
                else:
                    mqtt_publish_command("fail_door2", user)
        else:
            print("[APP] Nhan anh nhung khong dang cho xac thuc. Bo qua.")

        # Push SSE nhận dạng real-time cho dashboard
        sse_push("recognize", {
            "user": user, "status": status,
            "confidence": result.get("confidence", 0),
            "is_real": result.get("is_real", True),
            "reason": result.get("reason", ""),
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "vault_open": vault_open
        })

        return jsonify({
            "status": status,
            "name": user,
            "confidence": result.get("confidence", 0),
            "is_real": result.get("is_real", True),
            "reason": result.get("reason", ""),
            "unlock": status == "granted"
        })

    except Exception as e:
        print(f"[SCAN] Loi: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500

# ──────────────────────────────────────────
#  INTRUSION ALERT (SW-420 từ ESP32)
# ──────────────────────────────────────────
@app.route("/intrusion", methods=["POST"])
def intrusion():
    """Nhận cảnh báo xâm nhập từ ESP32 (cảm biến rung SW-420)."""
    log_data = {
        "user": "Hệ thống",
        "status": "intrusion",
        "type": "intrusion",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "timestamp": time.time()
    }
    save_log(log_data)
    sse_push("intrusion_alert", {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "message": "Phát hiện rung/va đập bất thường!"
    })
    return jsonify({"status": "ok"})

# ──────────────────────────────────────────
#  VAULT STATUS
# ──────────────────────────────────────────
@app.route("/vault/status", methods=["GET"])
def vault_status():
    elapsed = int(time.time() - vault_start_time) if vault_open and vault_start_time > 0 else 0
    return jsonify({
        "open": vault_open, "member": current_member,
        "start_time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(vault_start_time)) if vault_start_time > 0 else "",
        "elapsed_sec": elapsed, "timestamp": vault_start_time
    })

@app.route("/vault/close", methods=["POST"])
def vault_close():
    """Admin đóng két từ web dashboard."""
    global vault_open, current_member, vault_start_time
    if not vault_open:
        return jsonify({"status": "error", "message": "Két đang đóng"}), 400

    old_member = current_member
    elapsed    = int(time.time() - vault_start_time) if vault_start_time > 0 else 0
    sent       = mqtt_publish_command("close_vault", old_member)

    log_data = {
        "user": old_member, "status": "vault_closed", "type": "vault_session",
        "elapsed_sec": elapsed,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"), "timestamp": time.time()
    }
    save_log(log_data)

    vault_open = False; current_member = ""; vault_start_time = 0

    sse_push("vault_update", {"open": False, "member": "", "closed_by": old_member, "elapsed_sec": elapsed})
    return jsonify({"status": "success", "message": "Đã đóng két", "mqtt_sent": sent})

# ──────────────────────────────────────────
#  TRẠNG THÁI LAYER 2 + TEST
# ──────────────────────────────────────────
@app.route("/status", methods=["GET"])
def get_status():
    return jsonify({"waiting_for_face": waiting_for_face})

@app.route("/test_face", methods=["POST"])
def test_face():
    global waiting_for_face, face_fail_count, _face_timeout_timer
    waiting_for_face = True; face_fail_count = 0
    if _face_timeout_timer: _face_timeout_timer.cancel()
    _face_timeout_timer = threading.Timer(15.0, _reset_face_wait)
    _face_timeout_timer.start()
    sse_push("face_request", {"message": "Test: Vui lòng quét khuôn mặt", "time": time.strftime("%H:%M:%S")})
    return jsonify({"status": "ok", "message": "Đã kích hoạt Layer 2!"})

# ──────────────────────────────────────────
#  ĐĂNG KÝ THÀNH VIÊN
# ──────────────────────────────────────────
@app.route("/register", methods=["POST"])
def register():
    try:
        data      = request.json
        name      = data.get("name", "").strip()
        images    = data.get("images", [])
        img_b64   = data.get("image", "")
        if not name:
            return jsonify({"status": "error", "message": "Tên không được để trống"}), 400
        if not images and img_b64: images = [img_b64]
        if not images:
            return jsonify({"status": "error", "message": "Cần ít nhất 1 ảnh"}), 400

        db = load_db()
        if name not in db:
            db[name] = {"registered_at": time.strftime("%Y-%m-%d %H:%M:%S"), "access_count": 0,
                        "full_image": images[0], "face_images": images}
        else:
            db[name].update({"full_image": images[0], "face_images": images})
        save_db(db)

        save_log({"user": name, "status": "registered", "type": "register",
                  "image_count": len(images), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "timestamp": time.time()})
        return jsonify({"status": "success", "message": f"Đã đăng ký {name} với {len(images)} ảnh!"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

# ──────────────────────────────────────────
#  LOG (từ script AI cũ — giữ backward compat)
# ──────────────────────────────────────────
@app.route("/log", methods=["POST"])
def log():
    try:
        data   = request.json
        user   = data.get("user", "Unknown")
        status = data.get("status", "unknown")
        log_data = {"user": user, "status": status, "type": "access",
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"), "timestamp": time.time()}
        save_log(log_data)
        if status == "granted":
            db = load_db()
            if user in db:
                db[user]["access_count"] = db[user].get("access_count", 0) + 1
                db[user]["last_access"]  = time.strftime("%Y-%m-%d %H:%M:%S")
                save_db(db)
        return jsonify({"status": "logged"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

# ──────────────────────────────────────────
#  USERS / LOGS / STATS
# ──────────────────────────────────────────
@app.route("/users", methods=["GET"])
def users():
    db = load_db()
    return jsonify([{"name": n, "registered_at": i.get("registered_at","N/A"),
                     "access_count": i.get("access_count",0), "last_access": i.get("last_access","Chưa"),
                     "avatar": i.get("full_image","")} for n, i in db.items()])

@app.route("/users/<name>", methods=["DELETE"])
def delete_user(name):
    try:
        db = load_db()
        if name in db: del db[name]; save_db(db); return jsonify({"status": "success"})
        return jsonify({"status": "error", "message": "Không tìm thấy"}), 404
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/logs", methods=["GET"])
def logs(): return jsonify(load_logs())

@app.route("/logs/clear", methods=["DELETE"])
def clear_logs():
    with open(LOG_FILE, "w") as f: json.dump([], f)
    return jsonify({"status": "success"})

@app.route("/stats", methods=["GET"])
def stats():
    db   = load_db(); logs = load_logs()
    return jsonify({
        "total_users":  len(db),
        "total_access": len([l for l in logs if l.get("type") == "access"]),
        "granted":      len([l for l in logs if l.get("status") == "granted"]),
        "denied":       len([l for l in logs if l.get("status") == "denied"]),
        "intrusions":   len([l for l in logs if l.get("type") == "intrusion"])
    })

# ──────────────────────────────────────────
#  EMERGENCY UNLOCK
# ──────────────────────────────────────────
@app.route("/unlock", methods=["POST"])
def unlock():
    sent = mqtt_publish_command("unlock", "Khẩn cấp Web")
    save_log({"user": "Khẩn cấp (Web)", "status": "granted", "type": "emergency",
              "time": time.strftime("%Y-%m-%d %H:%M:%S"), "timestamp": time.time()})
    return jsonify({"status": "success", "message": "Đã gửi lệnh mở khẩn cấp", "mqtt_sent": sent})

@app.route("/unlock_door2", methods=["POST"])
def unlock_door2():
    data = request.json or {}
    user = data.get("user", "Khẩn cấp (Web)")
    sent = mqtt_publish_command("unlock_door2", user)
    save_log({"user": user, "status": "granted", "type": "emergency_vault",
              "time": time.strftime("%Y-%m-%d %H:%M:%S"), "timestamp": time.time()})
    return jsonify({"status": "success", "message": "Đã mở két khẩn cấp", "mqtt_sent": sent})

# ──────────────────────────────────────────
#  SSE ENDPOINT
# ──────────────────────────────────────────
@app.route("/events")
def events():
    def stream():
        q = queue.Queue(maxsize=20)
        with _sse_lock: _sse_subscribers.append(q)
        try:
            yield "event: connected\ndata: {}\n\n"
            while True:
                try:    yield q.get(timeout=25)
                except queue.Empty: yield ": heartbeat\n\n"
        except GeneratorExit: pass
        finally:
            with _sse_lock:
                if q in _sse_subscribers: _sse_subscribers.remove(q)
    return Response(stream(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.route("/esp/status", methods=["GET"])
def esp_status():
    return jsonify({"online": esp_online, "mqtt_connected": mqtt_connected,
                    "mqtt_broker": MQTT_BROKER, "topic_command": TOPIC_COMMAND})

# ──────────────────────────────────────────
#  MAIN
# ──────────────────────────────────────────
if __name__ == "__main__":
    ssl_cert = os.path.join(os.path.dirname(__file__), "ssl", "cert.pem")
    ssl_key  = os.path.join(os.path.dirname(__file__), "ssl", "key.pem")
    if os.path.exists(ssl_cert) and os.path.exists(ssl_key):
        print("[SECURE] HTTPS MODE - Camera dien thoai se hoat dong!")
        app.run(debug=True, host="0.0.0.0", port=5000, threaded=True,
                use_reloader=False, ssl_context=(ssl_cert, ssl_key))
    else:
        print("[WARN] HTTP MODE - Chay: bash generate_ssl.sh de bat HTTPS")
        app.run(debug=True, host="0.0.0.0", port=5000, threaded=True, use_reloader=False)
