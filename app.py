from dotenv import load_dotenv
load_dotenv()

from flask import Flask, jsonify, request
import requests, time, os, uuid
from datetime import datetime, timedelta
from bs4 import BeautifulSoup
from flask import render_template

app = Flask(__name__)

BASE_URL = "https://ntu.elentra.cloud"

@app.route("/")
def home():
    return render_template("index.html")

# In-memory session store — {token: {session, expires_at, username}}
# Nothing is saved to disk — clears on restart
student_sessions = {}

def elentra_login(username, password):
    """Login to Elentra and return requests session"""
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0",
        "Referer": BASE_URL
    })

    # Get CSRF token
    login_page = session.get(f"{BASE_URL}/")
    soup = BeautifulSoup(login_page.text, "html.parser")
    csrf = soup.find("input", {"name": "_token"})
    csrf_token = csrf["value"] if csrf else ""

    # Login with student credentials
    resp = session.post(f"{BASE_URL}/", data={
        "action":    "login",
        "ssobypass": "1",
        "username":  username,
        "password":  password,
        "_token":    csrf_token
    })

    # Check if login worked by hitting events API
    test = session.get(f"{BASE_URL}/api/events-calendar.api.php", params={
        "dtype": "week",
        "dstamp": int(time.time()),
        "local_timezone": "Asia/Singapore",
        "viewtype": "list",
        "parentonly": "no",
        "pv": "1"
    })

    data = test.json()
    if "events" not in data:
        raise Exception("Login failed — invalid credentials")

    return session

def fetch_events(session, weeks=3):
    all_events = []
    now = int(time.time())

    for week_offset in range(weeks):
        ts = now + (week_offset * 7 * 24 * 3600)
        resp = session.get(f"{BASE_URL}/api/events-calendar.api.php", params={
            "dtype":          "week",
            "dstamp":         ts,
            "local_timezone": "Asia/Singapore",
            "viewtype":       "list",
            "parentonly":     "no",
            "pv":             "1"
        })
        try:
            data = resp.json()
            all_events.extend(data.get("events", []))
        except:
            continue

    return all_events

def format_events(events):
    result = []
    for e in events:
        start = datetime.strptime(e["start_date"], "%Y-%m-%d %H:%M")
        end   = datetime.strptime(e["end_date"],   "%Y-%m-%d %H:%M")
        result.append({
            "id":                  e["event_id"],
            "title":               e["text"],
            "course_code":         e["course_code"],
            "date":                start.strftime("%A, %d %b %Y"),
            "time":                f"{start.strftime('%H:%M')} – {end.strftime('%H:%M')}",
            "duration_hours":      round((end - start).seconds / 3600, 1),
            "location":            e["event_location"],
            "attendance_required": e["attendance_required"]
        })
    result.sort(key=lambda x: x["date"])
    return result

# ── Routes ──────────────────────────────────────────

@app.route("/chat", methods=["POST"])
def chat():
    body = request.get_json()
    user_message = body.get("message")
    token = body.get("token")

    response = requests.post(
        os.getenv("FOUNDRY_ENDPOINT"),
        headers={
            "Authorization": f"Bearer {os.getenv('FOUNDRY_API_KEY')}",
            "Content-Type": "application/json"
        },
        json={
            "messages": [
                {"role": "user", "content": user_message}
            ],
            "metadata": {
                "token": token   # 🔥 pass student token to agent
            }
        }
    )

    return jsonify(response.json())

@app.route("/login", methods=["POST"])
def login():
    """
    Student logs in here first.
    Returns a token they use for all future requests.
    POST body: { "username": "...", "password": "..." }
    """
    body = request.get_json()
    username = body.get("username", "").strip()
    password = body.get("password", "").strip()

    if not username or not password:
        return jsonify({"success": False, "error": "Username and password required"}), 400

    try:
        # Login to Elentra with student's own credentials
        session = elentra_login(username, password)

        # Create a short-lived token for this student
        token = str(uuid.uuid4())
        student_sessions[token] = {
            "session":    session,
            "username":   username,
            "expires_at": datetime.now() + timedelta(hours=2)
        }

        return jsonify({
            "success": True,
            "token":   token,
            "message": f"Logged in as {username}. Token valid for 2 hours.",
            "expires_in_minutes": 120
        })

    except Exception as ex:
        return jsonify({"success": False, "error": str(ex)}), 401


@app.route("/events", methods=["GET"])
def get_events():
    """
    Fetch events for authenticated student.
    Requires token in header: Authorization: Bearer <token>
    """
    token = extract_token(request)
    session_data = validate_token(token)
    if not session_data:
        return jsonify({
            "success": False,
            "error": "Invalid or expired token. Please login again at /login"
        }), 401

    try:
        weeks = int(request.args.get("weeks", 3))
        raw = fetch_events(session_data["session"], weeks)
        formatted = format_events(raw)
        return jsonify({
            "success":  True,
            "student":  session_data["username"],
            "count":    len(formatted),
            "events":   formatted
        })
    except Exception as ex:
        return jsonify({"success": False, "error": str(ex)}), 500


@app.route("/events/today", methods=["GET"])
def get_today():
    token = extract_token(request)
    session_data = validate_token(token)
    if not session_data:
        return jsonify({"success": False, "error": "Invalid or expired token"}), 401

    try:
        raw = fetch_events(session_data["session"], weeks=1)
        today = datetime.now().strftime("%A, %d %b %Y")
        todays = [e for e in format_events(raw) if e["date"] == today]
        return jsonify({"success": True, "count": len(todays), "events": todays})
    except Exception as ex:
        return jsonify({"success": False, "error": str(ex)}), 500


@app.route("/events/week", methods=["GET"])
def get_this_week():
    token = extract_token(request)
    session_data = validate_token(token)
    if not session_data:
        return jsonify({"success": False, "error": "Invalid or expired token"}), 401

    try:
        raw = fetch_events(session_data["session"], weeks=1)
        formatted = format_events(raw)
        return jsonify({"success": True, "count": len(formatted), "events": formatted})
    except Exception as ex:
        return jsonify({"success": False, "error": str(ex)}), 500


@app.route("/logout", methods=["POST"])
def logout():
    token = extract_token(request)
    if token and token in student_sessions:
        del student_sessions[token]
    return jsonify({"success": True, "message": "Logged out"})


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "active_sessions": len(student_sessions)})


# ── Helpers ──────────────────────────────────────────

def extract_token(req):
    """Get token from Authorization header"""
    auth = req.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:]
    return req.args.get("token")  # fallback: ?token=xxx in URL

def validate_token(token):
    """Check token exists and hasn't expired"""
    if not token or token not in student_sessions:
        return None
    data = student_sessions[token]
    if datetime.now() > data["expires_at"]:
        del student_sessions[token]  # clean up expired
        return None
    return data


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5050))
    app.run(host="0.0.0.0", port=port, debug=True)