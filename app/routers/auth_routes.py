from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..auth import current_account, hash_password, issue_token, verify_password
from ..db import get_db, new_id
from ..errors import api_error
from ..models import Account, AuthToken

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
        "nickname": account.display_name,
        "role": account.role,
        "merchant_id": account.merchant_id,
        "status": account.status,
        "avatar_url": account.avatar_url,
        "phone": account.phone,
        "email": account.email,
        "created_at": account.created_at.isoformat() if account.created_at else "",
    }


@router.post("/register")
def register(payload: RegisterIn, db: Session = Depends(get_db)):
    username = payload.username.strip()
    if (
        not 3 <= len(username) <= 64
        or len(payload.display_name) > 64
        or len(payload.password) < 6
        or len(payload.password.encode()) > 72
    ):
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
    account = db.execute(
        select(Account).where(Account.username == payload.username)
    ).scalar_one_or_none()
    if (
        not account
        or len(payload.password.encode()) > 72
        or not verify_password(payload.password, account.password_hash)
    ):
        raise api_error(401, "invalid_credentials", "账号或密码错误")
    if account.status != "active":
        raise api_error(403, "account_disabled", "账号已停用")
    return {"account": account_public(account), "token": issue_token(db, account)}


@router.get("/me")
def me(account: Account = Depends(current_account)):
    return {**account_public(account), "account": account_public(account)}


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db), account: Account = Depends(current_account)):
    db.execute(delete(AuthToken).where(AuthToken.token == request.state.auth_key))
    db.commit()
    return {"ok": True}


class Password(BaseModel):
    old_password: str
    new_password: str = Field(min_length=6)


@router.post("/password:change")
def change(data: Password, db: Session = Depends(get_db), account: Account = Depends(current_account)):
    if max(len(data.new_password.encode()), len(data.old_password.encode())) > 72 or not verify_password(
        data.old_password, account.password_hash
    ):
        raise api_error(400, "password_invalid", "请核对密码和长度")
    account.password_hash = hash_password(data.new_password)
    db.execute(delete(AuthToken).filter_by(account_id=account.id))
    db.commit()
    return {"ok": True}


profile = APIRouter(prefix="/api/v1/account", tags=["account"])


class Profile(BaseModel):
    nickname: str = Field("", max_length=64)
    display_name: str = Field("", max_length=64)
    avatar_url: str = Field("", max_length=512)
    phone: str = Field("", max_length=32)
    email: str = Field("", max_length=160)


@profile.get("/profile")
def account_profile(account: Account = Depends(current_account)):
    return account_public(account)


@profile.patch("/profile")
@profile.patch("/contact")
def update(data: Profile, db: Session = Depends(get_db), account: Account = Depends(current_account)):
    for key, value in data.model_dump(exclude_unset=True).items():
        if key == "avatar_url" and value and not value.startswith("/api/v1/uploads/avatar/"):
            raise api_error(400, "invalid_avatar", "请先上传头像")
        setattr(account, "display_name" if key == "nickname" else key, value.strip())
    db.commit()
    return account_public(account)


@profile.delete("")
def deactivate(db: Session = Depends(get_db), account: Account = Depends(current_account)):
    if account.role != "user":
        raise api_error(403, "forbidden", "仅用户可以注销")
    from ..long_memory import clear
    clear(db,account.id)
    account.status = "deleted"
    account.username = new_id("deleted")
    account.display_name = "已注销"
    account.email = account.phone = account.avatar_url = ""
    db.execute(delete(AuthToken).filter_by(account_id=account.id))
    db.commit()
    return {"ok": True}
