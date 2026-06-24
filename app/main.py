from fastapi import FastAPI

from app.routes_auth import router as auth_router
from app.routes_logs import router as logs_router
from app.routes_ws import router as ws_router

app = FastAPI(
    title="Log Monitor API",
    description="Authenticated real-time log file streaming over WebSockets",
    version="1.0.0",
)

app.include_router(auth_router)
app.include_router(logs_router)
app.include_router(ws_router)
