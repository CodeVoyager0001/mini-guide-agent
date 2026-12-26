import hashlib
import secrets

import bcrypt
from fastapi import Depends, Request
from sqlalchemy.orm import Session

from .db import get_db
from .errors import api_error
from .models import Account, AuthToken, Merchant


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


def issue_token(db: Session, account: Account) -> str:
    token = secrets.token_urlsafe(32)
    db.add(AuthToken(token=hashlib.sha256(token.encode()).hexdigest(), account_id=account.id))
    db.commit()
    return token


def bearer_token(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    token = header.removeprefix("Bearer ").strip()
    return "" if token == header.strip() else token


def current_account(request: Request, db: Session = Depends(get_db)) -> Account:
    token = bearer_token(request)
    return authenticate(token, request, db)


def authenticate(token, request, db):
    if not token:
        raise api_error(401, "unauthorized", "请先登录")
    digest = hashlib.sha256(token.encode()).hexdigest()
    row = db.get(AuthToken, digest)
    if not row and len(token) == 43:
        row = db.get(AuthToken, token)
        if row:
            row.token = digest
            db.commit()
    if not row:
        raise api_error(401, "unauthorized", "登录已失效，请重新登录")
    account = db.get(Account, row.account_id)
    if not account:
        raise api_error(401, "unauthorized", "账号不存在")
    if account.status != "active":
        raise api_error(403, "risk_account", "此账号已停用")
    if account.role == "merchant":
        m = db.get(Merchant, account.merchant_id)
        if not m or m.status != "active":
            raise api_error(403, "merchant_disabled", "商家不可用")
    request.state.auth_key = digest
    request.state.account = account
    return account


def require_roles(*roles: str):
    def dependency(account: Account = Depends(current_account)) -> Account:
        if account.role not in roles:
            raise api_error(403, "forbidden", "当前账号无权访问")
        return account

    return dependency
