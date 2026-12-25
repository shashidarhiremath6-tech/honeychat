import sqlite3
import bcrypt
from datetime import datetime
from flask import Flask, render_template, request, jsonify
from flask_socketio import SocketIO, emit, join_room

app = Flask(__name__)
app.config["SECRET_KEY"] = "change-this-to-a-strong-random-secret"
socketio = SocketIO(app, cors_allowed_origins="*")

DB_PATH = "honeychat.db"

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with get_db() as conn:
        with open("schema.sql", "r", encoding="utf-8") as f:
            conn.executescript(f.read())

init_db()

@app.route("/")
def index():
    return render_template("index.html")

# ---------- AUTH (SIGN UP / LOGIN WITH BCRYPT) ----------
@app.route("/api/auth", methods=["POST"])
def auth():
    data = request.get_json() or {}
    user_id = (data.get("user_id") or "").strip()
    password = (data.get("password") or "").strip()
    public_key = data.get("public_key", "")

    if not user_id or not password:
        return jsonify({"ok": False, "error": "User ID and password required"}), 400

    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            pw_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
            conn.execute(
                "INSERT INTO users (user_id, password_hash, public_key) VALUES (?, ?, ?)",
                (user_id, pw_hash, public_key)
            )
            return jsonify({"ok": True, "mode": "signup", "user_id": user_id})

        if not bcrypt.checkpw(password.encode("utf-8"), row["password_hash"].encode("utf-8")):
            return jsonify({"ok": False, "error": "Invalid password"}), 401

        return jsonify({"ok": True, "mode": "login", "user_id": user_id})

# ---------- FETCH CHAT HISTORY ----------
@app.route("/api/messages/<user_a>/<user_b>")
def get_messages(user_a, user_b):
    with get_db() as conn:
        rows = conn.execute("""
            SELECT * FROM messages
            WHERE (sender_id = ? AND receiver_id = ?)
               OR (sender_id = ? AND receiver_id = ?)
            ORDER BY id ASC
        """, (user_a, user_b, user_b, user_a)).fetchall()
        return jsonify([dict(r) for r in rows])

# ---------- MARK VIEW-ONCE AS OPENED ----------
@app.route("/api/view-once/<int:msg_id>", methods=["POST"])
def mark_view_once(msg_id):
    with get_db() as conn:
        conn.execute("UPDATE messages SET opened = 1, ciphertext = '[Opened]' WHERE id = ?", (msg_id,))
    return jsonify({"ok": True})

# ---------- BLOCK & REPORT ----------
@app.route("/api/block", methods=["POST"])
def block_user():
    data = request.get_json() or {}
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO blocks (blocker_id, blocked_id) VALUES (?, ?)",
            (data.get("blocker_id"), data.get("blocked_id"))
        )
    return jsonify({"ok": True})

@app.route("/api/report", methods=["POST"])
def report_user():
    data = request.get_json() or {}
    with get_db() as conn:
        conn.execute(
            "INSERT INTO reports (reporter_id, reported_id, reason) VALUES (?, ?, ?)",
            (data.get("reporter_id"), data.get("reported_id"), data.get("reason", "Reported in app"))
        )
    return jsonify({"ok": True})

# ---------- SOCKET.IO REAL-TIME CHAT & CALL SIGNALING ----------
@socketio.on("join")
def on_join(user_id):
    join_room(user_id)

@socketio.on("send_message")
def on_send_message(msg):
    sender = msg["sender_id"]
    receiver = msg["receiver_id"]
    with get_db() as conn:
        # Respect block list
        blocked = conn.execute(
            "SELECT 1 FROM blocks WHERE blocker_id = ? AND blocked_id = ?",
            (receiver, sender)
        ).fetchone()
        if blocked:
            return

        cur = conn.execute("""
            INSERT INTO messages (sender_id, receiver_id, ciphertext, media_type, view_once, status)
            VALUES (?, ?, ?, ?, ?, 'sent')
        """, (sender, receiver, msg["ciphertext"], msg.get("media_type", "text"), 1 if msg.get("view_once") else 0))
        msg["id"] = cur.lastrowid
        msg["status"] = "sent"
        msg["time"] = datetime.now().strftime("%H:%M")

    emit("receive_message", msg, room=receiver)
    emit("message_sent", msg, room=sender)

@socketio.on("mark_read")
def on_mark_read(data):
    sender = data["sender_id"]
    receiver = data["receiver_id"]
    with get_db() as conn:
        conn.execute(
            "UPDATE messages SET status = 'read' WHERE sender_id = ? AND receiver_id = ?",
            (sender, receiver)
        )
    emit("messages_read", {"by": receiver}, room=sender)

# WebRTC Voice / Video Call Signaling
@socketio.on("call_signal")
def on_call_signal(data):
    emit("incoming_call", data, room=data["to"])

if __name__ == "__main__":
    # Run on 0.0.0.0 so two phones on the same Wi-Fi can connect
    socketio.run(app, host="0.0.0.0", port=5001, debug=True)
