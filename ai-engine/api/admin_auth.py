"""Separate administrative credential; never trust frontend user/session storage."""
from config import paths as layout
import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path
from datetime import timedelta
from flask import jsonify, request, session


def allowed_origin(origin, environ):
    """Allow the public same origin, plus explicitly configured local clients."""
    if origin is None:
        return True
    configured = os.environ.get('CHESS_ADMIN_ORIGINS', 'http://localhost:3000,http://127.0.0.1:3000')
    if origin in [value.strip() for value in configured.split(',') if value.strip()]:
        return True
    scheme = environ.get('wsgi.url_scheme', 'http')
    host = environ.get('HTTP_HOST', '')
    if os.environ.get('CHESS_TRUST_PROXY', '0') == '1':
        scheme = environ.get('HTTP_X_FORWARDED_PROTO', scheme).split(',')[0].strip()
        host = environ.get('HTTP_X_FORWARDED_HOST', host).split(',')[0].strip()
    return bool(host) and origin == f'{scheme}://{host}'


def admin_authorized():
    from flask import current_app
    token = current_app.config['ADMIN_ACCESS_TOKEN']
    return (len(token) >= 32 and session.get('admin') is True
            and 0 <= time.time() - session.get('admin_issued', 0) < 8 * 3600)


def install_admin_auth(app):
    token = os.environ.get('CHESS_ADMIN_TOKEN', '')
    if not token:
        token_file = Path(os.environ.get('CHESS_ADMIN_TOKEN_FILE', layout.SECRETS / '.admin-token'))
        try: token = token_file.read_text().strip()
        except OSError: token = ''
    app.config.update(ADMIN_ACCESS_TOKEN=token,
                      SECRET_KEY=hashlib.sha256(('chess-admin-session:' + token).encode()).hexdigest() if len(token) >= 32 else secrets.token_hex(32),
                      SESSION_COOKIE_NAME='chess_admin', SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Strict',
                      SESSION_COOKIE_SECURE=os.environ.get('CHESS_SECURE_COOKIES', '0').strip().lower() in {'1', 'true', 'yes', 'on'},
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=8))

    @app.before_request
    def protect_admin():
        if not (request.path == '/api/admin' or request.path.startswith('/api/admin/')):
            return None
        if request.method == 'OPTIONS': return None
        if not allowed_origin(request.headers.get('Origin'), request.environ):
            return jsonify(error='Untrusted admin origin'), 403
        if request.path == '/api/admin/session': return None
        if not admin_authorized(): return jsonify(error='Admin authentication required'), 401

    @app.route('/api/admin/session', methods=['GET', 'POST', 'DELETE'])
    def admin_session():
        if request.method == 'GET':
            return jsonify(authorized=admin_authorized(), configured=len(app.config['ADMIN_ACCESS_TOKEN']) >= 32)
        if request.method == 'DELETE':
            logout = app.config.get('ADMIN_DISCONNECT')
            if logout and session.get('admin_id'): logout(session['admin_id'])
            session.clear()
            return jsonify(authorized=False)
        configured = app.config['ADMIN_ACCESS_TOKEN']
        if len(configured) < 32:
            return jsonify(error='Configure CHESS_ADMIN_TOKEN with at least 32 characters on the AI service'), 503
        data = request.get_json(silent=True)
        supplied = data.get('token') if isinstance(data, dict) else None
        if not isinstance(supplied, str) or not hmac.compare_digest(supplied.encode(), configured.encode()):
            return jsonify(error='Invalid admin key'), 401
        session.clear()
        session.permanent = True
        session.update(admin=True, admin_issued=time.time(), admin_id=secrets.token_urlsafe(24))
        return jsonify(authorized=True)
