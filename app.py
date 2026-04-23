"""
Drone Performance Calculator - Flask Backend
=============================================
Production-ready Flask app with:
  - User authentication (login/signup/logout)
  - Server-side calculation engine (formulas never exposed to client)
  - Protected component database (SQLite)
  - Save/load user projects
  - PDF export with branding
  - Admin dashboard
  - Rate limiting
  - CSRF protection

Author: Built for AJ
"""

import os
import math
import json
from datetime import datetime, timedelta
from io import BytesIO
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for,
    session, jsonify, flash, send_file, abort
)
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager, UserMixin, login_user, logout_user,
    login_required, current_user
)
from flask_wtf import CSRFProtect
from werkzeug.security import generate_password_hash, check_password_hash
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

# PDF
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
)


# =============================================================================
# APP CONFIG
# =============================================================================
app = Flask(__name__)

# CRITICAL: change this in production. Use `python -c "import secrets; print(secrets.token_hex(32))"`
app.config["SECRET_KEY"] = os.environ.get(
    "SECRET_KEY",
    "CHANGE-ME-IN-PRODUCTION-USE-A-RANDOM-256-BIT-SECRET"
)
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
    "DATABASE_URL", "sqlite:///drone.db"
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Strict"
# Set to True when serving over HTTPS (production):
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("FLASK_ENV") == "production"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=24)

db = SQLAlchemy(app)
csrf = CSRFProtect(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message_category = "warning"

limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=["500 per day", "100 per hour"],
    storage_uri="memory://",
)


# =============================================================================
# DATABASE MODELS
# =============================================================================
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    name = db.Column(db.String(80), nullable=False)
    is_admin = db.Column(db.Boolean, default=False)
    is_paid = db.Column(db.Boolean, default=False)  # For future subscription
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_login = db.Column(db.DateTime)
    calc_count = db.Column(db.Integer, default=0)
    projects = db.relationship("Project", backref="owner", lazy=True, cascade="all, delete-orphan")

    def set_password(self, pwd: str):
        self.password_hash = generate_password_hash(pwd, method="pbkdf2:sha256:600000")

    def check_password(self, pwd: str) -> bool:
        return check_password_hash(self.password_hash, pwd)


class Project(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    config_json = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Component(db.Model):
    """Centralized component database - NEVER sent whole to client."""
    id = db.Column(db.Integer, primary_key=True)
    type = db.Column(db.String(20), nullable=False, index=True)  # motor / esc / battery / prop / airframe
    name = db.Column(db.String(160), nullable=False)
    spec_json = db.Column(db.Text, nullable=False)


class CalcLog(db.Model):
    """Audit log for calculations (rate limiting + abuse detection)."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    ip = db.Column(db.String(45))


@login_manager.user_loader
def load_user(uid):
    return User.query.get(int(uid))


# =============================================================================
# CALCULATION ENGINE (SERVER-SIDE - NEVER EXPOSED TO BROWSER)
# =============================================================================
RHO = 1.225           # air density at sea level (kg/m^3)
G = 9.81              # gravity (m/s^2)
ETA_ESC = 0.95        # ESC efficiency
FoM = 0.65            # propeller figure of merit


def eta_combined(v_ms: float) -> float:
    if v_ms < 5:    return 0.55
    if v_ms <= 30:  return 0.65
    if v_ms <= 60:  return 0.62
    if v_ms <= 90:  return 0.57
    return 0.50


def disk_area(prop_in: float) -> float:
    r = prop_in * 0.0254 / 2
    return math.pi * r * r


def compute_at_speed(inputs: dict, v_ms: float) -> dict:
    auw = inputs["auw"]
    cda = inputs["cda"]
    n = inputs["n_motors"]
    prop = inputs["prop_diam"]
    cells = inputs["cells"]
    V_pack = cells * 3.7
    W = auw * G
    D = 0.5 * RHO * v_ms * v_ms * cda
    T = math.sqrt(W*W + D*D)
    A = disk_area(prop) * n
    vi = math.sqrt(W / (2 * RHO * A))
    if v_ms > 5:
        Pi = W * vi * vi / v_ms / FoM
    else:
        Pi = math.pow(W, 1.5) / math.sqrt(2 * RHO * A) / FoM
    Pp = D * v_ms
    eta = eta_combined(v_ms)
    Pe = (Pi + Pp) / (eta * ETA_ESC)
    return {
        "v_kmh": v_ms * 3.6,
        "drag_N": D,
        "thrust_N": T,
        "thrust_per_motor_g": (T / n / G) * 1000,
        "P_elec": Pe,
        "I_total": Pe / V_pack,
        "I_per_motor": Pe / V_pack / n,
        "V_pack": V_pack,
    }


def full_analysis(inputs: dict) -> dict:
    """Master calc - returns all metrics, charts, traffic lights, TWR advisor."""
    target_ms = inputs["target_speed"] / 3.6
    hover = compute_at_speed(inputs, 0.001)
    cruise = compute_at_speed(inputs, target_ms)
    burst = {
        "P_elec": cruise["P_elec"] * 1.4,
        "I_total": cruise["I_total"] * 1.4,
        "I_per_motor": cruise["I_per_motor"] * 1.4,
    }

    max_static_kg = (inputs["motor_thrust"] / 1000) * inputs["n_motors"]
    twr_static = max_static_kg / inputs["auw"]

    bat_max_A = (inputs["capacity"] / 1000) * inputs["c_rating"]
    hover_min = (inputs["capacity"] / 1000) * 0.8 / hover["I_total"] * 60
    cruise_min = (inputs["capacity"] / 1000) * 0.8 / cruise["I_total"] * 60

    motor_power_at_cruise = cruise["P_elec"] / inputs["n_motors"] * eta_combined(target_ms)
    motor_load_pct = motor_power_at_cruise / inputs["motor_power"] * 100

    esc_load_cruise = cruise["I_per_motor"] / inputs["esc_cont"] * 100
    esc_load_burst = burst["I_per_motor"] / inputs["esc_cont"] * 100
    bat_load_cruise = cruise["I_total"] / bat_max_A * 100

    # Max speed search
    max_speed_ms = 0
    for v in range(1, 150):
        r = compute_at_speed(inputs, v)
        if r["thrust_per_motor_g"] > inputs["motor_thrust"]:
            break
        if r["I_per_motor"] > inputs["esc_burst"]:
            break
        max_speed_ms = v

    # Power vs speed chart data
    chart_speeds = []
    chart_total = []
    chart_parasite = []
    chart_induced = []
    for v in range(0, 122, 2):
        r = compute_at_speed(inputs, v)
        eta = eta_combined(v)
        chart_speeds.append(round(v * 3.6, 1))
        chart_total.append(round(r["P_elec"], 1))
        # Recompute parasite / induced for chart breakdown
        D = 0.5 * RHO * v * v * inputs["cda"]
        Pp = D * v / (eta * ETA_ESC)
        chart_parasite.append(round(Pp, 1))
        chart_induced.append(round(max(0, r["P_elec"] - Pp), 1))

    # Effective TWR at speed
    static_thrust_N = max_static_kg * G
    drag_at_target_N = cruise["drag_N"]
    avail_N = math.sqrt(max(0, static_thrust_N**2 - drag_at_target_N**2))
    twr_speed = avail_N / (inputs["auw"] * G)

    return {
        "target_kmh": inputs["target_speed"],
        "hover": hover,
        "cruise": cruise,
        "burst": burst,
        "twr_static": twr_static,
        "twr_at_speed": twr_speed,
        "max_static_thrust_kg": max_static_kg,
        "max_speed_kmh": max_speed_ms * 3.6,
        "bat_max_A": bat_max_A,
        "hover_min": hover_min,
        "cruise_min": cruise_min,
        "motor_load_pct": motor_load_pct,
        "esc_load_cruise_pct": esc_load_cruise,
        "esc_load_burst_pct": esc_load_burst,
        "bat_load_cruise_pct": bat_load_cruise,
        "chart": {
            "speeds": chart_speeds,
            "total_power": chart_total,
            "parasite_power": chart_parasite,
            "induced_power": chart_induced,
        },
        "traffic_lights": {
            "esc": traffic_color(max(esc_load_cruise, esc_load_burst * 0.8)),
            "motor": traffic_color(motor_load_pct),
            "battery": traffic_color(bat_load_cruise),
        },
        "twr_classification": classify_twr(twr_static),
    }


def traffic_color(pct: float) -> str:
    if pct > 95: return "red"
    if pct > 70: return "yellow"
    return "green"


def classify_twr(twr: float) -> str:
    if twr < 1.3: return "Unflyable"
    if twr < 2.0: return "Sluggish"
    if twr < 3.0: return "Balanced"
    if twr < 5.0: return "Agile"
    if twr < 8.0: return "Twitchy"
    return "Extreme"


# =============================================================================
# DECORATORS
# =============================================================================
def admin_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not current_user.is_authenticated or not current_user.is_admin:
            abort(403)
        return f(*a, **kw)
    return wrapper


# =============================================================================
# AUTH ROUTES
# =============================================================================
@app.route("/")
def index():
    if current_user.is_authenticated:
        return redirect(url_for("calculator"))
    return render_template("landing.html")


@app.route("/signup", methods=["GET", "POST"])
@limiter.limit("10 per hour")
def signup():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        name = request.form.get("name", "").strip()
        if not email or not password or not name:
            flash("All fields are required.", "danger")
            return redirect(url_for("signup"))
        if len(password) < 8:
            flash("Password must be at least 8 characters.", "danger")
            return redirect(url_for("signup"))
        if User.query.filter_by(email=email).first():
            flash("An account with this email already exists.", "danger")
            return redirect(url_for("signup"))
        user = User(email=email, name=name)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        login_user(user)
        flash("Account created — welcome!", "success")
        return redirect(url_for("calculator"))
    return render_template("signup.html")


@app.route("/login", methods=["GET", "POST"])
@limiter.limit("20 per hour")
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter_by(email=email).first()
        if user and user.check_password(password):
            login_user(user, remember=True)
            user.last_login = datetime.utcnow()
            db.session.commit()
            return redirect(request.args.get("next") or url_for("calculator"))
        flash("Invalid email or password.", "danger")
    return render_template("login.html")


@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("index"))


# =============================================================================
# MAIN APP ROUTES
# =============================================================================
@app.route("/calculator")
@login_required
def calculator():
    # The page itself contains NO formulas and NO component database.
    # It only contains the UI shell. All data + math comes via API calls.
    return render_template("calculator.html", user=current_user)


@app.route("/api/components")
@login_required
@limiter.limit("30 per minute")
def api_components():
    """Return component PRESETS only - just enough to populate dropdowns."""
    components = Component.query.all()
    grouped = {"motor": [], "esc": [], "battery": [], "prop": [], "airframe": []}
    for c in components:
        spec = json.loads(c.spec_json)
        spec["id"] = c.id
        spec["name"] = c.name
        grouped.setdefault(c.type, []).append(spec)
    return jsonify(grouped)


@app.route("/api/calculate", methods=["POST"])
@login_required
@limiter.limit("100 per hour")
def api_calculate():
    """Receive inputs, run calc on server, return only computed results.
       Formulas never leave the server."""
    try:
        data = request.get_json(force=True)
        # Strict validation
        required = [
            "auw", "cda", "n_motors", "kv", "motor_power", "motor_thrust",
            "esc_cont", "esc_burst", "cells", "capacity", "c_rating",
            "prop_diam", "prop_pitch", "target_speed"
        ]
        for k in required:
            if k not in data:
                return jsonify({"error": f"Missing field: {k}"}), 400
            data[k] = float(data[k])

        # Bounds validation (sanity)
        if not (0.1 <= data["auw"] <= 50): return jsonify({"error": "AUW out of range"}), 400
        if not (2 <= data["cells"] <= 16): return jsonify({"error": "Cell count out of range"}), 400
        if not (1 <= data["prop_diam"] <= 30): return jsonify({"error": "Prop diameter out of range"}), 400

        result = full_analysis(data)

        # Audit log
        log = CalcLog(user_id=current_user.id, ip=get_remote_address())
        db.session.add(log)
        current_user.calc_count = (current_user.calc_count or 0) + 1
        db.session.commit()

        return jsonify(result)
    except Exception as e:
        return jsonify({"error": "Calculation failed", "detail": str(e)}), 500


# =============================================================================
# DIAGNOSIS ENGINE (server-side)
# =============================================================================
@app.route("/api/diagnose", methods=["POST"])
@login_required
@limiter.limit("60 per hour")
def api_diagnose():
    """Heuristic diagnosis. Returns rendered HTML report so the UI just
    drops the response into a panel. Logic is not exposed."""
    data = request.get_json(force=True) or {}
    findings = []
    score = 0  # severity tally

    time_to_fail = float(data.get("time_to_failure_s", 0) or 0)
    leads_cm = float(data.get("lead_length_cm", 0) or 0)
    has_cap = bool(data.get("capacitor"))
    balanced = bool(data.get("prop_balanced"))
    motor_temp = (data.get("motor_temp") or "").lower()
    brand_tier = (data.get("esc_brand_tier") or "").lower()
    ctx = data.get("context") or {}

    # Long battery leads + no cap is the classic ESC voltage-spike killer
    if leads_cm >= 20 and not has_cap:
        score += 3
        findings.append(
            ("Voltage spikes from long battery leads (no capacitor)",
             "Leads of " + str(int(leads_cm)) + " cm with no low-ESR capacitor on the ESC "
             "create inductive voltage spikes that exceed the ESC FET breakdown voltage "
             "during throttle changes. <strong>This is the #1 cause of unexplained "
             "ESC death in DIY builds.</strong>",
             "Shorten leads to under 10 cm. If you can't, add a 1000 µF / 35 V (or higher) "
             "low-ESR capacitor across the battery input on the ESC.")
        )
    elif leads_cm >= 15 and not has_cap:
        score += 2
        findings.append(
            ("Voltage spikes from long battery leads",
             "Leads of " + str(int(leads_cm)) + " cm without a capacitor increase the risk "
             "of inductive voltage spikes on throttle changes.",
             "Add a 470–1000 µF low-ESR capacitor on the ESC battery input.")
        )

    # Hot motors with quick failure suggests mechanical / thermal overload
    if motor_temp == "hot" and time_to_fail <= 90:
        score += 2
        findings.append(
            ("Thermal overload",
             "Motors going hot enough to smell within " + str(int(time_to_fail)) + " s "
             "indicates the motor is dissipating more current than it can shed. "
             "Common causes: prop too aggressive, AUW too high for the motor, or "
             "current pulled past the motor's continuous rating.",
             "Cross-check the calculator's per-motor current vs the motor's rated power. "
             "Drop one prop size or one battery cell count if loads exceed 80%.")
        )

    if not balanced:
        score += 1
        findings.append(
            ("Unbalanced propellers",
             "Unbalanced props create vibration that destroys bearings and shakes "
             "loose solder joints — which then arc and burn the ESC.",
             "Balance every prop on a magnetic balancer before flying.")
        )

    if brand_tier == "generic":
        score += 1
        findings.append(
            ("Generic / no-name ESC",
             "Off-brand ESCs typically use lower-spec FETs and skip the input capacitor. "
             "Their burst rating is often optimistic and continuous current drops sharply "
             "with temperature.",
             "Move to a known-good brand (T-Motor, Hobbywing, TBS, BLHeli32 reference).")
        )

    # If we have analysis context, comment on whether the spec was over-loaded
    if ctx:
        try:
            inputs = {k: float(ctx[k]) for k in [
                "auw","cda","n_motors","kv","motor_power","motor_thrust",
                "esc_cont","esc_burst","cells","capacity","c_rating",
                "prop_diam","prop_pitch","target_speed"]}
            r = full_analysis(inputs)
            if r["traffic_lights"]["esc"] == "red":
                score += 2
                findings.append(
                    ("Build runs the ESC into the red",
                     "Calculator predicts ESC load above 95% of continuous at your target "
                     "speed. The ESC has no thermal margin.",
                     "Increase ESC continuous rating, drop prop pitch, or lower target speed.")
                )
            if r["traffic_lights"]["motor"] == "red":
                score += 2
                findings.append(
                    ("Motor over its rated power",
                     "Calculator predicts motor load above 95% of rated power.",
                     "Use a higher-power motor or reduce AUW / prop / cells.")
                )
        except Exception:
            pass  # ignore bad context

    if not findings:
        report = ("<p>No clear failure mode flagged from these symptoms. "
                  "Common second-tier checks: solder joints, prop nut torque, "
                  "ESC firmware (BLHeli timing too aggressive can also burn FETs).</p>")
        verdict = "Inconclusive"
    else:
        verdict = ("Critical" if score >= 5 else "Likely root cause identified" if score >= 3
                   else "Contributing factors")
        items = []
        for title, why, fix in findings:
            items.append(
                '<div style="margin:12px 0; padding:12px; background:rgba(255,255,255,0.03);'
                'border-left:3px solid var(--orange); border-radius:4px;">'
                '<div style="font-weight:700; color:var(--orange)">' + title + "</div>"
                '<div style="margin-top:4px">' + why + "</div>"
                '<div style="margin-top:6px; color:var(--green)"><strong>Fix:</strong> ' + fix + "</div>"
                "</div>"
            )
        report = '<p><strong>Verdict:</strong> ' + verdict + "</p>" + "".join(items)

    return jsonify({"verdict": verdict, "score": score, "report_html": report})


# =============================================================================
# PROJECT SAVE/LOAD
# =============================================================================
@app.route("/api/projects", methods=["GET", "POST"])
@login_required
def api_projects():
    if request.method == "POST":
        data = request.get_json(force=True)
        name = data.get("name", "Untitled")[:120]
        config = data.get("config", {})
        project = Project(
            user_id=current_user.id,
            name=name,
            config_json=json.dumps(config)
        )
        db.session.add(project)
        db.session.commit()
        return jsonify({"id": project.id, "name": project.name})
    # GET
    projects = Project.query.filter_by(user_id=current_user.id).order_by(Project.updated_at.desc()).all()
    return jsonify([
        {"id": p.id, "name": p.name, "updated_at": p.updated_at.isoformat()}
        for p in projects
    ])


@app.route("/api/projects/<int:pid>", methods=["GET", "DELETE"])
@login_required
def api_project_one(pid):
    project = Project.query.get_or_404(pid)
    if project.user_id != current_user.id:
        abort(403)
    if request.method == "DELETE":
        db.session.delete(project)
        db.session.commit()
        return jsonify({"ok": True})
    return jsonify({
        "id": project.id,
        "name": project.name,
        "config": json.loads(project.config_json),
        "updated_at": project.updated_at.isoformat(),
    })


# =============================================================================
# PDF EXPORT
# =============================================================================
@app.route("/api/export-pdf", methods=["POST"])
@login_required
@limiter.limit("20 per hour")
def export_pdf():
    data = request.get_json(force=True)
    inputs = data.get("inputs")
    project_name = data.get("project_name", "Drone Spec")
    result = full_analysis({k: float(v) for k, v in inputs.items()})

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter,
                            leftMargin=0.6*inch, rightMargin=0.6*inch,
                            topMargin=0.6*inch, bottomMargin=0.6*inch)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("Title", parent=styles["Title"],
                                 fontSize=20, textColor=colors.HexColor("#1F4E79"))
    h2_style = ParagraphStyle("H2", parent=styles["Heading2"],
                              textColor=colors.HexColor("#2E75B6"), fontSize=14)
    body = styles["BodyText"]

    story = []
    story.append(Paragraph(f"Drone Performance Report: {project_name}", title_style))
    story.append(Paragraph(
        f"Generated for: <b>{current_user.name}</b> ({current_user.email})  &nbsp;&nbsp; "
        f"Date: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}", body))
    story.append(Spacer(1, 12))

    # Inputs table
    story.append(Paragraph("Configuration", h2_style))
    in_rows = [["Parameter", "Value"]]
    for k, v in inputs.items():
        in_rows.append([k, str(v)])
    t = Table(in_rows, colWidths=[3*inch, 3*inch])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,0), colors.HexColor("#1F4E79")),
        ("TEXTCOLOR", (0,0), (-1,0), colors.white),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("GRID", (0,0), (-1,-1), 0.5, colors.grey),
        ("FONTSIZE", (0,0), (-1,-1), 9),
    ]))
    story.append(t)
    story.append(Spacer(1, 16))

    # Results table
    story.append(Paragraph("Results", h2_style))
    r_rows = [
        ["Metric", "Value"],
        ["Static TWR", f"{result['twr_static']:.2f}:1 ({result['twr_classification']})"],
        ["Effective TWR @ target", f"{result['twr_at_speed']:.2f}:1"],
        ["Max static thrust (total)", f"{result['max_static_thrust_kg']:.2f} kg"],
        ["Predicted max speed", f"{result['max_speed_kmh']:.0f} km/h"],
        ["Hover power", f"{result['hover']['P_elec']:.0f} W"],
        ["Hover current (total)", f"{result['hover']['I_total']:.1f} A"],
        ["Hover current per motor", f"{result['hover']['I_per_motor']:.1f} A"],
        ["Cruise power", f"{result['cruise']['P_elec']:.0f} W"],
        ["Cruise current (total)", f"{result['cruise']['I_total']:.1f} A"],
        ["Cruise current per motor", f"{result['cruise']['I_per_motor']:.1f} A"],
        ["ESC load (cruise)", f"{result['esc_load_cruise_pct']:.0f}%"],
        ["ESC load (burst)", f"{result['esc_load_burst_pct']:.0f}%"],
        ["Motor load", f"{result['motor_load_pct']:.0f}%"],
        ["Battery load (cruise)", f"{result['bat_load_cruise_pct']:.0f}%"],
        ["Hover flight time", f"{result['hover_min']:.1f} minutes"],
        ["Cruise flight time", f"{result['cruise_min']:.1f} minutes"],
        ["Verdict — ESC", result['traffic_lights']['esc'].upper()],
        ["Verdict — Motor", result['traffic_lights']['motor'].upper()],
        ["Verdict — Battery", result['traffic_lights']['battery'].upper()],
    ]
    t2 = Table(r_rows, colWidths=[3*inch, 3*inch])
    t2.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,0), colors.HexColor("#1F4E79")),
        ("TEXTCOLOR", (0,0), (-1,0), colors.white),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("GRID", (0,0), (-1,-1), 0.5, colors.grey),
        ("FONTSIZE", (0,0), (-1,-1), 9),
    ]))
    story.append(t2)
    story.append(Spacer(1, 16))

    # Watermark / footer
    story.append(Paragraph(
        f"<i>Generated by Drone Performance Calculator. Licensed to "
        f"{current_user.email}. Unauthorized redistribution prohibited.</i>",
        ParagraphStyle("Footer", parent=body, fontSize=8, textColor=colors.grey)
    ))

    doc.build(story)
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f"{project_name.replace(' ', '_')}.pdf",
                     mimetype="application/pdf")


# =============================================================================
# ADMIN
# =============================================================================
@app.route("/admin")
@login_required
@admin_required
def admin_dashboard():
    users = User.query.order_by(User.created_at.desc()).all()
    total_calcs = CalcLog.query.count()
    total_projects = Project.query.count()
    total_components = Component.query.count()
    return render_template("admin.html",
                           users=users,
                           total_calcs=total_calcs,
                           total_projects=total_projects,
                           total_components=total_components)


@app.route("/admin/components", methods=["GET", "POST"])
@login_required
@admin_required
def admin_components():
    if request.method == "POST":
        c = Component(
            type=request.form["type"],
            name=request.form["name"],
            spec_json=request.form["spec_json"]
        )
        db.session.add(c)
        db.session.commit()
        flash("Component added.", "success")
        return redirect(url_for("admin_components"))
    components = Component.query.order_by(Component.type, Component.name).all()
    return render_template("admin_components.html", components=components)


@app.route("/admin/components/<int:cid>/delete", methods=["POST"])
@login_required
@admin_required
def admin_component_delete(cid):
    c = Component.query.get_or_404(cid)
    db.session.delete(c)
    db.session.commit()
    return redirect(url_for("admin_components"))


# =============================================================================
# ERROR HANDLERS
# =============================================================================
@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403, msg="Access denied"), 403

@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, msg="Page not found"), 404

@app.errorhandler(429)
def rate_limit(e):
    return render_template("error.html", code=429, msg="Too many requests — slow down."), 429


# =============================================================================
# CLI INIT
# =============================================================================
@app.cli.command("init-db")
def init_db_cmd():
    """Create database tables and seed initial data."""
    db.create_all()
    if Component.query.count() == 0:
        seed_components()
    if User.query.filter_by(is_admin=True).count() == 0:
        admin_email = input("Admin email: ").strip().lower()
        admin_pwd = input("Admin password (min 8 chars): ").strip()
        admin_name = input("Admin name: ").strip()
        admin = User(email=admin_email, name=admin_name, is_admin=True, is_paid=True)
        admin.set_password(admin_pwd)
        db.session.add(admin)
        db.session.commit()
        print(f"Admin user '{admin_email}' created.")
    print("Database initialized.")


def seed_components():
    """Seed the component database with the presets from the original calculator."""
    seeds = [
        # Airframes
        ("airframe", "450-class photo quad (1.2 kg, open)",  {"auw": 1.2, "cda": 0.020}),
        ("airframe", "500-class quad (1.5 kg, open)",        {"auw": 1.5, "cda": 0.022}),
        ("airframe", "2 kg open build",                      {"auw": 2.0, "cda": 0.025}),
        ("airframe", "3 kg FPV racer (open)",                {"auw": 3.0, "cda": 0.012}),
        ("airframe", "3.5 kg high-speed pod (faired)",       {"auw": 3.5, "cda": 0.006}),
        ("airframe", "4 kg record-attempt (enclosed)",       {"auw": 4.0, "cda": 0.005}),

        # Motors
        ("motor", "RREADYTOSKY RS2212 920Kv",                {"kv": 920,  "power": 180,  "thrust": 1050}),
        ("motor", "Emax MT2216 810Kv",                       {"kv": 810,  "power": 270,  "thrust": 1400}),
        ("motor", "T-Motor MN3508 700Kv",                    {"kv": 700,  "power": 500,  "thrust": 2100}),
        ("motor", "iFlight XING2 2806.5 1300Kv",             {"kv": 1300, "power": 1000, "thrust": 3000}),
        ("motor", "iFlight XING2 2806.5 900Kv (8S)",         {"kv": 900,  "power": 1100, "thrust": 3200}),
        ("motor", "T-Motor MN5006 450Kv (8S/12S)",           {"kv": 450,  "power": 1500, "thrust": 4500}),
        ("motor", "AOS Supernova 3220 925Kv (cinelifter)",   {"kv": 925,  "power": 1100, "thrust": 3500}),

        # ESCs
        ("esc", "RREADYTOSKY 30A 2-4S",                      {"cont": 25,  "burst": 30}),
        ("esc", "Hobbywing XRotor 40A",                      {"cont": 40,  "burst": 55}),
        ("esc", "T-Motor F45A 6S",                           {"cont": 45,  "burst": 55}),
        ("esc", "Holybro Tekko32 F4 45A",                    {"cont": 45,  "burst": 55}),
        ("esc", "T-Motor F55A Pro II 8S",                    {"cont": 55,  "burst": 75}),
        ("esc", "Hobbywing XRotor Micro 60A 8S",             {"cont": 60,  "burst": 80}),
        ("esc", "TBS Lucid 6S 90A 4-in-1",                   {"cont": 90,  "burst": 110}),
        ("esc", "T-Motor F100A 12S",                         {"cont": 100, "burst": 130}),
        ("esc", "Custom 160A 14S",                           {"cont": 160, "burst": 200}),

        # Batteries
        ("battery", "4S 5000mAh 50C",                        {"cells": 4,  "cap": 5000, "c": 50,  "mass": 480}),
        ("battery", "6S 1500mAh 120C",                       {"cells": 6,  "cap": 1500, "c": 120, "mass": 250}),
        ("battery", "6S 2200mAh 120C",                       {"cells": 6,  "cap": 2200, "c": 120, "mass": 380}),
        ("battery", "8S 1500mAh 120C",                       {"cells": 8,  "cap": 1500, "c": 120, "mass": 420}),
        ("battery", "8S 2200mAh 120C",                       {"cells": 8,  "cap": 2200, "c": 120, "mass": 580}),
        ("battery", "12S 1800mAh 150C",                      {"cells": 12, "cap": 1800, "c": 150, "mass": 650}),
        ("battery", "14S 2200mAh 200C",                      {"cells": 14, "cap": 2200, "c": 200, "mass": 900}),

        # Props
        ("prop", "5x4.3 (5-inch racing)",                    {"diam": 5,  "pitch": 4.3}),
        ("prop", "6x4 (6-inch speed)",                       {"diam": 6,  "pitch": 4.0}),
        ("prop", "7x4 MR",                                   {"diam": 7,  "pitch": 4.0}),
        ("prop", "8x4.5",                                    {"diam": 8,  "pitch": 4.5}),
        ("prop", "9x4.5",                                    {"diam": 9,  "pitch": 4.5}),
        ("prop", "10x4.5",                                   {"diam": 10, "pitch": 4.5}),
        ("prop", "11x4.7",                                   {"diam": 11, "pitch": 4.7}),
        ("prop", "13x4.4 MR",                                {"diam": 13, "pitch": 4.4}),
        ("prop", "15x5 MR (cinelifter)",                     {"diam": 15, "pitch": 5.0}),
    ]
    for typ, name, spec in seeds:
        db.session.add(Component(type=typ, name=name, spec_json=json.dumps(spec)))
    db.session.commit()
    print(f"Seeded {len(seeds)} components.")


if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    app.run(host="0.0.0.0", port=5000, debug=True)
