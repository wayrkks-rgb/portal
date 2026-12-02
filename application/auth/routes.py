from __future__ import annotations

from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for

from application.accounts import AccountError, UserRepository, check_new_password, is_known_default
from application.common import require_login
from application.db import database_manager
from application.settings import INITIAL_ADMIN_PASSWORD_FILE

bp = Blueprint("auth", __name__)

@bp.route("/")
def index():
    if 'user' not in session:
        return redirect(url_for('auth.login'))
    return redirect(url_for('auth.dashboard'))

@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        try:
            with database_manager().connect() as conn:
                user = UserRepository(conn).verify(data.get('username'), data.get('password'))
        except AccountError as exc:
            return jsonify({'success': False, 'message': str(exc)}), 403
        if user:
            session.clear()   # 로그인 전 세션 값을 이어 쓰지 않는다(세션 고정 방지)
            session['user'] = user
            must_change = is_known_default(data.get('password')) or _is_initial_password(data.get('password'))
            if must_change:
                session['must_change_password'] = True
            return jsonify({'success': True, 'role': user['role'], 'must_change_password': must_change})
        return jsonify({'success': False, 'message': '아이디 또는 비밀번호가 올바르지 않습니다.'})
    return render_template('login.html')

@bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for('auth.login'))

@bp.route("/dashboard")
@require_login
def dashboard():
    return render_template('main.html', user=session['user'], page='dashboard')



def _is_initial_password(password: str | None) -> bool:
    """처음 기동 때 만든 관리자 비밀번호인가. 파일이 남아 있는 동안만 본다."""
    try:
        initial = INITIAL_ADMIN_PASSWORD_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return bool(initial) and str(password or "") == initial


@bp.route("/account/password", methods=["GET", "POST"])
@require_login
def change_password():
    """내 비밀번호 바꾸기. 기본 · 처음 비밀번호로 들어왔으면 여기부터 와야 한다."""
    if request.method == 'GET':
        return render_template('password.html', user=session['user'],
                               forced=bool(session.get('must_change_password')))
    data = request.get_json(silent=True) or {}
    current_password = str(data.get('current_password') or '')
    new_password = str(data.get('new_password') or '')
    user = session['user']
    try:
        with database_manager().connect() as conn:
            repo = UserRepository(conn)
            if not repo.verify(user['username'], current_password):
                return jsonify({'success': False, 'message': '지금 비밀번호가 맞지 않습니다.'}), 400
            if new_password == current_password:
                return jsonify({'success': False, 'message': '지금과 다른 비밀번호를 쓰세요.'}), 400
            check_new_password(new_password, user['username'])
            repo.update(int(user['id']), password=new_password)
    except AccountError as exc:
        return jsonify({'success': False, 'message': str(exc)}), 400
    if _is_initial_password(current_password):
        # 처음 비밀번호는 쓸모를 다했다. 남겨 두면 그 파일이 곧 관리자 비밀번호다.
        try:
            INITIAL_ADMIN_PASSWORD_FILE.unlink()
        except OSError:
            pass
    session.pop('must_change_password', None)
    return jsonify({'success': True})
