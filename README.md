# Drone Performance Calculator

Professional-grade performance calculator for multirotor drones. Predict
current draw, ESC thermal load, max speed, flight time, and stability
from your motor / ESC / battery / propeller selection — before you fly.

Built for FPV pilots, cinelifter operators, and engineering teams who don't
want to keep burning hardware.

## Features

- User authentication (sign-up, login, password hashing with PBKDF2)
- Server-side calculation engine — formulas never leave the server
- Protected component database (motors, ESCs, batteries, props, airframes)
- Save / load unlimited drone projects
- PDF spec-sheet export with user watermark
- TWR stability advisor (unflyable → balanced → twitchy)
- Failure diagnosis engine (voltage spikes, thermal overload, etc.)
- Admin dashboard for user and component management
- CSRF protection, rate limiting, secure session cookies

## Tech stack

- Python 3.10+ / Flask 3
- Flask-Login, Flask-SQLAlchemy, Flask-WTF, Flask-Limiter
- SQLite (production-ready for low to medium traffic)
- ReportLab for PDF generation
- Chart.js for client-side rendering of server-computed data
- gunicorn + nginx for production

## Quick start (local development)

```bash
# Clone
git clone https://github.com/your-username/drone-performance-calculator.git
cd drone-performance-calculator

# Virtualenv
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate

# Install
pip install -r requirements.txt

# Configure
cp .env.example .env
python3 -c "import secrets; print(secrets.token_hex(32))"
# Paste the output as SECRET_KEY in .env

# Initialise database (seeds components, prompts for admin user)
flask --app app:app init-db

# Run
flask --app app:app run
```

Open http://127.0.0.1:5000.

## Production deployment

See [DEPLOYMENT.md](DEPLOYMENT.md) for a full Hostinger VPS walkthrough
(nginx + gunicorn + systemd + Let's Encrypt HTTPS).

## Project layout

```
.
├── app.py                  # Flask backend, models, calc engine, all routes
├── requirements.txt        # Pinned dependencies
├── DEPLOYMENT.md           # Production deployment guide
├── .env.example            # Copy to .env and fill in
├── templates/              # Jinja2 templates
│   ├── base.html
│   ├── landing.html
│   ├── login.html
│   ├── signup.html
│   ├── calculator.html
│   ├── admin.html
│   ├── admin_components.html
│   └── error.html
└── static/
    ├── css/app.css
    └── js/calculator.js    # No formulas — just an API client
```

## Security model

- All physics and the component database live server-side. The browser
  only ever sees computed results, never raw formulas or specs.
- Passwords hashed with PBKDF2-SHA256 (600,000 iterations).
- Session cookies are HTTPOnly, SameSite=Strict, and Secure in production.
- Per-user audit log of every calculation.
- Rate limiting via Flask-Limiter (100 calcs/hour, 20 PDFs/hour, 20
  signups/hour).
- CSRF protection on all state-changing routes.

## License

Choose your own — MIT and Apache 2.0 are both common for projects like this.
The disclaimer in the signup flow makes it clear that calculation results
are advisory and the user remains responsible for hardware safety.

## Acknowledgments

Calibrated against real-world FPV builds. The aerodynamic model uses
the standard induced + parasite power decomposition with a Figure of
Merit of 0.65 to match measured hover currents.
