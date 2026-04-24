from dotenv import load_dotenv
load_dotenv()

from flask import Flask, jsonify, request, make_response
import requests, time, os, uuid
from datetime import datetime, timedelta
from bs4 import BeautifulSoup
from flask import render_template


app = Flask(__name__)

BASE_URL = "https://ntu.elentra.cloud"

@app.route("/")
def home():
    return render_template("index.html")

# In-memory session store
student_sessions = {}

def elentra_login(username, password):
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0",
        "Referer": BASE_URL
    })

    login_page = session.get(f"{BASE_URL}/")
    soup = BeautifulSoup(login_page.text, "html.parser")
    csrf = soup.find("input", {"name": "_token"})
    csrf_token = csrf["value"] if csrf else ""

    session.post(f"{BASE_URL}/", data={
        "action":    "login",
        "ssobypass": "1",
        "username":  username,
        "password":  password,
        "_token":    csrf_token
    })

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

def get_session_from_cookie():
    """Read token from HttpOnly cookie and return session data"""
    token = request.cookies.get("session_token")
    if not token or token not in student_sessions:
        return None
    data = student_sessions[token]
    if datetime.now() > data["expires_at"]:
        del student_sessions[token]
        return None
    return data

# ── Routes ──────────────────────────────────────────

@app.route("/login", methods=["POST"])
def login():
    body = request.get_json()
    username = body.get("username", "").strip()
    password = body.get("password", "").strip()

    if not username or not password:
        return jsonify({"success": False, "error": "Username and password required"}), 400

    try:
        session = elentra_login(username, password)

        token = str(uuid.uuid4())
        student_sessions[token] = {
            "session":    session,
            "username":   username,
            "expires_at": datetime.now() + timedelta(hours=2)
        }

        # Set HttpOnly cookie — frontend never sees the token
        response = make_response(jsonify({
            "success":  True,
            "username": username,
            "message":  f"Logged in as {username}"
        }))
        response.set_cookie(
            "session_token",
            token,
            httponly=True,      # JS cannot read this
            secure=True,        # HTTPS only (Render uses HTTPS)
            samesite="Strict",  # CSRF protection
            max_age=7200        # 2 hours
        )
        return response

    except Exception as ex:
        return jsonify({"success": False, "error": str(ex)}), 401


@app.route("/chat", methods=["POST"])
def chat():
    # Get session from cookie — no token in request body needed
    session_data = get_session_from_cookie()
    if not session_data:
        return jsonify({
            "success": False,
            "error":   "Session expired",
            "expired": True     # frontend uses this to redirect to login
        }), 401

    body = request.get_json()
    user_message = body.get("message", "").strip()
    if not user_message:
        return jsonify({"success": False, "error": "Message is empty"}), 400

    try:
        response = requests.post(
            os.getenv("FOUNDRY_ENDPOINT"),
            headers={
                "Authorization": f"Bearer {os.getenv('FOUNDRY_API_KEY')}",
                "Content-Type":  "application/json"
            },
            json={
                "messages": [{"role": "user", "content": user_message}],
                "metadata": {"username": session_data["username"]}
            }
        )
        return jsonify(response.json())

    except Exception as ex:
        return jsonify({"success": False, "error": str(ex)}), 500


@app.route("/events", methods=["GET"])
def get_events():
    session_data = get_session_from_cookie()
    if not session_data:
        return jsonify({"success": False, "error": "Session expired"}), 401

    try:
        weeks = int(request.args.get("weeks", 3))
        raw = fetch_events(session_data["session"], weeks)
        formatted = format_events(raw)
        return jsonify({
            "success": True,
            "student": session_data["username"],
            "count":   len(formatted),
            "events":  formatted
        })
    except Exception as ex:
        return jsonify({"success": False, "error": str(ex)}), 500


@app.route("/events/today", methods=["GET"])
def get_today():
    session_data = get_session_from_cookie()
    if not session_data:
        return jsonify({"success": False, "error": "Session expired"}), 401

    try:
        raw = fetch_events(session_data["session"], weeks=1)
        today = datetime.now().strftime("%A, %d %b %Y")
        todays = [e for e in format_events(raw) if e["date"] == today]
        return jsonify({"success": True, "count": len(todays), "events": todays})
    except Exception as ex:
        return jsonify({"success": False, "error": str(ex)}), 500


@app.route("/events/week", methods=["GET"])
def get_this_week():
    session_data = get_session_from_cookie()
    if not session_data:
        return jsonify({"success": False, "error": "Session expired"}), 401

    try:
        raw = fetch_events(session_data["session"], weeks=1)
        formatted = format_events(raw)
        return jsonify({"success": True, "count": len(formatted), "events": formatted})
    except Exception as ex:
        return jsonify({"success": False, "error": str(ex)}), 500


@app.route("/logout", methods=["POST"])
def logout():
    token = request.cookies.get("session_token")
    if token and token in student_sessions:
        del student_sessions[token]

    response = make_response(jsonify({"success": True, "message": "Logged out"}))
    response.delete_cookie("session_token")
    return response


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "active_sessions": len(student_sessions)})


@app.route("/me", methods=["GET"])
def me():
    """Check if student is logged in — used by frontend on page load"""
    session_data = get_session_from_cookie()
    if not session_data:
        return jsonify({"logged_in": False}), 401
    return jsonify({
        "logged_in": True,
        "username":  session_data["username"]
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5050))
    app.run(host="0.0.0.0", port=port, debug=True)