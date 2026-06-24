"""
Simple in-memory user store. Replace with a real database in production.
"""
from passlib.context import CryptContext

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# username -> {hashed_password, username}
_users: dict[str, dict] = {}


def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def create_user(username: str, password: str) -> dict:
    if username in _users:
        raise ValueError("Username already exists")
    hashed = hash_password(password)
    _users[username] = {"username": username, "hashed_password": hashed}
    return {"username": username}


def get_user(username: str) -> dict | None:
    return _users.get(username)


def authenticate_user(username: str, password: str) -> dict | None:
    user = get_user(username)
    if not user:
        return None
    if not verify_password(password, user["hashed_password"]):
        return None
    return user
