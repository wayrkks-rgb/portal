"""Login accounts stored in the shared database.

Accounts used to live in ``data/users.json``, which is local to one host. Once the
integrated web front and the domain WAS modules share one database, a file-based
store means each process sees a different account list: a password changed on one
host does not apply on another.

Passwords are stored as Werkzeug hashes only. Values imported from the legacy JSON
file are hashed during the import, so no plaintext ever reaches the table.

처음 기동할 때 만드는 관리자 계정에는 **정해진 비밀번호가 없다.** 매번 무작위로 만들어
``data/initial_admin_password.txt``(Git 제외)에 한 번 적는다. 예전 판이 심던 기본 비밀번호로
들어오면 로그인은 되지만 비밀번호를 바꾸기 전에는 아무 화면도 쓸 수 없다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

from werkzeug.security import check_password_hash, generate_password_hash

LOGGER = logging.getLogger(__name__)

PUBLIC_FIELDS = (
    "id", "username", "name", "role", "enabled",
    "created_at", "updated_at", "last_login_at", "password_updated_at",
)
VALID_ROLES = ("admin", "user")
MIN_PASSWORD_LENGTH = 6

#: 처음 관리자 비밀번호를 정해 주고 싶을 때(자동 설치 등). 비우면 무작위로 만든다.
INITIAL_ADMIN_ENV = "PORTAL_INITIAL_ADMIN_PASSWORD"
#: 예전 판이 처음 기동 때 심던 기본 비밀번호의 SHA-256. 평문은 소스에 두지 않는다.
#: 이 값으로 로그인하면 비밀번호를 바꾸기 전까지 다른 화면을 쓸 수 없다.
LEGACY_DEFAULT_DIGESTS = frozenset({
    "240be518fabd2724ddb6f04eeb1da5967448d7e831c08c8fa822809f74c720a9",
    "e606e38b0d8c19b24cf0ee3808183162ea7cd63ff7912dbb22b5e803286b4446",
})
#: 사용자가 스스로 바꾸는 새 비밀번호의 기준.
NEW_PASSWORD_MIN_LENGTH = 10


def is_known_default(password: str) -> bool:
    """예전 기본 비밀번호인가. 소스가 한때 공개돼 있었으므로 이 값은 남에게도 알려졌다고 본다."""
    return hashlib.sha256(str(password or "").encode("utf-8")).hexdigest() in LEGACY_DEFAULT_DIGESTS


def check_new_password(password: str, username: str = "") -> str:
    """스스로 바꾸는 비밀번호. 길이 · 문자 섞임 · 알려진 기본값 · 아이디와 같음을 막는다."""
    value = str(password or "")
    if len(value) < NEW_PASSWORD_MIN_LENGTH:
        raise AccountError(f"새 비밀번호는 {NEW_PASSWORD_MIN_LENGTH}자 이상이어야 합니다.")
    if not any(c.isalpha() for c in value) or not any(c.isdigit() for c in value):
        raise AccountError("새 비밀번호에는 영문과 숫자가 함께 있어야 합니다.")
    if is_known_default(value):
        raise AccountError("예전 기본 비밀번호는 쓸 수 없습니다.")
    if username and value.lower() == str(username).lower():
        raise AccountError("아이디와 같은 비밀번호는 쓸 수 없습니다.")
    return value


class AccountError(ValueError):
    pass


def _public(row: Any) -> dict[str, Any]:
    data = dict(row)
    result = {key: data.get(key) for key in PUBLIC_FIELDS}
    result["enabled"] = bool(data.get("enabled", 1))
    return result


def _validate_role(role: str) -> str:
    normalized = str(role or "user").strip().lower()
    if normalized not in VALID_ROLES:
        raise AccountError(f"권한은 {', '.join(VALID_ROLES)} 중 하나여야 합니다: {role!r}")
    return normalized


def _validate_password(password: str) -> str:
    value = str(password or "")
    if len(value) < MIN_PASSWORD_LENGTH:
        raise AccountError(f"비밀번호는 {MIN_PASSWORD_LENGTH}자 이상이어야 합니다.")
    return value


def _validate_username(username: str) -> str:
    value = str(username or "").strip()
    if not value:
        raise AccountError("아이디를 입력하세요.")
    if len(value) > 64:
        raise AccountError("아이디는 64자 이내여야 합니다.")
    return value


class UserRepository:
    """CRUD over ``app_user``, guarding against locking every admin out."""

    def __init__(self, connection: Any) -> None:
        self.conn = connection

    def list_users(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM app_user ORDER BY id").fetchall()
        return [_public(row) for row in rows]

    def find_by_username(self, username: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM app_user WHERE username=?", (str(username or "").strip(),)
        ).fetchone()
        return dict(row) if row else None

    def find_by_id(self, user_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM app_user WHERE id=?", (int(user_id),)).fetchone()
        return dict(row) if row else None

    def count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS cnt FROM app_user").fetchone()
        return int(row["cnt"]) if row else 0

    def _active_admin_ids(self) -> list[int]:
        rows = self.conn.execute(
            "SELECT id FROM app_user WHERE role='admin' AND enabled=1 ORDER BY id"
        ).fetchall()
        return [int(row["id"]) for row in rows]

    def _guard_last_admin(self, user_id: int, *, action: str) -> None:
        """Refuse a change that would leave the portal with no way in."""
        admins = self._active_admin_ids()
        if admins == [int(user_id)]:
            raise AccountError(f"마지막 관리자 계정은 {action}할 수 없습니다. 다른 관리자를 먼저 등록하세요.")

    def create(self, *, username: str, password: str, name: str = "", role: str = "user") -> int:
        username = _validate_username(username)
        password = _validate_password(password)
        role = _validate_role(role)
        if self.find_by_username(username):
            raise AccountError(f"이미 존재하는 아이디입니다: {username}")
        now = datetime.now().isoformat()
        cursor = self.conn.execute(
            """
            INSERT INTO app_user(username, password_hash, name, role, enabled, created_at, password_updated_at)
            VALUES (?, ?, ?, ?, 1, ?, ?)
            """,
            (username, generate_password_hash(password), str(name).strip() or username, role, now, now),
        )
        return int(cursor.lastrowid)

    def update(
        self,
        user_id: int,
        *,
        name: str | None = None,
        role: str | None = None,
        enabled: bool | None = None,
        password: str | None = None,
    ) -> dict[str, Any]:
        current = self.find_by_id(user_id)
        if not current:
            raise AccountError("대상 계정을 찾을 수 없습니다.")
        if role is not None and _validate_role(role) != "admin" and current["role"] == "admin":
            self._guard_last_admin(user_id, action="권한 변경")
        if enabled is not None and not enabled and current["role"] == "admin":
            self._guard_last_admin(user_id, action="비활성화")

        assignments: list[str] = []
        params: list[Any] = []
        now = datetime.now().isoformat()
        if name is not None:
            assignments.append("name=?")
            params.append(str(name).strip() or current["username"])
        if role is not None:
            assignments.append("role=?")
            params.append(_validate_role(role))
        if enabled is not None:
            assignments.append("enabled=?")
            params.append(1 if enabled else 0)
        if password is not None:
            assignments.append("password_hash=?")
            params.append(generate_password_hash(_validate_password(password)))
            assignments.append("password_updated_at=?")
            params.append(now)
        if not assignments:
            return _public(current)
        assignments.append("updated_at=?")
        params.append(now)
        params.append(int(user_id))
        self.conn.execute(f"UPDATE app_user SET {', '.join(assignments)} WHERE id=?", params)
        return _public(self.find_by_id(user_id) or {})

    def delete(self, user_id: int) -> dict[str, Any]:
        current = self.find_by_id(user_id)
        if not current:
            raise AccountError("대상 계정을 찾을 수 없습니다.")
        if current["role"] == "admin":
            self._guard_last_admin(user_id, action="삭제")
        self.conn.execute("DELETE FROM app_user WHERE id=?", (int(user_id),))
        return _public(current)

    def touch_login(self, user_id: int) -> None:
        self.conn.execute(
            "UPDATE app_user SET last_login_at=? WHERE id=?",
            (datetime.now().isoformat(), int(user_id)),
        )

    def verify(self, username: str, password: str) -> dict[str, Any] | None:
        """Return the session payload when the credentials match an enabled account."""
        current = self.find_by_username(username)
        if not current:
            return None
        if not bool(current.get("enabled", 1)):
            raise AccountError("비활성화된 계정입니다. 관리자에게 문의하세요.")
        try:
            valid = check_password_hash(str(current["password_hash"]), str(password or ""))
        except ValueError:
            valid = False
        if not valid:
            return None
        self.touch_login(int(current["id"]))
        return {
            "id": int(current["id"]),
            "username": str(current["username"]),
            "role": str(current["role"]),
            "name": str(current["name"]),
        }

    def import_legacy(self, users: list[dict[str, Any]]) -> int:
        """Copy accounts from the old JSON file, hashing any plaintext password."""
        imported = 0
        for item in users:
            username = str(item.get("username") or "").strip()
            if not username or self.find_by_username(username):
                continue
            stored = str(item.get("password") or "")
            # Werkzeug hashes contain the method and salt separated by ':'.
            password_hash = stored if ":" in stored else generate_password_hash(stored or "changeme")
            now = datetime.now().isoformat()
            self.conn.execute(
                """
                INSERT INTO app_user(username, password_hash, name, role, enabled, created_at, password_updated_at)
                VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    username,
                    password_hash,
                    str(item.get("name") or username),
                    _validate_role(str(item.get("role") or "user")),
                    now,
                    now,
                ),
            )
            imported += 1
        return imported

    def seed_admin(self) -> tuple[int, str | None]:
        """계정이 하나도 없을 때 관리자 하나만 만든다. (만든 수, 무작위로 만든 비밀번호)

        일반 사용자 계정은 만들지 않는다. 관리자가 화면에서 필요한 만큼 만든다.
        """
        if self.find_by_username("admin"):
            return 0, None
        given = os.environ.get(INITIAL_ADMIN_ENV, "").strip()
        password = given or secrets.token_urlsafe(12)
        self.create(username="admin", password=password, name="관리자", role="admin")
        return 1, (None if given else password)


def ensure_accounts(
    manager: Any, legacy_file: Path | None = None, initial_password_file: Path | None = None
) -> dict[str, int]:
    """Prepare the account table at startup.

    Order matters: an existing JSON file is imported first so operators keep their
    own accounts, and the built-in defaults are only seeded when nothing exists.
    """
    result = {"imported": 0, "seeded": 0, "existing": 0}
    with manager.connect() as conn:
        repo = UserRepository(conn)
        result["existing"] = repo.count()
        if result["existing"] == 0 and legacy_file and Path(legacy_file).exists():
            try:
                users = json.loads(Path(legacy_file).read_text(encoding="utf-8"))
                if isinstance(users, list):
                    result["imported"] = repo.import_legacy(users)
            except (OSError, ValueError):
                LOGGER.exception("레거시 계정 파일을 읽지 못했습니다: %s", legacy_file)
        generated = None
        if repo.count() == 0:
            result["seeded"], generated = repo.seed_admin()
    if generated and initial_password_file:
        # 비밀번호는 로그에 남기지 않는다. 관리자만 읽을 수 있는 파일에 한 번 적는다.
        target = Path(initial_password_file)
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(generated + "\n")
        LOGGER.warning(
            "관리자 계정(admin)을 만들었습니다. 처음 비밀번호는 %s 에 있습니다."
            " 로그인하면 바로 바꾸게 되고, 바꾸면 이 파일은 지워집니다.", target,
        )
    elif generated:
        LOGGER.warning("관리자 계정(admin)을 만들었지만 처음 비밀번호를 적을 곳이 없습니다."
                       " %s 환경변수로 정해 다시 기동하세요.", INITIAL_ADMIN_ENV)
    if result["imported"]:
        LOGGER.warning(
            "레거시 계정 %d건을 DB로 이관했습니다. %s 파일은 더 이상 사용되지 않습니다.",
            result["imported"],
            legacy_file,
        )
    return result
