import secrets

import bcrypt
from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .errors import api_error
from .models import Account, AuthToken


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


def issue_token(db: Session, account: Account) -> str:
    token = secrets.token_urlsafe(32)
    db.add(AuthToken(token=token, account_id=account.id))
    db.commit()
    return token


def bearer_token(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    token = header.removeprefix("Bearer ").strip()
    return "" if token == header.strip() else token


def current_account(request: Request, db: Session = Depends(get_db)) -> Account:
    token = bearer_token(request)
    if not token:
        raise api_error(401, "unauthorized", "请先登录")
    row = db.execute(select(AuthToken).where(AuthToken.token == token)).scalar_one_or_none()
    if not row:
        raise api_error(401, "unauthorized", "登录已失效，请重新登录")
    account = db.get(Account, row.account_id)
    if not account:
        raise api_error(401, "unauthorized", "账号不存在")
    request.state.account = account
    return account


def require_roles(*roles: str):
    def dependency(account: Account = Depends(current_account)) -> Account:
        if account.role not in roles:
            raise api_error(403, "forbidden", "当前账号无权访问")
        return account

    return dependency
