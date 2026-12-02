"""저장소에 사내 정보가 다시 들어오지 않게 막는다.

- 회사를 알아볼 수 있는 단어: 단어 자체를 여기에 적으면 그게 곧 유출이므로 **SHA-256 값만** 둔다.
- 사설 IP: 문서용 대역(192.0.2.x 등) · 10.0.0.x 같은 눈에 띄는 예시나 자리표시자(<주소>)만 쓴다.
  시험 코드는 그 밖에 몇 개의 가짜 값(10.1.1.x 등)만 더 허용한다.
- 알려진 기본 비밀번호: 평문으로 다시 들어오면 안 된다(해시로 비교).

새로 막을 단어가 생기면 ``python -c "import hashlib;print(hashlib.sha256(b'단어').hexdigest())"`` 값을
BLOCKED_TOKEN_DIGESTS 에 더한다(소문자로).
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

BLOCKED_TOKEN_DIGESTS = {
    "186f072ad8396adbda514caed2b8e58c3cfe02d1b21471a05b4033dfcf5e8e1c",   # 회사 도메인 이름
}
#: 예전 기본 비밀번호(소스에 평문으로 다시 들어오면 안 됨).
BLOCKED_SECRET_DIGESTS = {
    "240be518fabd2724ddb6f04eeb1da5967448d7e831c08c8fa822809f74c720a9",
    "e606e38b0d8c19b24cf0ee3808183162ea7cd63ff7912dbb22b5e803286b4446",
}
#: 시험 코드에서 쓰는 가짜 사설 IP. 실제처럼 보이는 값은 쓰지 않는다.
TEST_IP_ALLOWED = re.compile(r"^(10\.0\.0\.\d+|10\.1\.1\.\d+|10\.9\.9\.9|10\.20\.30\.40)$")
SKIP = re.compile(r"^(wheels/|packages/|.*\.min\.js$|.*\.(png|jpg|gif|ico|xlsx|zip|whl|pdf)$)")


def tracked_text_files() -> list[Path]:
    names = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    result = []
    for name in names:
        if SKIP.match(name):
            continue
        path = ROOT / name
        try:
            path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        result.append(path)
    return result


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_no_company_identifying_words() -> None:
    found = []
    for path in tracked_text_files():
        for token in set(re.findall(r"[a-z0-9]{4,}", path.read_text(encoding="utf-8").lower())):
            if digest(token) in BLOCKED_TOKEN_DIGESTS:
                found.append(str(path.relative_to(ROOT)))
    assert not found, f"회사를 알아볼 수 있는 단어가 있습니다: {sorted(set(found))}"


def test_no_known_default_password_in_plain_text() -> None:
    found = []
    for path in tracked_text_files():
        for token in set(re.findall(r"[A-Za-z0-9]{6,12}", path.read_text(encoding="utf-8"))):
            if digest(token) in BLOCKED_SECRET_DIGESTS:
                found.append(str(path.relative_to(ROOT)))
    assert not found, f"예전 기본 비밀번호가 평문으로 있습니다: {sorted(set(found))}"


def test_no_real_looking_private_ip() -> None:
    found = []
    for path in tracked_text_files():
        rel = str(path.relative_to(ROOT))
        for text in set(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", path.read_text(encoding="utf-8"))):
            try:
                ip = ipaddress.ip_address(text)
            except ValueError:
                continue
            # 문서용 대역(192.0.2 · 198.51.100 · 203.0.113)과 누가 봐도 예시인 10.0.0.x 는 어디서나 허용한다.
            if (not ip.is_private or ip.is_loopback
                    or text.startswith(("192.0.2.", "198.51.100.", "203.0.113.", "10.0.0.", "0."))):
                continue
            if rel.startswith("tests/") and TEST_IP_ALLOWED.match(text):
                continue
            found.append(f"{rel}: {text}")
    assert not found, "실제처럼 보이는 사설 IP 가 있습니다(문서용 192.0.2.x 나 <주소> 로): " + ", ".join(sorted(found))
