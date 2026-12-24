from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import current_account, hash_password, issue_token, verify_password
from ..db import get_db, new_id
from ..errors import api_error
from ..models import Account

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class RegisterIn(BaseModel):
    username: str
    password: str
    display_name: str = ""


class LoginIn(BaseModel):
    username: str
    password: str


def account_public(account: Account) -> dict:
    return {
        "account_id": account.id,
        "username": account.username,
        "display_name": account.display_name,
        "role": account.role,
    }


@router.post("/register")
def register(payload: RegisterIn, db: Session = Depends(get_db)):
    username = payload.username.strip()
    if len(username) < 3 or len(payload.password) < 6:
        raise api_error(400, "bad_request", "用户名至少 3 位，密码至少 6 位")
    if db.execute(select(Account).where(Account.username == username)).scalar_one_or_none():
        raise api_error(409, "username_taken", "用户名已存在")
    account = Account(
        id=new_id("acct"),
        username=username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name or username,
        role="user",
    )
    db.add(account)
    db.commit()
    return {"account": account_public(account), "token": issue_token(db, account)}


@router.post("/login")
def login(payload: LoginIn, db: Session = Depends(get_db)):
    account = db.execute(select(Account).where(Account.username == payload.username)).scalar_one_or_none()
    if not account or not verify_password(payload.password, account.password_hash):
        raise api_error(401, "invalid_credentials", "账号或密码错误")
    return {"account": account_public(account), "token": issue_token(db, account)}


@router.get("/me")
def me(account: Account = Depends(current_account)):
    return {"account": account_public(account)}
